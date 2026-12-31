import datetime
import json
import threading

import pytest

from belay import agent, api, hop, sources, stack, versions
from belay.config import Config
from belay.engine import Engine
from belay.store import Store
from belay.util import Fail, Refuse, redact


def test_steps_stop_at_every_line():
    assert versions.path("3.8.3", ["3.8.4", "3.9.0", "4.0.1", "4.0.0", "5.1.0", "3.8.3", "3.1.0"]) == [
        "3.9.0",
        "4.0.1",
        "5.1.0",
    ]
    assert versions.path("0.18.0", ["0.18.4", "0.19.1", "0.19.0"]) == ["0.18.4", "0.19.1"]
    assert versions.path("2026.10.1", ["2026.10.4", "2026.11.3", "2026.12.2"], 2) == [
        "2026.10.4",
        "2026.11.3",
        "2026.12.2",
    ]
    assert versions.path("1.2", ["1.2"]) == []


def test_tags():
    rx = versions.tag_regex("{v}-alpine")
    assert rx.match("17.10-alpine")[1] == "17.10" and rx.match("v1.2.3-alpine")
    assert not rx.match("17.10-alpine3.20") and not rx.match("17-alpine") and not rx.match("latest")
    with pytest.raises(ValueError):
        versions.tag_regex("alpine")
    assert sources.split_image("ghcr.io/a/b:1.2@sha256:ff") == ("ghcr.io/a/b", "1.2", "sha256:ff")
    assert sources.split_image("localhost:5000/x") == ("localhost:5000/x", None, None)
    assert sources.split_image("postgres:17-alpine")[0] == "postgres"


def test_moving_tags_are_no_release(monkeypatch):
    monkeypatch.setattr(
        sources.Registry, "tags", lambda self: ["2.9", "2.9.1", "v3.0.0", "3", "latest", "2.10.0-rc1", "2.10.0"]
    )
    assert sources.image_versions("x", "{v}") == {"2.9.1": "2.9.1", "3.0.0": "v3.0.0", "2.10.0": "2.10.0"}


def test_breaking_parts():
    notes = "# 3.0\n## New\nshiny\n## Breaking changes\n- A is now B\n### More\ntext\n## Fixes\n- x\n- feat!: dropped C (breaking)\n"
    got = sources.breaking_parts(notes)
    assert "A is now B" in got and "text" in got and "dropped C" in got and "shiny" not in got and "- x" not in got


def test_secrets_are_hidden():
    t = redact(
        'PG_PASSWORD=hunter2 "api_key": "abc" postgres://me:pw@db/x MY_SECRET_THING: zzz 123456789:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA'
    )
    for secret in ("hunter2", "abc", ":pw@", "zzz", "AAAAAAAA"):
        assert secret not in t


def conf(tmp_path, **c):
    return {
        "state": str(tmp_path / "s"),
        "schedule": {"time": "10:30"},
        "services": {
            "app": {
                "dir": str(tmp_path),
                "update": ["web"],
                "data": "none",
                "check": {"url": "http://127.0.0.1:1/"},
                **c,
            }
        },
    }


def test_config_says_everything_that_is_wrong(tmp_path):
    raw = conf(tmp_path)
    del raw["services"]["app"]["data"]
    raw["services"]["app"].update(mode="yolo", update=[], colour="red")
    with pytest.raises(Fail) as e:
        Config(raw)
    for text in ("no backup, no update", "mode must be", "'update' must list", "unknown setting 'colour'"):
        assert text in str(e.value)
    assert Config({**conf(tmp_path), "schedule": {"time": 630}}).time.hour == 10  # YAML reads 10:30 as a number


class Live:
    """Just enough of a live service for the copy's rules."""

    def __init__(self, tmp_path, web, **more):
        self.sid, self.all, self.data = "app", ["web", *more], [str(tmp_path / "data")]
        self.ignored = [str(tmp_path / "sock"), "real_v"]
        self.model = {
            "name": "real",
            "services": {"web": {"image": "x:1", **web}, **more},
            "volumes": {"v": {"name": "real_v"}},
            "networks": {"default": {"name": "real_default"}},
        }

    mounts = stack.Live.mounts


def bind(source, target="/d", ro=False):
    return {"type": "bind", "source": str(source), "target": target, "read_only": ro}


def test_copy_is_cut_off(tmp_path):
    live = Live(
        tmp_path,
        {
            "container_name": "real",
            "ports": [{"published": "80", "target": 80}],
            "networks": {"proxy": None},
            "labels": {"traefik.enable": "true"},
            "volumes": [bind(tmp_path / "data"), bind(tmp_path / "data/sub", "/s"), bind("/etc/ssl", "/ssl", True)],
            "environment": {"A": "1"},
        },
    )
    p = stack.isolate(live, [str(tmp_path / "copy/data/0")], tmp_path / "copy", "belay-1", "belay-1-net")
    web = p["services"]["web"]
    assert not {"ports", "container_name"} & web.keys() and web["labels"] == {"belay.copy": "app"}
    assert p["networks"] == {"default": {"internal": True}} and web["networks"] == {"default": {"aliases": ["real"]}}
    assert [v["source"] for v in web["volumes"]] == [
        str(tmp_path / "copy/data/0"),
        str(tmp_path / "copy/data/0/sub"),
        "/etc/ssl",
    ]


@pytest.mark.parametrize(
    "web",
    [
        {"privileged": True},
        {"pid": "host"},
        {"cap_add": ["SYS_ADMIN"]},
        {"cap_add": ["CAP_NET_ADMIN"]},
        {"devices": [{"source": "/dev/dri"}]},
        {"network_mode": "container:x"},
        {"volumes": [bind("/var/run/docker.sock", "/s", True)]},
        {"volumes": [bind("/run/x", "/s")]},
        {"volumes": [bind("/", "/host", True)]},
        {"build": {"context": "."}},
    ],
)
def test_copy_is_refused(tmp_path, web):
    with pytest.raises(Refuse):
        stack.isolate(Live(tmp_path, web), [str(tmp_path / "copy/data/0")], tmp_path / "copy", "n", "h")


def test_last_word_looks_at_the_result(tmp_path):
    root = tmp_path / "copy"
    good = {"services": {"web": {"volumes": [bind(root / "data/0")]}}, "networks": {"default": {"internal": True}}}
    stack.check_isolated(good, None, root)
    for bad in (
        {"volumes": [bind(tmp_path / "data")]},
        {"volumes": [{"type": "volume", "source": "real_v", "target": "/d"}]},
        {"volumes": [], "network_mode": "host"},
        {"volumes": [], "ports": [1]},
    ):
        with pytest.raises(Refuse):
            stack.check_isolated({**good, "services": {"web": bad}}, None, root)
    with pytest.raises(Refuse):
        stack.check_isolated({**good, "networks": {"default": {}}}, None, root)


def test_agent_cannot_leave_the_list():
    c, env = {"update": ["web"], "commands": {"migrate": ["x"]}}, {"web": {"OLD", "DB_PASSWORD"}}
    ok = [
        {"do": "rename_env", "service": "web", "name": "OLD", "to": "NEW"},
        {"do": "run", "service": "web", "command": "migrate"},
        {"do": "set_env", "service": "web", "name": "MODE", "value": "x"},
        {"do": "rename_env", "service": "web", "name": "DB_PASSWORD", "to": "DATABASE_PASSWORD"},
    ]
    assert agent.check_steps(ok, c, env) == []
    for bad in (
        {"do": "run", "service": "web", "command": "rm -rf /"},
        {"do": "set_env", "service": "db", "name": "A", "value": "1"},
        {"do": "set_env", "service": "web", "name": "LD_PRELOAD", "value": "x"},
        {"do": "set_env", "service": "web", "name": "DB_PASSWORD", "value": "x"},
        {"do": "set_env", "service": "web", "name": "A: b", "value": "x"},
        {"do": "rename_env", "service": "web", "name": "NOPE", "to": "X"},
        {"do": "set_env", "service": "web", "name": "A", "value": "x\nimage: evil"},
        {"do": "shell", "service": "web", "name": "A"},
        {"do": "rename_env", "service": "web", "name": "OLD", "to": "NODE_OPTIONS"},
    ):
        assert agent.check_steps([bad], c, env), bad


@pytest.fixture
def engine(tmp_path):
    e = Engine(Config(conf(tmp_path, mode="auto", wait_days=0)))
    e.store.set_service("app", version="1.0.0", adopted="2026-01-01T00:00:00+00:00")
    return e


def know(e, *vs):
    for v in vs:
        e.store.know("app", v, "", v, "2026-01-01T00:00:00Z", None, "")


def test_plan(engine):
    e = engine
    assert e.plan("app") is None
    know(e, "1.0.1", "1.1.0", "2.0.0")
    p = e.plan("app")
    assert p["version"] == "1.1.0" and not p["major"] and p["then"] == ["2.0.0"] and p["slot"] and not p["blocked"]
    e.store.set_service("app", held={"version": "1.1.0", "why": "x"})
    assert e.plan("app")["blocked"] == "held" and e.plan("app")["version"] == "1.1.0"  # never back to 1.0.1
    know(e, "1.1.1")
    assert e.plan("app")["version"] == "1.1.1" and not e.plan("app")["blocked"]
    e.store.set_service("app", held=None, skipped={"1.1.1": "you"})
    p = e.plan("app")
    assert p["version"] == "2.0.0" and p["major"] and p["blocked"] == "asks" and p["slot"] is None
    e.agent.on = True
    assert not e.plan("app")["blocked"]
    e.store.put("review:app:2.0.0", {"decision": "hold", "summary": "x", "steps": []})
    assert e.plan("app")["blocked"] == "review"


def test_a_new_service_never_updates_by_itself(engine):
    engine.store.set_service("app", adopted=None)
    know(engine, "1.0.1")
    assert engine.plan("app")["blocked"] == "new"
    assert not api.answer(engine, json.dumps({"do": "update", "service": "app", "version": "1.0.1"}))["ok"]


def test_the_door_is_narrow(engine):
    know(engine, "1.0.1")
    for a in (
        {"do": "loop"},
        {"do": "__class__"},
        {"do": "update", "service": "../x", "version": "1.0.1"},
        {"do": "update", "service": "app", "version": "9.9.9"},
        {"do": "detail", "service": ["app"]},
        {"do": "update", "service": "app", "version": "1.0.1; rm"},
        {"do": "rollback", "service": "app", "run": 1},
        {"service": "app"},
    ):
        assert not api.answer(engine, json.dumps(a))["ok"], a
    assert not api.answer(engine, "[1]")["ok"] and not api.answer(engine, "nonsense")["ok"]
    assert api.answer(engine, json.dumps({"do": "overview"}))["ok"]


def test_store_from_many_threads(tmp_path):
    s = Store(tmp_path / "x.db")
    rid = s.add_run("a", "update", "you")
    threads = [threading.Thread(target=lambda: [s.add_log(rid, "x") for _ in range(20)]) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert s.run(rid)["log"].count("x") == 100


def test_copy_never_gets_the_ignored_thing_itself(tmp_path):
    v = {"type": "volume", "source": "v", "target": "/sock", "read_only": True}
    live = Live(
        tmp_path,
        {"volumes": [v, bind(tmp_path / "sock/a", "/a")]},
        db={"image": "db:1", "volumes": [{**v, "read_only": False}]},
    )
    p = stack.isolate(live, [str(tmp_path / "copy/data/0")], tmp_path / "copy", "n", "h")
    web, db = p["services"]["web"]["volumes"], p["services"]["db"]["volumes"]
    assert web[0]["source"] == db[0]["source"] and web[0]["source"].startswith(str(tmp_path / "copy/scratch/"))
    assert web[1]["source"].endswith("/a") and web[1]["source"].startswith(str(tmp_path / "copy/scratch/"))
    live.ignored = []
    with pytest.raises(Refuse, match="data or ignore"):
        stack.isolate(live, [str(tmp_path / "copy/data/0")], tmp_path / "copy2", "n", "h")


def test_copy_never_reaches_a_socket(tmp_path_factory):
    import socket
    import tempfile

    with tempfile.TemporaryDirectory(dir="/tmp") as d, socket.socket(socket.AF_UNIX) as s:
        s.bind(d + "/x")
        tmp = tmp_path_factory.mktemp("s")
        with pytest.raises(Refuse, match="socket"):
            stack.isolate(Live(tmp, {"volumes": [bind(d, "/x", True)]}), [str(tmp / "c/data/0")], tmp / "c", "n", "h")


def test_folders_that_touch(tmp_path):
    (tmp_path / "data/sub").mkdir(parents=True)
    (tmp_path / "link").symlink_to(tmp_path / "data")
    data = [str(tmp_path / "data"), "vol"]
    for x in ("data", "data/sub", "link", "link/sub", ""):
        assert stack.overlaps(str(tmp_path / x), data)
    assert stack.overlaps("vol", data) and not stack.overlaps("vol2", data)
    assert not stack.overlaps(str(tmp_path / "data2"), data) and not stack.overlaps(None, data)


def test_config_one_folder_two_files(tmp_path):
    raw = conf(tmp_path)
    app = raw["services"]["app"]
    raw["services"]["b"] = {**app, "dir": str(tmp_path) + "/", "update": ["other"]}
    c = Config(json.loads(json.dumps(raw)))
    assert c.services["b"]["dir"] == c.services["app"]["dir"]
    raw["services"]["b"] = {**app, "file": "other.yml", "data": "none"}
    app["data"] = "none"
    with pytest.raises(Fail) as e:
        Config(raw)
    assert "different compose files" in str(e.value) and "already updates 'web'" in str(e.value)


def test_a_rebuild_you_left_is_not_offered_again(engine):
    e = engine
    e.tidy = e.look_up = lambda sid: None
    e.store.know("app", "1.0.0", "sha256:" + "b" * 64, "1.0.0", None, None, "")
    assert e.plan("app")["version"] == "1.0.0@" + "b" * 12
    e.went_back("app", "1.0.0", "sha256:" + "b" * 64, "1.0.0", {}, "sha256:" + "a" * 64)
    assert e.plan("app") is None
    know(e, "1.0.1")
    e.went_back("app", "1.0.1", "sha256:" + "c" * 64, "1.0.0", {}, "sha256:" + "a" * 64)
    assert e.plan("app") is None and e.store.service("app")["version"] == "1.0.0"


def test_pause_also_stops_what_was_already_planned(engine, monkeypatch):
    e, done = engine, []
    monkeypatch.setattr(e, "execute", done.append)
    know(e, "1.0.1")
    e.queue("app", "update", "plan", e.plan("app"))
    e.store.put("paused", True)
    e.tick()
    assert not done and not e.store.runs()
    e.store.put("paused", None)
    e.queue("app", "update", "plan", e.plan("app"))
    e.tick()
    assert len(done) == 1
    e.try_queue("app", "update", e.plan("app"))  # already there: said, not raised


class Fake:
    """A stack that writes down what happens to it."""

    others = []

    def __init__(self, **fail):
        self.did, self.fail = [], fail

    def __getattr__(self, name):
        def f(*a, **k):
            self.did.append(name)
            n = self.fail.get(name, 0)
            if n:
                self.fail[name] = n - 1
                raise Fail(f"{name} broke")
            return [] if name in ("save_data", "healthy") else ""

        return f


def do_hop(s, folder, **k):
    pins, stages = [], []
    try:
        hop.hop(s, pins.append, {"a": "old"}, {"a": "new"}, folder, [], stages.append, lambda t: None, **k)
        return "ok", pins, stages
    except hop.Fell as e:
        return e.back, pins, stages


def test_hop(tmp_path):
    s = Fake()
    assert do_hop(s, tmp_path / "1") == ("ok", [{"a": "new"}], ["backup", "update", "check"])
    assert s.did == ["stop", "save_data", "up", "healthy"] and (tmp_path / "1/done").exists()
    with pytest.raises(Fail, match="was finished"):  # never throws away what was written since
        hop.put_back(s, lambda p: None, tmp_path / "1", lambda t: None)

    s = Fake(healthy=1)
    assert do_hop(s, tmp_path / "2") == (True, [{"a": "new"}, {"a": "old"}], ["backup", "update", "check", "back"])
    assert s.did == ["stop", "save_data", "up", "healthy", "logs", "stop", "restore_data", "up", "healthy"]
    assert not (tmp_path / "2/done").exists() and (tmp_path / "2/returned").exists()
    s.did.clear()
    hop.put_back(s, lambda p: None, tmp_path / "2", lambda t: None)
    assert s.did == ["up"]  # the data goes back once

    assert do_hop(Fake(save_data=1), tmp_path / "3")[0] is None  # nothing had changed
    s = Fake(save_data=1, up=1)
    assert do_hop(s, tmp_path / "4")[0] is False and "restore_data" not in s.did
    assert do_hop(Fake(up=2), tmp_path / "5")[0] is False
    assert do_hop(Fake(once=1), tmp_path / "6", commands=[("a", ["x"])])[0] is True


def test_who_waits_for_whom(tmp_path):
    calls = []

    class S(stack.Stack):
        def compose(self, *a, **k):
            calls.append((a[-1], "--wait" in a))

    model = {"services": {"app": {"depends_on": {"db": {}}}, "db": {}}}
    S(None, "x", {"update": ["app"], "with": ["db"]}, model).up()
    S(None, "x", {"update": ["db"], "with": ["app"]}, model).up()
    assert calls == [("db", True), ("app", False)] * 2


def test_what_an_image_says_about_itself():
    from belay.engine import version_hint

    assert version_hint({"Env": ["PATH=/x", "PG_VERSION=17.7"]}, "postgres")[0] == "17.7"
    assert version_hint({"Env": ["NGINX_VERSION=1.30.2"], "Labels": None}, "library/nginx")[0] == "1.30.2"
    assert version_hint({"Labels": {"org.opencontainers.image.version": "v3.8.3"}}, "traefik")[0] == "3.8.3"
    assert version_hint({"Labels": {"org.opencontainers.image.version": "main"}}, "x") is None


def test_github_is_not_asked_twice(engine, monkeypatch):
    e, asked = engine, []

    def ask(repo, token):
        asked.append(repo)
        if len(asked) > 2:
            raise Fail("GitHub answered 403")
        return {"1.0.0": {"date": None, "url": None, "notes": "x"}}

    monkeypatch.setattr(sources, "github_releases", ask)
    c = {"github": "a/b", "title": "A"}
    assert e.releases(c, "1.0.0") == e.releases(c, "1.0.0") and len(asked) == 1
    old = e.store.get("github:a/b")
    e.store.put("github:a/b", {**old, "at": "2026-01-01T00:00:00+00:00"})
    e.releases(c, "1.0.0")
    assert len(asked) == 2
    e.store.put("github:a/b", {**old, "at": "2026-01-01T00:00:00+00:00"})
    assert "1.0.0" in e.releases(c, "1.0.0") and len(asked) == 3  # better old notes than none


def test_an_engine_that_stops_halfway_is_offline():
    import socket
    import tempfile
    import threading

    from belay import api

    path = tempfile.mkdtemp(prefix="belay-") + "/s"  # the path of a socket must be short
    with socket.socket(socket.AF_UNIX) as s:
        s.bind(path)
        s.listen(1)

        def stop_halfway():
            c, _ = s.accept()
            c.recv(1000)
            c.close()

        threading.Thread(target=stop_halfway, daemon=True).start()
        with pytest.raises(ConnectionError):
            api.call(path, "overview", timeout=5)


def test_the_engine_knows_its_own_container(tmp_path):
    from belay.stack import own_container

    me, other = "a" * 64, "b" * 64
    f = tmp_path / "mountinfo"
    f.write_text(
        "36 35 0:33 / / rw - overlay overlay rw\n"
        f"41 36 8:1 /var/lib/docker/containers/{me}/resolv.conf /etc/resolv.conf rw,relatime - ext4 /dev/sda1 rw\n"
        f"42 36 8:1 /var/lib/docker/containers/{me}/hostname /etc/hostname rw,relatime - ext4 /dev/sda1 rw\n"
    )
    assert own_container(f) == me
    f.write_text(f"90 30 0:50 / /var/lib/docker/containers/{other}/mounts/shm rw - tmpfs shm rw\n")
    assert own_container(f) is None  # on the server itself, where the containers' own mounts are visible
    assert own_container(tmp_path / "nothing") is None


def watched(monkeypatch, *looks):
    """A stack whose one container shows these (restarts, seconds it runs) one after the other, then the last for ever."""
    clock, looks = [1_800_000_000.0], list(looks)
    monkeypatch.setattr(stack.time, "time", lambda: clock[0])
    monkeypatch.setattr(stack.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    s = object.__new__(stack.Stack)
    s.conf, s.update = {"check": {}, "counts": []}, ["db"]
    s.last_words = lambda c: "its last words"
    started = {}

    def containers():
        n, up = looks.pop(0) if len(looks) > 1 else looks[0]
        at = started.setdefault(n, clock[0] - up)  # it starts again only when the number goes up
        at = datetime.datetime.fromtimestamp(at, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.123456789Z")
        return {"app": {"Id": "x", "RestartCount": n, "State": {"Running": True, "ExitCode": 0, "StartedAt": at}}}

    s.containers = containers
    return s


def test_a_rough_start_long_ago_is_forgotten(monkeypatch):
    assert watched(monkeypatch, (6, 3 * 86400)).healthy(None, 60, 3) == []
    assert watched(monkeypatch, (40, 3 * 86400)).healthy(None, 60, 3) == []


def test_a_crash_loop_is_still_seen(monkeypatch):
    # between two crashes it looks well, and the check before an update is short
    with pytest.raises(Fail, match="restarted 9 times"):
        watched(monkeypatch, (9, 5)).healthy(None, 60, 3)
    # it restarts while we wait for it: no use in waiting any longer
    s = watched(monkeypatch, *[(n, 1) for n in range(6, 13)])
    with pytest.raises(stack.Final, match="keeps restarting"):
        s.healthy(None, 600, 3)
    # one restart while being watched is one too many
    with pytest.raises(Fail, match="while being watched"):
        watched(monkeypatch, (0, 500), (1, 0)).healthy(None, 60, 3)


def test_a_rough_start_just_now_gets_time_to_settle(monkeypatch):
    assert watched(monkeypatch, (6, 5)).healthy(None, 600, 3) == []


def test_the_documents_name_this_version():
    import pathlib
    import re

    from belay import __version__

    root = pathlib.Path(__file__).parent.parent
    for name in ("README.md", "compose.yaml", "docs/install.md"):
        found = re.findall(r"joel/belay(?::|@v|/v)(\d+\.\d+\.\d+)", (root / name).read_text())
        assert found and set(found) == {__version__}, name
