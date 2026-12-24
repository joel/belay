"""The engine: knows the services, decides what is due, and runs one update at a time.

It is the only part that can reach Docker. The web page talks to it through a Unix socket and can only name the
actions in ACTIONS, for services and versions that the engine itself offered."""

import datetime as dt
import json
import pathlib
import re
import shutil
import sqlite3
import threading
import traceback

from . import __version__, notify, sources, versions
from . import agent as agent_
from .hop import Fell, hop, put_back
from .stack import Copy, Docker, Live
from .store import Store
from .util import Fail, Refuse, iso, now, sh, when, write_private
from .util import words_of as words

STAGES = {
    "read": "Read the release notes",
    "download": "Download",
    "copy": "Try it on a copy",
    "backup": "Back up",
    "update": "Update",
    "check": "Check",
    "back": "Go back",
    "drill": "Fire drill on a copy",
}


class Engine:
    def __init__(self, conf):
        self.conf = conf
        self.store = Store(conf.state / "belay.db")
        self.docker = Docker(conf.helper)
        self.agent = agent_.Agent(conf.agent, conf.state)
        self.wake, self.stopping = threading.Event(), False
        self.busy = threading.Lock()  # one check or update at a time
        self.rid = None
        for d in (conf.state, conf.backups):
            d.mkdir(parents=True, exist_ok=True)
            d.chmod(0o700)

    # --- talking --------------------------------------------------------------------------------------------------
    def say(self, text):
        print(f"{now():%H:%M:%S} {text}", flush=True)
        if self.rid:
            try:
                self.store.add_log(self.rid, f"{now():%H:%M:%S} {text}")
            except sqlite3.Error as e:  # a full disk must not keep a service down
                print(f"cannot write the log: {e}", flush=True)

    def tell(self, text):
        self.say("message: " + text.replace("\n", " | "))
        notify.send(self.conf.notify, text, self.say)

    def stage(self, name, note=None):
        run = self.store.run(self.rid)
        stages = run["stages"]
        if stages and "end" not in stages[-1]:
            stages[-1]["end"] = iso(now())
        if name:
            stages.append({"id": name, "title": STAGES[name], "start": iso(now()), **({"note": note} if note else {})})
            self.say(f"--- {STAGES[name]}")
        self.store.change_run(self.rid, stage=name, stages=stages)

    # --- what is there ----------------------------------------------------------------------------------------------
    def neighbours(self, sid):
        """Belay services that share a compose folder, and so its override file."""
        folder = self.conf.services[sid].get("dir")
        return [s for s, c in self.conf.services.items() if c["mode"] != "watch" and c.get("dir") == folder]

    def pinner(self, live, sid):
        """Sets the pins of one service and leaves those of its neighbours alone."""

        def pin(pins):
            whole = {}
            for s in self.neighbours(sid):
                whole.update(pins if s == sid else self.store.service(s).get("pins") or {})
            live.pin(whole)
            self.store.set_service(sid, pins=pins)

        return pin

    def current_managed(self, sid, conf, tags, repo):
        """(version, digest) of what runs. The digest is compared; labels are only a hint."""
        live = Live(self.docker, sid, conf)
        c, image = live.running_image(conf["update"][0])
        digests = [
            d.split("@")[1]
            for d in image.get("RepoDigests") or []
            if d.split("@")[0].removeprefix("docker.io/") == repo.removeprefix("docker.io/")
        ]
        if not digests:
            raise Refuse("its image was not downloaded from a registry")
        digest = digests[0]
        pin = ((self.store.service(sid).get("pins") or {}).get(conf["update"][0]) or {}).get("image", "")
        if pin.endswith("@" + digest):
            return versions.tag_regex(conf["tag"]).match(sources.split_image(pin)[1])[1], digest, c["Created"]
        known = self.store.get(f"digest:{repo}@{digest}")
        if known in tags:
            return known, digest, c["Created"]
        hint = version_hint(image["Config"], repo)
        order = sorted(tags, key=versions.key, reverse=True)
        if hint and hint[0] in tags:
            order = [hint[0]] + [v for v in order if v != hint[0]]
        reg = sources.Registry(repo)
        for v in order[:60]:
            if reg.digest(tags[v]) == digest:
                self.store.put(f"digest:{repo}@{digest}", v)
                return v, digest, c["Created"]
        if hint and hint[0] in tags:  # the tag was rebuilt since; the label still tells the version
            return hint[0], digest, c["Created"]
        raise Fail("cannot tell which version runs: no published tag has its digest")

    def current_watched(self, conf):
        c = conf["current"]
        if c.get("container"):
            box = self.docker.inspect(c["container"])
            if not box:
                raise Fail(f"no container {c['container']}")
            if c.get("run"):
                text = sh(["docker", "exec", c["container"], *c["run"]]).stdout
            else:
                text = (
                    (box["Config"].get("Labels") or {}).get("org.opencontainers.image.version")
                    or sources.split_image(box["Config"]["Image"])[1]
                    or ""
                )
            since = box["Created"]
        elif c.get("url"):
            import urllib.request

            with urllib.request.urlopen(c["url"], timeout=15) as r:
                text, since = r.read(100000).decode(errors="replace"), None
        else:
            text, since = sh(c["command"], timeout=60).stdout, None
        m = re.search(c.get("match", r"(\d+(?:\.\d+)+)"), text)
        if not m:
            raise Fail("it does not tell its version")
        return m[1], None, since

    def releases(self, conf, newest=None):
        """The release notes. GitHub allows only 60 questions an hour, so its answers are kept for a while."""
        if not conf.get("github"):
            return {}
        key = f"github:{conf['github']}"
        kept = self.store.get(key)
        age = now() - when(kept["at"]) if kept else None
        if kept and age < dt.timedelta(hours=5 if newest in kept["releases"] else 0.2):
            return kept["releases"]
        token = None
        if self.conf.github_token_file:
            token = pathlib.Path(self.conf.github_token_file).read_text().strip()
        try:
            found = sources.github_releases(conf["github"], token)
        except Exception as e:
            if not kept:
                raise
            self.say(f"older release notes for {conf['title']}: {words(e)}")
            return kept["releases"]
        self.store.put(key, {"at": iso(now()), "releases": found})
        return found

    def look_up(self, sid):
        """Finds the current version and everything newer, and remembers it."""
        conf = self.conf.services[sid]
        watch = conf["mode"] == "watch"
        repo, tags = conf.get("image"), {}
        if not watch:
            model = Live(self.docker, sid, conf).repos()
            repo = conf["image"] = model[conf["update"][0]]
        if repo:
            tags = sources.image_versions(repo, conf["tag"], conf.get("only"))
        rel = {}
        try:
            rel = self.releases(conf, max(tags, key=versions.key, default=None))
        except Exception as e:
            self.say(f"{sid}: no release notes this time: {words(e)}")
        if watch:
            version, digest, since = self.current_watched(conf)
            if conf.get("npm"):
                rel = sources.npm_version(conf["npm"], conf.get("channel", "latest"))
            if not tags:
                tags = {v: v for v in rel if not conf.get("only") or re.search(conf["only"], v)}
        else:
            version, digest, since = self.current_managed(sid, conf, tags, repo)
        newer = sorted((v for v in tags if versions.key(v) > versions.key(version)), key=versions.key)[-25:]
        reg = sources.Registry(repo) if repo else None
        before = {(v["version"]): v for v in self.store.versions(sid)}
        keep = set()
        for v in newer:
            r = rel.get(v, {})
            date = r.get("date") or (before.get(v) or {}).get("published")
            if not date and reg:
                date = reg.created(tags[v])
            self.store.know(sid, v, "", tags[v], date, r.get("url"), r.get("notes", ""))
            keep.add((v, ""))
        if not newer and digest and reg and version in tags:
            fresh = reg.digest(tags[version])
            if fresh and fresh != digest:  # same version, rebuilt image: usually fixes in the layers below
                self.store.know(
                    sid,
                    version,
                    fresh,
                    tags[version],
                    None,
                    (rel.get(version) or {}).get("url"),
                    "The same version, built again by its publisher. This usually brings security fixes in the system underneath.",
                )
                keep.add((version, fresh))
        self.store.forget_versions(sid, keep)
        was = self.store.service(sid)
        if (was.get("version"), was.get("digest")) == (version, digest):
            since = was.get("since")  # a new container is not a new version
        self.store.set_service(sid, version=version, digest=digest, since=since, checked=iso(now()), error=None)

    def check(self, only=None):
        for sid in [only] if only else self.conf.services:
            try:
                self.look_up(sid)
            except Exception as e:
                self.store.set_service(sid, error=words(e)[:400], checked=iso(now()))
                self.say(f"{sid}: {words(e)}")
        if not only:
            self.store.put("checked", iso(now()))

    # --- what is due --------------------------------------------------------------------------------------------------
    def next_slot(self, after):
        """The first planned time at or after the given moment."""
        after = max(after, now())
        for d in range(0, 15):
            day = after.date() + dt.timedelta(days=d)
            slot = dt.datetime.combine(day, self.conf.time).astimezone()
            if day.weekday() in self.conf.days and slot >= after:
                return slot
        return None

    def is_quiet(self):
        t = now().time()
        return any((a <= t < b) if a <= b else (t >= a or t < b) for a, b in self.conf.quiet)

    @staticmethod
    def name(v):
        """How a version is named in actions: the number, or number@digest for a rebuild."""
        return v["version"] + ("@" + v["digest"][-12:] if v["digest"] else "")

    def plan(self, sid, state=None):
        """What comes next for a service. None when it is up to date."""
        conf, state = self.conf.services[sid], state or self.store.service(sid)
        if not state.get("version"):
            return None
        parts = conf.get("major")
        skipped, held = state.get("skipped") or {}, state.get("held")
        # skipping a version means: wait for something newer than it, not: offer me an older one
        floor = max([versions.key(state["version"])] + [versions.key(s) for s in skipped if "@" not in s])
        known = [
            v
            for v in self.store.versions(sid)
            if (self.name(v) not in skipped if v["digest"] else versions.key(v["version"]) > floor)
        ]
        if not known:
            return None
        steps = versions.path(state["version"], [v["version"] for v in known], parts) or [state["version"]]
        first = versions.line(steps[0], parts)
        same = sorted(
            (v for v in known if versions.line(v["version"], parts) == first), key=lambda v: versions.key(v["version"])
        )
        newest = same[-1]
        blocked = None
        if held:
            open_ = [
                v
                for v in same
                if self.name(v) != held["version"]
                and versions.key(v["version"]) >= versions.key(held["version"].split("@")[0])
            ]
            if not open_:
                blocked = "held"
            same = open_ or same
        wait = dt.timedelta(days=float(conf.get("wait_days", self.conf.wait_days)))
        ready = lambda v: when(v["published"] or v["seen"]) + wait
        slot = self.next_slot(min(map(ready, same)))
        pick = next((v for v in reversed(same) if slot and ready(v) <= slot), same[0])
        if blocked:
            pick = newest
        major = bool(first != versions.line(state["version"], parts))
        review = self.store.get(f"review:{sid}:{self.name(pick)}")
        if not blocked and major and (conf.get("majors") == "ask" or not self.agent.on):
            blocked = "asks"
        if review and review["decision"] == "hold" and not blocked:
            blocked = "review"
        if conf["mode"] != "auto":
            blocked = blocked or conf["mode"]
        elif not state.get("adopted"):
            blocked = "new"
        elif state.get("paused") or self.store.get("paused"):
            blocked = "paused"
        between = [v for v in known if versions.key(v["version"]) <= versions.key(pick["version"])]
        return {
            "pick": pick,
            "version": self.name(pick),
            "newest": newest,
            "major": major,
            "blocked": blocked,
            "review": review,
            "ready": ready(pick),
            "slot": None if blocked else self.next_slot(ready(pick)),
            "between": between,
            "then": [v for v in steps[1:]],
            "rebuild": bool(pick["digest"]),
        }

    # --- doing ----------------------------------------------------------------------------------------------------------
    def tick(self):
        """Called every few seconds."""
        if self.store.get("halted"):
            return
        queued = self.store.runs("status='queued'", limit=1, newest=False)
        if queued:
            if queued[0]["asked_by"] == "plan" and queued[0]["kind"] == "update" and not self.still_due(queued[0]):
                self.store.drop_run(queued[0]["id"])
                return
            if not (self.is_quiet() and queued[0]["kind"] in ("update", "adopt", "drill", "rollback")):
                self.execute(queued[0])
            return
        last = when(self.store.get("checked"))
        if self.store.get("check_now") or not last or now() - last > dt.timedelta(hours=self.conf.check_hours):
            self.store.put("check_now", None)
            with self.busy:
                self.store.put("checking", True)
                try:
                    self.check()
                finally:
                    self.store.put("checking", None)
            self.plan_reviews()
            return
        today = f"{now():%F}"
        start = dt.datetime.combine(now().date(), self.conf.time).astimezone()
        if (
            self.store.get("slot") != today
            and start <= now() < start + dt.timedelta(hours=2)
            and now().weekday() in self.conf.days
            and not self.is_quiet()
        ):
            self.store.put("slot", today)
            with self.busy:
                self.check()
            for sid in self.conf.services:
                p = self.plan(sid)
                if p and not p["blocked"] and p["ready"] <= now():
                    self.try_queue(sid, "update", p)

    def plan_reviews(self):
        """Has the notes of a new line read as soon as it is out, so that the page can show them before the date."""
        if not self.agent.on:
            return
        for sid, conf in self.conf.services.items():
            p = self.plan(sid) if conf["mode"] != "watch" else None
            if p and conf.get("github") and not self.store.get(f"github:{conf['github']}"):
                continue  # GitHub did not answer yet; without its notes there is nothing to read
            if p and p["major"] and not p["review"] and not self.store.get(f"review-tried:{sid}:{p['version']}"):
                self.try_queue(sid, "review", p)

    def still_due(self, run):
        """The owner may have paused or skipped it since it was planned."""
        p = self.plan(run["service"]) if run["service"] in self.conf.services else None
        return bool(p and not p["blocked"] and p["version"] == self.name(run["target"]))

    def try_queue(self, sid, kind, p):
        try:
            self.queue(sid, kind, "plan", p)
        except Fail as e:
            self.say(f"{sid}: {words(e)}")

    def queue(self, sid, kind, who, p=None):
        with self.store.lock:
            state = self.store.service(sid)
            if self.store.runs("service=? and status in ('queued','running')", (sid,)):
                raise Fail("something is already planned or running for it")
            rid = self.store.add_run(
                sid,
                kind,
                who,
                state.get("version"),
                p["version"].split("@")[0] if p else None,
                p["pick"] if p else None,
            )
        self.wake.set()
        return rid

    def execute(self, run):
        self.rid, sid = run["id"], run["service"]
        self.store.change_run(self.rid, status="running", started=iso(now()))
        try:
            with self.busy:
                status, error = getattr(self, "do_" + run["kind"])(sid, run)
        except Refuse as e:
            status, error = "refused", words(e)
        except Fail as e:
            status, error = "failed", words(e)
        except Exception as e:
            traceback.print_exc()
            status, error = "failed", words(e)
        try:
            self.stage(None)
            self.store.change_run(self.rid, status=status, error=error, finished=iso(now()))
            self.say(f"end: {status}" + (f" ({error})" if error else ""))
            self.report(self.store.run(self.rid))
        finally:
            self.rid = None

    def report(self, run):
        title, box = self.conf.services[run["service"]]["title"], self.conf.box
        a, b, s, kind = run["version_from"], run["version_to"], run["status"], run["kind"]
        summary = ((run["extra"] or {}).get("review") or {}).get("summary")
        if kind == "update" and s == "ok":
            text = (
                f"✅ {box}: {title} {a} → {b}, checked and healthy."
                if a != b
                else f"✅ {box}: {title} {a}, rebuilt image installed, checked and healthy."
            )
            steps = (run["extra"] or {}).get("steps") or []
            if steps:
                text += "\nChanged on the way: " + "; ".join(step_words(x) for x in steps)
            self.tell(text)
        elif s == "halted":
            self.tell(
                f"🛑 {box}: {title} needs you now. {run['error']}\nBackup: {run['backup']}\nNo more updates until you press “It works again” in Belay."
            )
        elif kind == "rollback" and s == "ok":
            self.tell(f"↩️ {box}: {title} is back on {b}, checked and healthy.")
        elif kind == "adopt" and s == "ok":
            pass
        elif s in ("failed", "refused") and kind != "review":
            if run["asked_by"] == "plan" or kind == "update":
                self.tell(
                    f"⚠️ {box}: {title} stays on {a}. {b} was not installed: {(run['error'] or '')[:500]}"
                    + (f"\n{summary}" if summary else "")
                )
        elif kind == "review" and s == "ok" and (run["extra"] or {}).get("review", {}).get("decision") == "hold":
            self.tell(f"✋ {box}: {title} {b} waits for you. {summary}")

    # --- the four jobs
    def images(self, live, sid, pick):
        """Resolves a version to exact images, downloads them, and returns the new pins."""
        conf, pins = self.conf.services[sid], {}
        self.stage("download")
        for service, repo in live.repos().items():
            digest = sources.Registry(repo).digest(pick["tag"])
            if not digest:
                raise Fail(f"{repo}:{pick['tag']} does not exist")
            if pick["digest"] and service == conf["update"][0] and digest != pick["digest"]:
                raise Fail("it was built again in the meantime; the next check picks it up")
            ref = f"{repo}:{pick['tag']}@{digest}"
            self.docker.pull(ref)
            pins[service] = {"image": ref}
            self.say(f"{repo}:{pick['tag']} {digest[:19]}")
        return pins

    def running_pins(self, live, sid):
        """Names exactly what runs now, so that the way back does not depend on a tag or on the internet."""
        state, pins = self.store.service(sid), {}
        for service, repo in live.repos().items():
            old = (state.get("pins") or {}).get(service)
            _, image = live.running_image(service)
            digest = next(
                (
                    d.split("@")[1]
                    for d in image["RepoDigests"]
                    if d.split("@")[0].removeprefix("docker.io/") == repo.removeprefix("docker.io/")
                ),
                None,
            )
            if old and digest and old["image"].endswith(digest):
                pins[service] = old
            elif digest:
                tags = self.conf.services[sid]["tag"].replace("{v}", state["version"])
                known = next(
                    (
                        t["Tag"]
                        for t in [{"Tag": x.rpartition(":")[2]} for x in image.get("RepoTags") or []]
                        if versions.tag_regex(self.conf.services[sid]["tag"]).match(t["Tag"])
                    ),
                    None,
                )
                pins[service] = {
                    "image": f"{repo}:{known or self.real_tag(repo, sid, state['version']) or tags}@{digest}"
                }
            else:
                raise Refuse(f"the running image of {service} was not downloaded from a registry")
            sh(["docker", "tag", image["Id"], f"belay/keep/{sid}-{service}:{state['version']}"])
        return pins

    def real_tag(self, repo, sid, version):
        c = self.conf.services[sid]
        return sources.image_versions(repo, c["tag"], c.get("only")).get(version)

    def times(self, sid, live=True):
        c = self.conf.services[sid]
        return c.get("ready_seconds", 600), c.get("stable_seconds", 60) if live else 15

    def room(self, live):
        need = live.size_kb() * 2 / 1e6 + 3
        free = shutil.disk_usage(self.conf.backups).free / 1e9
        if free < need:
            raise Fail(f"only {free:.0f} GB free, it needs {need:.0f}")

    def new_backup(self, sid, label):
        d = self.conf.backups / sid / f"{now():%Y%m%d-%H%M%S}-{label}"
        d.mkdir(parents=True, mode=0o700)
        return d

    def make_copy(self, live):
        folder = self.conf.state / "copies"
        folder.mkdir(exist_ok=True, mode=0o700)
        return Copy(live, folder, self.say)

    def env_after(self, live, steps, pins):
        """Turns checked steps into settings of the pins, and commands to run."""
        pins, commands = json.loads(json.dumps(pins)), []
        for s in steps:
            env = live.model["services"][s["service"]].get("environment") or {}
            mine = pins[s["service"]].setdefault("env", {})
            if s["do"] == "set_env":
                mine[s["name"]] = s["value"]
            elif s["do"] == "remove_env":
                mine[s["name"]] = None
            elif s["do"] == "rename_env":
                mine[s["to"]] = str(env[s["name"]] or "").replace("$$", "$")
                mine[s["name"]] = None
            else:
                commands.append((s["service"], self.conf.services[live.sid]["commands"][s["command"]]))
        return pins, commands

    def case(self, live, sid, p, tried=()):
        c = self.conf.services[sid]
        notes = "\n\n".join(
            f"# {v['version']} ({v['published'] or 'no date'})\n{v['notes'] or 'no notes published'}"
            for v in p["between"]
        )
        return {
            "notes.md": notes[-140000:],
            "case.json": json.dumps(
                {
                    "service": c["title"],
                    "from": self.store.service(sid)["version"],
                    "to": p["version"],
                    "steps_already_tried": list(tried),
                    "compose_services": {
                        s: {
                            "image": sources.split_image(live.model["services"][s]["image"])[0],
                            "is_updated": s in live.update,
                            "command": live.model["services"][s].get("command"),
                            "variables": sorted((live.model["services"][s].get("environment") or {})),
                        }
                        for s in live.all
                    },
                    "commands": sorted(c["commands"]),
                },
                indent=1,
            ),
        }

    def checked(self, answer, live, sid):
        """An answer whose steps are not on the list counts as a hold."""
        if not answer:
            return None
        env = {s: set(live.model["services"][s].get("environment") or {}) for s in live.update}
        bad = agent_.check_steps(answer["steps"], self.conf.services[sid], env)
        if bad:
            self.say("steps refused: " + "; ".join(bad))
            answer = {
                **answer,
                "decision": "hold",
                "steps": [],
                "summary": answer["summary"]
                + " It asked for a change that Belay does not make by itself: "
                + "; ".join(bad)
                + ".",
            }
        return answer

    def review(self, live, sid, p):
        key = f"review:{sid}:{p['version']}"
        known = self.store.get(key)
        if known:
            return known
        self.stage("read")
        self.store.put(f"review-tried:{sid}:{p['version']}", iso(now()))
        answer = self.checked(self.agent.ask("review", sid, self.case(live, sid, p), self.say), live, sid)
        if answer:
            self.store.put(key, {**answer, "at": iso(now())})
        return answer

    def do_review(self, sid, run):
        p = self.plan(sid)
        if not p:
            return "ok", None
        answer = self.review(Live(self.docker, sid, self.conf.services[sid]), sid, p)
        self.store.change_run(self.rid, extra={"review": answer})
        return ("ok", None) if answer else ("failed", "the agent gave no usable answer")

    def do_update(self, sid, run):
        conf, state, pick = self.conf.services[sid], self.store.service(sid), run["target"]
        by_hand = run["asked_by"] != "plan"
        if not state.get("adopted"):
            raise Refuse("it has not passed its fire drill yet")
        live = Live(self.docker, sid, conf)
        self.room(live)
        self.say("is it well before we start?")
        base = live.healthy(None, 60, 3, self.say)
        p = self.plan(sid)
        major = versions.line(pick["version"], conf.get("major")) != versions.line(state["version"], conf.get("major"))
        review = None
        if major and self.agent.on and p:
            review = self.review(live, sid, {**p, "pick": pick, "version": self.name(pick)})
            if (not review or review["decision"] == "hold") and not by_hand:
                why = review["summary"] if review else "Nobody could read the release notes of this major version."
                self.store.set_service(sid, held={"version": self.name(pick), "why": why, "at": iso(now())})
                self.store.change_run(self.rid, extra={"review": review})
                raise Fail("held before anything was changed. " + why)
        old = self.running_pins(live, sid)
        new = self.images(live, sid, pick)
        keep_env = {s: x["env"] for s, x in (state.get("pins") or {}).items() if x.get("env")}
        for s, env in keep_env.items():
            new[s]["env"] = dict(env)
        steps = (review or {}).get("steps") or []
        for attempt in (1, 2):
            self.store.change_run(self.rid, extra={"review": review, "steps": steps})
            pins, commands = self.env_after(live, steps, new)
            try:
                self.on_copy(live, sid, old, pins, commands, base)
                self.for_real(live, sid, old, pins, commands, base, pick, state)
                self.arrived(sid, "update", pick["version"], new)
                return "ok", None
            except Fell as e:
                if e.back is False:
                    self.store.put("halted", {"service": sid, "run": self.rid, "at": iso(now()), "why": words(e)})
                    return "halted", words(e)
                answer = None
                if attempt == 1 and self.agent.on and p:
                    self.stage("read")
                    files = {
                        **self.case(live, sid, p, steps),
                        "failure.txt": f"stage: {e.stage}\n{words(e)}",
                        "logs.txt": e.logs,
                    }
                    answer = self.checked(self.agent.ask("repair", sid, files, self.say), live, sid)
                if answer and answer["decision"] == "go":
                    review, steps = answer, answer["steps"]
                    self.say("one more try: " + answer["summary"])
                    continue
                review = answer or review
                self.store.change_run(self.rid, extra={"review": review, "steps": steps})
                self.store.set_service(sid, held={"version": self.name(pick), "why": words(e)[:600], "at": iso(now())})
                return "failed", words(e)
        raise Fail("no more tries")

    def arrived(self, sid, kind, version, pins, digest=None):
        """The new version is healthy: remember it. Also called by recover(), when the power went right after that."""
        digest = digest or pins[self.conf.services[sid]["update"][0]]["image"].split("@")[1]
        if kind == "adopt":
            self.store.set_service(sid, adopted=iso(now()))
        elif kind == "rollback":
            self.store.set_service(sid, version=version, digest=digest, since=iso(now()))
        else:
            self.store.set_service(sid, version=version, digest=digest, since=iso(now()), held=None)
        for afterwards in (self.tidy, self.look_up):
            try:
                afterwards(sid)
            except Exception as e:
                self.say(f"later: {words(e)}")

    def on_copy(self, live, sid, old, new, commands, base):
        """The new version on copied data, cut off from everything. Fell(back=None): the live service was not touched."""
        self.stage("copy")
        copy = self.make_copy(live)
        try:
            copy.pin({**old, **new})
            for service, args in commands:
                copy.once(service, args)
            copy.up()
            copy.healthy(base, *self.times(sid, False), self.say)
            self.say("the copy is healthy")
        except Exception as e:
            logs = ""
            try:
                logs = copy.logs()
            except Exception as e2:
                self.say(words(e2))
            raise Fell(f"it failed on the copy, the real one was not touched: {words(e)}", "copy", None, logs) from None
        finally:
            copy.destroy()

    def for_real(self, live, sid, old, new, commands, base, pick, state):
        folder = self.new_backup(sid, f"before-{pick['version']}")
        self.store.change_run(self.rid, backup=str(folder))
        ready, stable = self.times(sid)
        hop(
            live,
            self.pinner(live, sid),
            old,
            new,
            folder,
            base,
            self.stage,
            self.say,
            ready,
            stable,
            commands,
            meta={"service": sid, "from": state["version"], "to": pick["version"], "digest": state.get("digest")},
        )

    def do_drill(self, sid, run):
        """Proves on a copy that a failed update brings back the old version and its data, byte for byte."""
        live = Live(self.docker, sid, self.conf.services[sid])
        self.look_up(sid)
        self.room(live)
        old = self.running_pins(live, sid)
        p = self.plan(sid)
        new = self.images(live, sid, p["pick"]) if p else old
        self.stage("drill", f"with {p['version'].split('@')[0]}" if p else "with the same version")
        copy = self.make_copy(live)
        folder = copy.root / "backup"
        try:
            copy.pin(old)
            copy.up()
            ready, stable = self.times(sid, False)
            base = copy.healthy(None, ready, stable, self.say)
            self.say("the copy runs like the original; now an update that goes wrong")
            for n, target in enumerate([new, old] if p else [old]):
                try:
                    hop(
                        copy,
                        copy.pin,
                        old,
                        target,
                        folder.with_name(f"backup-{n}"),
                        base,
                        lambda s: self.say(f"copy: {STAGES[s].lower()}"),
                        self.say,
                        ready,
                        stable,
                        spoil=copy.spoil,
                    )
                except Fell as e:
                    if not e.back:
                        raise Fail(f"the drill failed, so Belay will not update it: {words(e)}") from None
                    if "forced failure" in words(e):
                        break
                    self.say(
                        f"the new version does not work on the copy, and going back did; the drill goes on with the same version: {words(e)}"
                    )
            else:
                raise Fail("the drill did not fail as it should")
            self.say("drill passed: the old version and its data came back")
        finally:
            copy.destroy()
        self.store.set_service(sid, drill={"at": iso(now()), "run": self.rid})
        return "ok", None

    def do_adopt(self, sid, run):
        """The drill, then the same version once more under Belay's own pin."""
        conf = self.conf.services[sid]
        self.do_drill(sid, run)
        live = Live(self.docker, sid, conf)
        base = live.healthy(None, 60, 3, self.say)
        pins, state = self.running_pins(live, sid), self.store.service(sid)
        folder = self.new_backup(sid, "before-belay")
        self.store.change_run(self.rid, backup=str(folder), version_to=state["version"])
        ready, stable = self.times(sid)
        try:
            hop(
                live,
                self.pinner(live, sid),
                {},
                pins,
                folder,
                base,
                self.stage,
                self.say,
                ready,
                stable,
                meta={"service": sid, "from": state["version"], "to": state["version"], "digest": state.get("digest")},
            )
        except Fell as e:
            if e.back is False:
                self.store.put("halted", {"service": sid, "run": self.rid, "at": iso(now()), "why": words(e)})
                return "halted", words(e)
            raise
        self.arrived(sid, "adopt", state["version"], pins)
        return "ok", None

    def way_back(self, sid):
        """The last successful update, if its backup is still there."""
        for r in self.store.runs("service=? and kind in ('update','rollback') and status='ok'", (sid,), 1):
            f = pathlib.Path(r["backup"] or "/nonexistent") / "backup.json"
            if r["kind"] == "update" and f.is_file() and self.store.service(sid).get("version") == r["version_to"]:
                b = json.loads(f.read_text())
                return {
                    "run": r["id"],
                    "version": r["version_from"],
                    "from": r["version_to"],
                    "at": b["at"],
                    "data": bool(b["saved"]),
                    "folder": r["backup"],
                }
        return None

    def do_rollback(self, sid, run):
        """Back to before the last update, data included. What is there now is backed up first."""
        conf, state, back = self.conf.services[sid], self.store.service(sid), self.way_back(sid)
        if not back:
            raise Fail("there is no backup to go back to")
        live = Live(self.docker, sid, conf)
        self.room(live)
        now_pins, pin = self.running_pins(live, sid), self.pinner(live, sid)
        target = json.loads((pathlib.Path(back["folder"]) / "backup.json").read_text())
        safety = self.new_backup(sid, f"before-going-back-to-{back['version']}")
        self.store.change_run(self.rid, backup=str(safety), version_to=back["version"])
        ready, stable = self.times(sid)
        self.stage("backup")
        try:
            live.stop()
            saved = live.save_data(safety)
            write_private(
                safety / "backup.json",
                json.dumps(
                    {
                        "service": sid,
                        "from": state["version"],
                        "to": back["version"],
                        "digest": state.get("digest"),
                        "old": now_pins,
                        "new": target["old"],
                        "saved": saved,
                        "to_digest": target.get("digest"),
                        "base": [],
                        "at": iso(now()),
                    }
                ),
            )
            self.stage("update")
            pin(target["old"] or now_pins)
            live.restore_data(pathlib.Path(back["folder"]), target["saved"])
            live.up()
            self.stage("check")
            live.healthy(target["base"], ready, stable, self.say)
            (safety / "done").touch()
        except Exception as e:
            text = words(e)
            try:
                self.stage("back")
            except Exception as e2:
                self.say(f"cannot record the step: {words(e2)}")
            try:
                if (safety / "backup.json").is_file():
                    put_back(live, pin, safety, self.say)
                else:
                    live.up()
                live.healthy(None, ready, 20, self.say)
            except Exception as e2:
                self.store.put(
                    "halted", {"service": sid, "run": self.rid, "at": iso(now()), "why": f"{text}. {words(e2)}"}
                )
                return "halted", f"{text}. {words(e2)}"
            raise Fail(f"going back to {back['version']} did not work, {state['version']} runs again: {text}") from None
        self.went_back(sid, state["version"], state.get("digest"), back["version"], target["old"], target.get("digest"))
        return "ok", None

    def went_back(self, sid, left, left_digest, version, pins, digest):
        """The version that was left is not offered again; for a rebuild that is this very image, not the number."""
        name = f"{left}@{left_digest[-12:]}" if left == version and left_digest else left
        self.store.skip(sid, name, "you went back from it")
        self.arrived(sid, "rollback", version, pins, digest)

    def tidy(self, sid):
        """Keeps the newest backups and the images that belong to them."""
        folder, keep = self.conf.backups / sid, int(self.conf.services[sid].get("keep", 3))
        for old in sorted(d for d in folder.iterdir() if d.is_dir() and not d.is_symlink())[:-keep]:
            shutil.rmtree(old)
        need = {self.store.service(sid).get("version")}
        for d in folder.iterdir():
            b = d / "backup.json"
            if b.is_file():
                need.add(json.loads(b.read_text()).get("from"))
        for service in self.conf.services[sid]["update"]:
            repo = f"belay/keep/{sid}-{service}"
            for tag in sh(["docker", "images", "--format", "{{.Tag}}", repo], check=False).stdout.split():
                if tag not in need:
                    sh(["docker", "image", "rm", f"{repo}:{tag}"], check=False)

    # --- after a power cut ------------------------------------------------------------------------------------------------
    def recover(self):
        """A run was cut off. Its copy is thrown away; a live change is undone, once, from its backup."""
        for name in {
            x for x in sh(["docker", "ps", "-aq", "--filter", "label=belay.helper=1"], check=False).stdout.split()
        }:
            sh(["docker", "rm", "-f", name], check=False)
        for p in {
            x
            for x in sh(
                [
                    "docker",
                    "ps",
                    "-a",
                    "--filter",
                    "label=belay.copy",
                    "--format",
                    '{{.Label "com.docker.compose.project"}}',
                ],
                check=False,
            ).stdout.split()
            if re.fullmatch(r"belay-[0-9a-f]{8}", x)
        }:
            sh(["docker", "compose", "-p", p, "down", "-v", "--remove-orphans"], check=False)
        copies = self.conf.state / "copies"
        if copies.is_dir() and any(copies.iterdir()):
            self.docker.run(
                "find /p -mindepth 1 -maxdepth 1 -name 'belay-*' -exec rm -rf {} +", [(copies, "/p", "rw")], check=False
            )
        self.store.put("checking", None)
        for run in self.store.runs("status='running'"):
            self.rid, sid = run["id"], run["service"]
            try:
                self.say("this run was cut off")
                error, status = "it was cut off", "failed"
                folder = pathlib.Path(run["backup"] or "/nonexistent")
                managed = sid in self.conf.services and self.conf.services[sid]["mode"] != "watch"
                if managed:
                    self.thaw(sid)
                if managed and (folder / "done").is_file():
                    b = json.loads((folder / "backup.json").read_text())
                    if run["kind"] == "rollback":
                        self.went_back(sid, b["from"], b["digest"], b["to"], b["new"], b.get("to_digest"))
                    else:
                        self.arrived(sid, run["kind"], b["to"], b["new"])
                    error, status = None, "ok"
                elif managed and run["stage"] in ("backup", "update", "check", "back"):
                    live = Live(self.docker, sid, self.conf.services[sid])
                    self.stage("back")
                    ready, _ = self.times(sid)
                    b = {}
                    if (folder / "backup.json").is_file():
                        b = put_back(live, self.pinner(live, sid), folder, self.say)
                    else:
                        live.up()
                    live.healthy(b.get("base") or None, ready, 20, self.say)
                    error = "it was cut off; the version from before is back and healthy"
                if run["target"] and run["kind"] == "update" and status != "ok":
                    self.store.set_service(
                        sid,
                        held={
                            "version": self.name(run["target"]),
                            "why": "The update was cut off, for example by a restart.",
                            "at": iso(now()),
                        },
                    )
            except Exception as e:
                status, error = "halted", f"it was cut off, and going back failed: {words(e)}"
                self.store.put("halted", {"service": sid, "run": self.rid, "at": iso(now()), "why": error})
            self.stage(None)
            self.store.change_run(self.rid, status=status, error=error, finished=iso(now()))
            self.report(self.store.run(self.rid))
            self.rid = None

    def thaw(self, sid):
        """A copy freezes the live containers for a moment. If the power went just then, they are still frozen."""
        for s, c in Live(self.docker, sid, self.conf.services[sid]).containers().items():
            if c and c["State"].get("Paused"):
                self.say(f"{s} was still frozen")
                sh(["docker", "unpause", c["Id"]], check=False)

    def loop(self):
        self.say(f"Belay {__version__} on {self.conf.box}: {len(self.conf.services)} services")
        self.recover()
        while not self.stopping:
            try:
                self.tick()
            except Exception as e:
                traceback.print_exc()
                self.say(f"tick: {words(e)}")
            self.wake.wait(5)
            self.wake.clear()


def version_hint(config, repo):
    """What an image says about itself: a label, or a variable such as PG_VERSION or NGINX_VERSION."""
    env = dict(x.split("=", 1) for x in config.get("Env") or [] if "=" in x)
    name = repo.rpartition("/")[2].upper().replace("-", "_")
    said = [(config.get("Labels") or {}).get("org.opencontainers.image.version")]
    said += [env.get(k) for k in (f"{name}_VERSION", "PG_VERSION", "APP_VERSION", "VERSION")]
    return next((m for m in (re.search(r"\d+(\.\d+)+", x or "") for x in said) if m), None)


def step_words(s):
    return {
        "set_env": f"{s.get('name')} set to {s.get('value')}",
        "rename_env": f"{s.get('name')} renamed to {s.get('to')}",
        "remove_env": f"{s.get('name')} removed",
        "run": f"ran {s.get('command')}",
    }[s["do"]]
