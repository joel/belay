"""One service as Docker sees it: the live one, or a throwaway copy of it. Both take the same orders.

A copy never touches the live service: every writable mount points at copied data, it has no way to the outside, and
it publishes no port. If that cannot be guaranteed, Belay refuses."""

import copy as copylib
import datetime
import json
import os
import pathlib
import re
import time
import uuid

from .sources import split_image
from .util import Fail, Refuse, redact, sh, write_private

OVERRIDE = "docker-compose.override.yml"
MARK = "# Written by Belay"
# Docker mounts these files of its own into every container. The path on the server names the container.
OWN_ID = re.compile(r" \S*/containers/([0-9a-f]{64})/\S+ /etc/(?:hostname|hosts|resolv\.conf) ")
DEFAULT_FILES = ("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml")
OTHER_OVERRIDES = ("compose.override.yml", "compose.override.yaml", "docker-compose.override.yaml")
MANY, SETTLED = 6, 120  # so many restarts are a crash loop, unless the container has run for so many seconds since
# Settings a copy may take over from the live service. Anything else is left out or refused.
COPY_KEYS = {
    "image",
    "command",
    "entrypoint",
    "environment",
    "user",
    "working_dir",
    "read_only",
    "cap_add",
    "cap_drop",
    "security_opt",
    "tmpfs",
    "shm_size",
    "healthcheck",
    "init",
    "ulimits",
    "hostname",
    "stop_grace_period",
    "stop_signal",
    "group_add",
    "mem_limit",
    "platform",
    "restart",
    "tty",
    "configs",
    "secrets",
}
UNSAFE_CAPS = {"ALL", "SYS_ADMIN", "NET_ADMIN", "SYS_MODULE", "SYS_RAWIO", "SYS_PTRACE", "BPF", "DAC_READ_SEARCH"}


def own_container(mountinfo="/proc/self/mountinfo"):
    """The id of the container that Belay itself runs in, or None on a plain server."""
    try:
        m = OWN_ID.search(pathlib.Path(mountinfo).read_text())
    except OSError:
        return None
    return m[1] if m else None


class Docker:
    """The few docker calls Belay makes. The helper is a small image with tar, cp and curl."""

    def __init__(self, helper):
        self.helper = helper

    def inspect(self, name):
        p = sh(["docker", "inspect", name], check=False)
        return json.loads(p.stdout)[0] if p.returncode == 0 else None

    def image(self, ref):
        p = sh(["docker", "image", "inspect", ref], check=False)
        return json.loads(p.stdout)[0] if p.returncode == 0 else None

    def run(self, script, mounts=(), network="none", timeout=7200, check=True):
        """A root shell in a throwaway container that sees only the given mounts."""
        name = f"belay-help-{uuid.uuid4().hex[:8]}"
        args = [
            "docker",
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            network,
            "--user",
            "0:0",
            "--entrypoint",
            "sh",
            "--label",
            "belay.helper=1",
        ]
        for source, target, mode in mounts:
            args += ["-v", f"{source}:{target}:{mode}"]
        try:
            return sh([*args, self.helper, "-ec", script], timeout=timeout, check=check)
        except BaseException:  # a timeout ends the docker command, not the container
            sh(["docker", "rm", "-f", name], check=False)
            raise

    def writers(self):
        """{container name: (id, writable sources)} of everything that runs on this server."""
        ids = sh(["docker", "ps", "-q", "--no-trunc"]).stdout.split()
        found = json.loads(sh(["docker", "inspect", *ids], check=False).stdout or "[]") if ids else []
        return {
            c["Name"].lstrip("/"): (
                c["Id"],
                {
                    (m.get("Name") if m["Type"] == "volume" else m["Source"]) or m["Source"]
                    for m in c["Mounts"]
                    if m["RW"]
                },
            )
            for c in found
        }

    def pull(self, ref):
        sh(["docker", "pull", "-q", ref], timeout=5400)


class Stack:
    """Common to the live service and its copy."""

    def __init__(self, docker, sid, conf, model):
        self.docker, self.sid, self.conf, self.model = docker, sid, conf, model
        self.update, self.others = list(conf["update"]), list(conf["with"])
        self.all = self.others + self.update
        for s in self.all:
            if s not in model["services"]:
                raise Refuse(f"the compose file has no service '{s}'")
        self.data = []  # sources (folder or volume name), same order as conf["data"]

    def compose(self, *args, check=True, timeout=900):
        raise NotImplementedError

    def containers(self):
        """{service: inspect result or None}"""
        out = {}
        for s in self.all:
            ids = self.compose("ps", "-aq", s).stdout.split()
            out[s] = self.docker.inspect(ids[0]) if ids else None
        return out

    def stop(self):
        self.compose("stop", *self.all)

    def up(self):
        """What the rest depends on first, until it is ready. Never pulls: the image is already here."""
        first, then = self.others, self.update
        if any(set(self.model["services"][s].get("depends_on") or {}) & set(self.update) for s in self.others):
            first, then = then, first  # a database is being updated, and the app waits for it
        if first:
            self.compose("up", "-d", "--no-deps", "--pull", "never", "--wait", "--wait-timeout", "300", *first)
        if then:
            self.compose("up", "-d", "--no-deps", "--pull", "never", *then)

    def once(self, service, args):
        """A migration command in its own container, which never outlives this call."""
        if self.others:
            self.compose("up", "-d", "--no-deps", "--pull", "never", "--wait", "--wait-timeout", "300", *self.others)
        name = f"belay-once-{uuid.uuid4().hex[:8]}"
        try:
            self.compose(
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "--name",
                name,
                "--label",
                "belay.helper=1",
                service,
                *args,
                timeout=3600,
            )
        finally:
            sh(["docker", "rm", "-f", name], check=False)

    # --- data -------------------------------------------------------------------------------------------------
    def size_kb(self):
        return sum(
            int(self.docker.run("du -sk /d | cut -f1", [(d, "/d", "ro")]).stdout.strip() or 0) for d in self.data
        )

    def fingerprint(self, source):
        """One number for the names and contents of every file."""
        return self.docker.run(
            "cd /d && find . -type f -print0 | sort -z | xargs -0 -r sha256sum | sha256sum | cut -c1-64",
            [(source, "/d", "ro")],
        ).stdout.strip()

    def save_data(self, folder):
        """Called while stopped. Returns what restore_data() needs."""
        out = []
        for i, source in enumerate(self.data):
            name = f"data-{i}.tar.gz"
            self.docker.run(
                f"tar -czf /o/{name} -C /d . && tar -tzf /o/{name} >/dev/null && chown {os.getuid()}:{os.getgid()} /o/{name} "
                f"&& chmod 600 /o/{name}",
                [(source, "/d", "ro"), (folder, "/o", "rw")],
            )
            out.append({"source": str(source), "file": name, "sha": self.fingerprint(source)})
        return out

    def restore_data(self, folder, saved):
        """Puts every byte back, and proves it before anything starts."""
        if [str(d) for d in self.data] != [s["source"] for s in saved]:
            raise Fail("the backup was made with other data folders than belay.yml lists now")
        for s in saved:
            self.docker.run(
                f"tar -tzf /o/{s['file']} >/dev/null && find /d -mindepth 1 -maxdepth 1 -exec rm -rf {{}} + "
                f"&& tar -xzf /o/{s['file']} -C /d",
                [(s["source"], "/d", "rw"), (folder, "/o", "ro")],
            )
            if self.fingerprint(s["source"]) != s["sha"]:
                raise Fail(f"restored data in {s['source']} differs from the backup")

    # --- is it well? --------------------------------------------------------------------------------------------
    def probe_args(self, url):
        """Extra curl and docker arguments to reach the service from inside."""
        raise NotImplementedError

    def probe(self):
        c = self.conf["check"]
        if not c.get("url"):
            return
        network, extra = self.probe_args(c["url"])
        args = [
            "docker",
            "run",
            "--rm",
            "--network",
            network,
            "--label",
            "belay.helper=1",
            "--entrypoint",
            "curl",
            self.docker.helper,
            "-sSk",
            "--max-time",
            "10",
            "-w",
            "\n%{http_code}",
            *extra,
        ]
        if c.get("host"):
            args += ["-H", f"Host: {c['host']}"]
        p = sh([*args, c["url"]], check=False, timeout=60)
        if p.returncode:
            raise Fail(f"no answer from {c['url']}: {p.stderr.strip()[-200:]}")
        body, _, code = p.stdout.rpartition("\n")
        wanted = c.get("status")
        wanted = wanted if isinstance(wanted, list) else [wanted] if wanted else None
        if int(code) not in wanted if wanted else int(code) >= 400:
            raise Fail(f"{c['url']} answered {code}")
        if c.get("contains") and c["contains"] not in body:
            raise Fail(f"the answer of {c['url']} does not contain '{c['contains']}'")

    def look(self, before=None):
        """Raises Fail when something is wrong right now, and Final when waiting will not help.
        before: the restarts each container had when the watching began. Docker keeps that number for as long as the
        container runs, so a rough start weeks ago says nothing about today."""
        before, seen = {} if before is None else before, {}
        for s, c in self.containers().items():
            if not c:
                raise Fail(f"{s} has no container")
            st = c["State"]
            restarts = c["RestartCount"]
            if restarts - before.setdefault(c["Id"], restarts) >= MANY:
                raise Final(f"{s} keeps restarting: {self.last_words(c)}")
            if st.get("Restarting") or not st["Running"]:
                raise Fail(f"{s} is not running (exit {st['ExitCode']}): {self.last_words(c)}")
            up = time.time() - datetime.datetime.fromisoformat(st["StartedAt"]).timestamp()
            if restarts >= MANY and up < SETTLED:  # a slow crash loop looks well between two crashes
                raise Fail(f"{s} restarted {restarts} times and runs for less than {SETTLED} s: {self.last_words(c)}")
            health = (st.get("Health") or {}).get("Status", "none")
            if health not in ("none", "healthy"):
                raise Fail(f"{s} reports {health}")
            seen[s] = (c["Id"], st["StartedAt"], c["RestartCount"])
            pattern = self.conf["check"].get("log_fail")
            if pattern and s in self.update:
                p = sh(["docker", "logs", "--since", st["StartedAt"], c["Id"]], check=False)
                hit = next((x for x in (p.stdout + p.stderr).splitlines() if re.search(pattern, x)), None)
                if hit:
                    raise Final(f"{s} logged: {redact(hit)[:200]}")
        self.probe()
        return seen

    def last_words(self, c):
        p = sh(["docker", "logs", "--tail", "4", c["Id"]], check=False)
        return redact(" / ".join((p.stdout + p.stderr).strip().splitlines()))[-300:] or "nothing in the log"

    def logs(self, lines=200):
        out = []
        for s, c in self.containers().items():
            if c:
                p = sh(["docker", "logs", "--tail", str(lines), c["Id"]], check=False)
                out.append(f"=== {s}\n{p.stdout}{p.stderr}")
        return redact("\n".join(out))

    def count(self):
        """Numbers that must never fall across an update: rows, users, files."""
        out = []
        for c in self.conf["counts"]:
            p = self.compose("exec", "-T", c["in"], *c["run"])
            m = re.findall(r"\d+", p.stdout)
            if not m:
                raise Fail(f"the count in {c['in']} gave no number")
            out.append(int(m[-1]))
        return out

    def healthy(self, base=None, ready=600, stable=60, say=lambda text: None):
        """Waits until all is well, then watches that it stays well."""
        end, last, before = time.time() + ready, "", {}
        while True:
            try:
                first = self.look(before)
                break
            except Final:
                raise
            except Fail as e:
                if str(e) != last:
                    last = str(e)
                    say(f"waiting: {last}")
                if time.time() > end:
                    raise Fail(f"not healthy after {ready} s: {last}") from None
                time.sleep(3)
        say(f"it answers; watching it for {stable} s")
        time.sleep(stable)
        if self.look(before) != first:
            raise Fail("it restarted while being watched")
        numbers = self.count()
        for c, was, is_ in zip(self.conf["counts"], base or numbers, numbers):
            if is_ < was:
                raise Fail(f"{c.get('what', 'the count in ' + c['in'])} fell from {was} to {is_}: data is missing")
        return numbers


class Final(Fail):
    """Waiting longer will not help."""


class Live(Stack):
    def __init__(self, docker, sid, conf):
        self.folder = pathlib.Path(conf["dir"])
        self.file = conf.get("file")
        names = [self.file] if self.file else [n for n in DEFAULT_FILES if (self.folder / n).is_file()][:1]
        if not names or not (self.folder / names[0]).is_file():
            raise Refuse(f"no compose file in {self.folder}")
        self.main = self.folder / names[0]
        if (
            not self.file
        ):  # Docker Compose reads one override file, so another one would hide Belay's or be hidden by it
            for n in OTHER_OVERRIDES:
                if (self.folder / n).exists():
                    raise Refuse(
                        f"{self.folder / n} would clash with the file Belay pins versions in; move it into {names[0]}"
                    )
            env = self.folder / ".env"
            if env.is_file() and re.search(r"(?m)^\s*(export\s+)?COMPOSE_FILE\s*=", env.read_text(errors="replace")):
                raise Refuse(f"{env} sets COMPOSE_FILE; name the compose file with 'file' in belay.yml instead")
        self.override = self.folder / OVERRIDE
        if self.override.exists() and not self.override.read_text().startswith(MARK):
            raise Refuse(
                f"{self.override} was written by hand; move its settings into {self.main.name} so that Belay can use this file"
            )
        model = json.loads(self.compose("config", "--format", "json").stdout)
        super().__init__(docker, sid, conf, model)
        self.project = model["name"]
        self.data = [self.source(d) for d in conf["data"]]
        self.ignored = [self.source(i) for i in conf["ignore"] if not str(i).startswith("target:")]
        self.lost = {str(i)[7:] for i in conf["ignore"] if str(i).startswith("target:")}
        self.guard()

    def compose(self, *args, check=True, timeout=900):
        files = []
        if self.file:  # a file with its own name switches off the automatic override
            files = ["-f", self.main] + (["-f", self.override] if self.override.exists() else [])
        return sh(["docker", "compose", *files, *args], cwd=str(self.folder), check=check, timeout=timeout)

    def source(self, item):
        if str(item).startswith("volume:"):
            v = (self.model.get("volumes") or {}).get(item[7:])
            if v is None:
                raise Refuse(f"the compose file has no volume '{item[7:]}'")
            return v["name"]
        p = pathlib.Path(os.path.normpath(self.folder / item))
        if len(p.parts) < 4:
            raise Refuse(f"{p} is too close to the root of the disk to be a data folder")
        return str(p)

    def mounts(self, service):
        """(source, target, writable, spec) of everything that is not tmpfs."""
        for v in self.model["services"][service].get("volumes") or []:
            if v["type"] == "tmpfs":
                continue
            src = v.get("source")
            if v["type"] == "volume":
                src = self.model["volumes"][src]["name"] if src else None
            yield src, v["target"], not v.get("read_only"), v

    def guard(self):
        """No backup, no update: everything writable must be declared as data, or as something that may be lost."""
        known, lost = self.data + self.ignored, []
        for s in self.all:
            if self.model["services"][s].get("volumes_from"):
                raise Refuse(f"{s} uses volumes_from, so Belay cannot tell what it writes to")
            for src, target, writable, _ in self.mounts(s):
                if writable and not covered(src, known) and target not in self.lost:
                    lost.append(f"{src or 'an unnamed volume'} (at {target} in {s})")
        mine = set()
        for s, c in self.containers().items():  # an image can declare volumes that no compose file mentions
            if not c:
                continue
            mine.add(c["Id"])
            for m in c["Mounts"]:
                src = m.get("Name") if m["Type"] == "volume" else m["Source"]
                if m["RW"] and not covered(src, known) and not covered(real(src), [real(k) for k in known]):
                    if m["Destination"] not in self.lost and m["Type"] in ("volume", "bind"):
                        lost.append(f"a volume of the image (at {m['Destination']} in {s})")
        for s in self.model["services"].keys() - set(self.all):
            for src, _, writable, _ in self.mounts(s):
                if writable and overlaps(src, self.data):
                    raise Refuse(
                        f"{s} writes to the same data; list it under 'with' so that it is stopped for the backup"
                    )
        mine.add(own_container())  # the engine sees the folders of all services, but writes there only in its own steps
        for name, (cid, sources) in self.docker.writers().items():
            hit = next((x for x in sources if cid not in mine and overlaps(x, self.data)), None)
            if hit:
                raise Refuse(f"the container {name} can write to the same data ({hit}), also during a backup")
        if lost:
            raise Refuse(
                "it writes to places that belay.yml does not list under data or ignore: " + "; ".join(sorted(set(lost)))
            )
        for d in self.data:
            if d.startswith("/") and not pathlib.Path(d).is_dir():
                raise Refuse(f"the data folder {d} does not exist")

    def repos(self):
        return {s: split_image(self.model["services"][s]["image"])[0] for s in self.update}

    def running_image(self, service):
        c = self.containers()[service]
        if not c:
            raise Fail(f"{service} has no container")
        return c, self.docker.image(c["Image"])

    def pin(self, project_pins):
        """project_pins: {service: {image, env: {name: value or None}}} for every Belay service in this folder."""
        if not project_pins:
            self.override.unlink(missing_ok=True)
            return
        lines = [
            f"{MARK}. It pins the versions that Belay checked; Docker Compose reads it together with",
            f"# {self.main.name}. To take a service out of Belay: remove it from belay.yml, set its version in {self.main.name},",
            "# and delete its block here.",
            "services:",
        ]
        for service, pin in sorted(project_pins.items()):
            lines += [
                f"  {service}:",
                f"    image: {json.dumps(pin['image'])}",
                "    labels:",
                '      belay.managed: "true"',
                '      com.centurylinklabs.watchtower.enable: "false"  # one owner per service',
                '      diun.enable: "false"',
            ]
            if pin.get("env"):
                lines.append("    environment:")
                for name, value in sorted(pin["env"].items()):
                    # $$ keeps a literal dollar sign
                    lines.append(
                        f"      {name}: " + ("!reset null" if value is None else json.dumps(value.replace("$", "$$")))
                    )
        write_private(self.override, "\n".join(lines) + "\n")
        self.model = json.loads(self.compose("config", "--format", "json").stdout)
        for service, pin in project_pins.items():
            if self.model["services"][service]["image"] != pin["image"]:
                raise Fail(f"Docker Compose does not follow the pin of {service} in {self.override}")

    def probe_args(self, url):
        return "host", []


def covered(source, roots):
    if not source:
        return False
    return any(source == r or (r.startswith("/") and source.startswith(r.rstrip("/") + "/")) for r in roots)


def overlaps(source, roots):
    """One is the other, or inside the other."""
    if not source or not source.startswith("/"):
        return source in roots
    a = real(source)
    return any(r.startswith("/") and (covered(a, [real(r)]) or covered(real(r), [a])) for r in roots)


def real(source):
    return os.path.realpath(source) if source and source.startswith("/") else source


def has_socket(folder, depth=2):
    """A socket reaches a living process, even through a read-only mount."""
    try:
        p = pathlib.Path(folder)
        if p.is_socket():
            return True
        return (
            depth > 0
            and p.is_dir()
            and any(has_socket(x, depth - 1) for x in list(p.iterdir())[:2000] if not x.is_symlink())
        )
    except OSError:
        return False


def host_port(url):
    m = re.match(r"(https?)://([^/:]+)(?::(\d+))?", url)
    return m[2], int(m[3] or (443 if m[1] == "https" else 80))


class Copy(Stack):
    """A copy in its own folder and its own project, on a network that leads nowhere."""

    def __init__(self, live, folder, say=lambda text: None):
        self.live, self.say = live, say
        self.name = f"belay-{uuid.uuid4().hex[:8]}"
        self.root = pathlib.Path(folder) / self.name
        self.holder = f"{self.name}-net"
        self.host_net = False
        super().__init__(live.docker, live.sid, live.conf, copylib.deepcopy(live.model))
        (self.root / "data").mkdir(parents=True, mode=0o700)
        self.root.chmod(0o700)
        self.data = [str(self.root / "data" / str(i)) for i in range(len(live.data))]
        try:
            self.plan = isolate(live, self.data, self.root, self.name, self.holder)
            self.host_net = any(
                str(s.get("network_mode", "")).startswith("container:") for s in self.plan["services"].values()
            )
            self.write()
            self.take_data()
            if self.host_net:
                self.hold_network()
        except BaseException:
            self.destroy()
            raise

    def write(self):
        write_private(
            self.root / "compose.json", json.dumps(self.plan)
        )  # holds resolved secrets: private, and gone with the copy

    def take_data(self):
        """Freezes the live containers for the seconds the copy takes, so that all files belong to one moment.
        A database started from it recovers as it would after a power cut."""
        for d in self.data:
            pathlib.Path(d).mkdir(mode=0o700)
        if not self.live.data:
            return
        running = [c["Id"] for c in self.live.containers().values() if c and c["State"]["Running"]]
        began = time.time()
        try:
            if running:
                sh(["docker", "pause", *running])
            for src, dst in zip(self.live.data, self.data):
                self.docker.run(
                    "cp -a /s/. /d/; chown $(stat -c %u:%g /s) /d; chmod $(stat -c %a /s) /d",
                    [(src, "/s", "ro"), (dst, "/d", "rw")],
                )
        finally:
            for c in running:
                sh(["docker", "unpause", c], check=False)
        self.say(f"data copied; the live service was frozen for {time.time() - began:.1f} s")

    def hold_network(self):
        """Services that use the host's network get a private one that has the same addresses and no way out."""
        p = sh(
            [
                "docker",
                "run",
                "--rm",
                "--network",
                "host",
                "--entrypoint",
                "ip",
                self.docker.helper,
                "-4",
                "-o",
                "addr",
            ],
            check=False,
        )
        addresses = sorted({a for a in re.findall(r"inet (\d+\.\d+\.\d+\.\d+)", p.stdout) if not a.startswith("127.")})
        script = "; ".join(f"ip addr add {a}/32 dev lo" for a in addresses)
        sh(
            [
                "docker",
                "run",
                "-d",
                "--name",
                self.holder,
                "--network",
                "none",
                "--cap-add",
                "NET_ADMIN",
                "--user",
                "0:0",
                "--label",
                "belay.helper=1",
                "--entrypoint",
                "sh",
                self.docker.helper,
                "-c",
                (script + "; " if script else "") + "exec sleep 14400",
            ]
        )

    def compose(self, *args, check=True, timeout=900):
        return sh(
            [
                "docker",
                "compose",
                "-p",
                self.name,
                "-f",
                self.root / "compose.json",
                "--project-directory",
                self.root,
                *args,
            ],
            check=check,
            timeout=timeout,
        )

    def pin(self, pins):
        for service, pin in pins.items():
            s = self.plan["services"][service]
            s["image"] = pin["image"]
            env = dict(copylib.deepcopy(self.live.model["services"][service].get("environment") or {}))
            for name, value in (pin.get("env") or {}).items():
                env.pop(name, None)
                if value is not None:
                    env[name] = value.replace("$", "$$")
            s["environment"] = env
        self.write()

    def probe_args(self, url):
        if self.host_net:
            return f"container:{self.holder}", []
        host, port = host_port(url)
        for s in self.all:
            for p in self.live.model["services"][s].get("ports") or []:
                if str(p.get("published")) == str(port):
                    return f"{self.name}_default", ["--connect-to", f"{host}:{port}:{s}:{p['target']}"]
        raise Refuse(
            f"the check url {url} does not lead to a published port of this service, so a copy cannot be checked"
        )

    def spoil(self):
        """For the drill: damage the copied data the way a bad update would."""
        for d in self.data:
            self.docker.run(
                "echo spoiled > /d/belay-was-here; f=$(find /d -type f ! -name belay-was-here -size +0 | head -n 1); "
                '[ -z "$f" ] || echo spoiled > "$f"',
                [(d, "/d", "rw")],
            )

    def destroy(self):
        """Removes the copy. It only ever deletes inside its own folder."""
        if (self.root / "compose.json").exists():
            self.compose("down", "-v", "--remove-orphans", "--timeout", "5", check=False)
        sh(["docker", "rm", "-f", self.holder], check=False)
        if self.root.is_dir() and self.root.name.startswith("belay-"):
            self.docker.run(f"rm -rf /p/{self.root.name}", [(self.root.parent, "/p", "rw")], check=False)


def isolate(live, data, root, name, holder):
    """The compose model of the copy. Pure except for the folders it plans to use; refuses rather than guesses."""
    out = {"name": name, "services": {}, "networks": {"default": {"internal": True}}}
    model = live.model
    modes = {str(model["services"][s].get("network_mode", "")) for s in live.all}
    if "host" in modes and len(modes) > 1:
        raise Refuse("some of its services use the host network and some do not; a copy cannot imitate that")
    scratch = {}  # one empty place for each thing that is ignored, shared by the services that share it

    def empty(key, wanted, like):
        place = scratch.setdefault(key, str(root / "scratch" / str(len(scratch))))
        place = pathlib.Path(place + wanted)
        if like and os.path.isfile(like):
            place.parent.mkdir(parents=True, exist_ok=True)
            place.touch()
            place.chmod(0o666)
        else:
            place.mkdir(parents=True, exist_ok=True)
            place.chmod(0o777)
        return str(place)

    for s in live.all:
        src = model["services"][s]
        for key, bad in (("privileged", True), ("pid", "host"), ("ipc", "host"), ("userns_mode", "host")):
            if src.get(key) == bad:
                raise Refuse(f"{s} runs with {key}: {bad}, so a copy would not be separate from this server")
        if src.get("devices"):
            raise Refuse(f"{s} uses devices of this server; a copy would fight over them")
        caps = {c.removeprefix("CAP_") for c in src.get("cap_add") or []} & UNSAFE_CAPS
        if caps:
            raise Refuse(
                f"{s} has the capability {', '.join(sorted(caps))}, so a copy would not be separate from this server"
            )
        if src.get("build"):
            raise Refuse(f"{s} is built here; Belay updates published images")
        new = {k: copylib.deepcopy(v) for k, v in src.items() if k in COPY_KEYS and v is not None}
        new["labels"] = {"belay.copy": live.sid}
        deps = {d: v for d, v in (src.get("depends_on") or {}).items() if d in live.all}
        if deps:
            new["depends_on"] = deps
        mode = str(src.get("network_mode", ""))
        if mode == "host":
            new["network_mode"] = f"container:{holder}"
            new.pop("hostname", None)
        elif mode and mode != "none" and mode != "bridge":
            raise Refuse(f"{s} shares the network of another container")
        elif mode == "none":
            new["network_mode"] = "none"
        else:
            names = {src.get("container_name"), src.get("hostname")} | {
                a for n in (src.get("networks") or {}).values() if n for a in n.get("aliases") or []
            }
            new["networks"] = {"default": {"aliases": sorted(n for n in names if n)}}
        new["volumes"] = []
        for source, target, writable, spec in live.mounts(s):
            if (
                source
                and source.startswith("/")
                and (
                    re.match(r"/(var/)?run(/|$)", source)
                    or source.endswith(".sock")
                    or source in ("/", "/dev", "/proc", "/sys")
                )
            ):
                raise Refuse(f"{s} can reach {source} of this server; a copy would reach it too")
            place = relocate(source, live.data, data)
            if place is None:
                root_ = next((i for i in live.ignored if covered(source, [i])), None)
                if root_:  # declared under ignore: starts empty
                    place = empty(root_, source[len(root_) :], source if source.startswith("/") else None)
                elif writable:
                    place = empty((s, target), "", None)
                elif spec["type"] != "bind":
                    raise Refuse(f"{s} reads the volume {source}; list it under data or ignore")
                elif has_socket(source):
                    raise Refuse(f"{s} can reach a socket in {source}; a copy would reach it too")
                else:  # settings that it only reads
                    new["volumes"].append({"type": "bind", "source": source, "target": target, "read_only": True})
                    continue
            new["volumes"].append(
                {"type": "bind", "source": place, "target": target, **({} if writable else {"read_only": True})}
            )
        out["services"][s] = new
    for top in ("configs", "secrets"):
        if model.get(top):
            out[top] = copylib.deepcopy(model[top])
    check_isolated(out, live, root)
    return out


def relocate(source, olds, news):
    for old, new in zip(olds, news):
        if source == old:
            return new
        if old.startswith("/") and source and source.startswith(old.rstrip("/") + "/"):
            return new + source[len(old.rstrip("/")) :]
    return None


def check_isolated(plan, live, root):
    """The last word before a copy starts: looks at the result, not at how it was made."""
    for s, c in plan["services"].items():
        if c.get("ports") or c.get("container_name") or c.get("privileged") or c.get("network_mode") == "host":
            raise Refuse(f"the copy of {s} would not be separate")
        for v in c["volumes"]:
            if v.get("read_only"):
                continue
            if v["type"] != "bind" or not str(v["source"]).startswith(f"{root}/"):
                raise Refuse(f"the copy of {s} would write to live data in {v['source']}")
    if not plan["networks"]["default"].get("internal") or len(plan["networks"]) != 1:
        raise Refuse("the copy would have a way out")
