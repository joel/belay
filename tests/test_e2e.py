"""The engine against a real Docker daemon, a real registry and an app that breaks on purpose.

Needs Docker and about five minutes: BELAY_E2E=1 pytest tests/test_e2e.py"""

import json
import os
import pathlib
import shutil
import subprocess
import time
import urllib.request

import pytest

from belay import api, stack
from belay.config import Config
from belay.engine import Engine
from belay.util import Fail

pytestmark = pytest.mark.skipif(not os.environ.get("BELAY_E2E"), reason="set BELAY_E2E=1")
HERE = pathlib.Path(__file__).parent / "e2e"
ROOT = pathlib.Path(os.environ.get("BELAY_E2E_DIR", "/tmp/belay-e2e"))
REPO = "localhost:5055/notes"

COMPOSE = """name: e2e-{id}
services:
  app:
    image: {repo}:1
    container_name: e2e-{id}
    restart: unless-stopped
    environment: {{GREETING: "he$$llo", SMTP_PASSWORD: hunter2{more_env}}}
    volumes: ["./data:/data"]
    {net}
    depends_on: {{db: {{condition: service_healthy}}}}
  db:
    image: postgres:17-alpine
    environment: {{POSTGRES_PASSWORD: x}}
    {dbnet}
    volumes: ["pg:/var/lib/postgresql/data"]
    healthcheck: {{test: ["CMD", "pg_isready", "-U", "postgres"], interval: 2s, retries: 30}}
volumes: {{pg: }}
"""


def docker(*a, check=True):
    p = subprocess.run(["docker", *a], capture_output=True, text=True)
    assert not check or p.returncode == 0, p.stderr
    return p.stdout.strip()


def publish(*vs):
    for v in vs:
        docker("build", "-q", "--build-arg", f"V={v}", "-t", f"{REPO}:{v}", str(HERE))
        docker("push", "-q", f"{REPO}:{v}")


def get(port, path="/"):
    for _ in range(40):
        try:
            return urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=3).read().decode()
        except OSError:
            time.sleep(0.5)
    raise AssertionError("no answer")


@pytest.fixture(scope="module")
def registry():
    docker("rm", "-f", "e2e-registry", check=False)
    docker("run", "-d", "--name", "e2e-registry", "-p", "127.0.0.1:5055:5000", "registry:2")
    time.sleep(2)
    publish("1.0.0")
    yield
    docker("rm", "-f", "e2e-registry")


def make(sid, port, net="", dbnet="", more_env="", **conf):
    folder = ROOT / "apps" / sid
    if folder.exists():
        docker(
            "compose", "--project-directory", str(folder), "-f", str(folder / "compose.yaml"), "down", "-v", check=False
        )
        docker("run", "--rm", "-v", f"{folder.parent}:/p", "alpine:3.20", "rm", "-rf", f"/p/{sid}")
    (folder / "data").mkdir(parents=True)
    (folder / "compose.yaml").write_text(
        COMPOSE.format(
            id=sid, repo=REPO, net=net or f'ports: ["127.0.0.1:{port}:8000"]', dbnet=dbnet, more_env=more_env
        )
    )
    docker("tag", f"{REPO}:1.0.0", f"{REPO}:1")
    docker("compose", "--project-directory", str(folder), "up", "-d", "--wait", "db")
    docker("compose", "--project-directory", str(folder), "up", "-d", "--pull", "never")
    for _ in range(3):
        get(port, "/add")
    state = ROOT / f"state-{sid}"
    if state.exists():
        docker("run", "--rm", "-v", f"{ROOT}:/p", "alpine:3.20", "rm", "-rf", f"/p/{state.name}")
    e = Engine(
        Config(
            {
                "box": "test",
                "state": str(state),
                "schedule": {"time": "10:30", "wait_days": 0},
                "services": {
                    sid: {
                        "title": sid,
                        "dir": str(folder),
                        "mode": "auto",
                        "update": ["app"],
                        "with": ["db"],
                        "data": ["./data", "volume:pg"],
                        "ready_seconds": 40,
                        "stable_seconds": 3,
                        "check": {"url": f"http://127.0.0.1:{port}/", "contains": "."},
                        "counts": [
                            {
                                "in": "app",
                                "what": "the number of notes",
                                "run": [
                                    "python",
                                    "-c",
                                    "import sqlite3;print(sqlite3.connect('/data/notes.db').execute('select count(*) from notes').fetchone()[0])",
                                ],
                            }
                        ],
                        **conf,
                    }
                },
            }
        )
    )
    e.port = port
    return e


def do(e, action, **a):
    sid = next(iter(e.conf.services))
    r = api.answer(e, json.dumps({"do": action, "service": sid, **a}))
    assert r["ok"], r
    while e.store.runs("status='queued'"):
        e.tick()
    return e.store.run(r["run"])


def clean(e):
    """Nothing of any copy may stay behind."""
    assert not docker("ps", "-aq", "--filter", "label=belay.copy")
    assert not docker("ps", "-aq", "--filter", "label=belay.helper=1")
    assert not list((e.conf.state / "copies").iterdir())


def view(e):
    return api.service_view(e, next(iter(e.conf.services)))


def test_whole_life(registry):
    e = make("life", 18101)
    e.check()
    assert view(e)["version"] == "1.0.0" and view(e)["status"] == "new"
    r = do(e, "adopt")
    assert r["status"] == "ok", r["log"]
    assert "drill passed" in r["log"] and "hunter2" not in r["log"]
    assert get(18101).startswith("1.0.0 3 he$llo")
    text = (
        e.conf.services["life"]["dir"] and pathlib.Path(e.conf.services["life"]["dir"], "docker-compose.override.yml")
    ).read_text()
    assert f"{REPO}:1.0.0@sha256:" in text
    clean(e)

    # a version that loses data without a word is caught on the copy; the real service is never stopped
    publish("1.1.0")
    started = docker("inspect", "-f", "{{.State.StartedAt}}", "e2e-life")
    e.check()
    assert view(e)["next"]["version"] == "1.1.0"
    r = do(e, "update", version="1.1.0")
    assert r["status"] == "failed" and "fell from 3 to 0" in r["error"] and "copy" in r["error"], r["log"]
    assert docker("inspect", "-f", "{{.State.StartedAt}}", "e2e-life") == started and get(18101).startswith("1.0.0 3")
    assert view(e)["status"] == "held"
    clean(e)

    # a good version ends the hold, goes in, and can be taken back with its data
    publish("1.3.0")
    e.check()
    assert view(e)["status"] == "planned" and view(e)["next"]["version"] == "1.3.0"
    r = do(e, "update", version="1.3.0")
    assert r["status"] == "ok", r["log"]
    assert get(18101).startswith("1.3.0 3") and view(e)["status"] == "current"
    get(18101, "/add")
    assert get(18101).startswith("1.3.0 4")
    r = do(e, "rollback", run=r["id"])
    assert r["status"] == "ok", r["log"]
    assert get(18101).startswith("1.0.0 3") and view(e)["next"] is None and "1.3.0" in view(e)["skipped"]
    clean(e)

    # a page that is out of date cannot start anything
    assert not api.answer(e, json.dumps({"do": "update", "service": "life", "version": "1.3.0"}))["ok"]


def test_failure_on_the_real_one(registry, monkeypatch):
    """The copy passes, the real one fails: version, settings and every byte of data come back."""
    publish("1.2.0")
    e = make("real", 18102, only=r"^1\.(0|2)")
    e.check()
    assert do(e, "adopt")["status"] == "ok"
    monkeypatch.setattr(e, "on_copy", lambda *a: None)
    r = do(e, "update", version="1.2.0")
    assert r["status"] == "failed" and "cannot open the new index" in r["error"], r["log"]
    assert "compared with the backup: 2" in r["log"]
    assert get(18102).startswith("1.0.0 3") and view(e)["status"] == "held"


def test_major_with_a_migration_step(registry, monkeypatch):
    """The reader's answer renames a variable; the value moves along. A step outside the list stops everything."""
    publish("2.0.0")
    e = make("major", 18103, only=r"^(1\.0|2)")
    e.check()
    assert do(e, "adopt")["status"] == "ok"
    e.agent.on = True
    step = {"do": "rename_env", "service": "app", "name": "GREETING", "to": "WELCOME", "why": "renamed in 2.0"}
    monkeypatch.setattr(
        e.agent, "ask", lambda *a: {"decision": "go", "summary": "Renamed.", "changes": [], "steps": [step]}
    )
    assert view(e)["next"]["major"]
    r = do(e, "update", version="2.0.0")
    assert r["status"] == "ok", r["log"]
    assert get(18103) == "2.0.0 3 he$llo"


def test_power_cut(registry, monkeypatch):
    """The engine dies in the middle of a live update; the next start puts the old version back."""
    publish("1.3.0")
    e = make("cut", 18104, only=r"^1\.(0|3)")
    e.check()
    assert do(e, "adopt")["status"] == "ok"

    class Cut(BaseException):
        pass

    def cut(*a, **k):
        raise Cut

    e.on_copy = lambda *a: None
    with monkeypatch.context() as m, pytest.raises(Cut):
        m.setattr(stack.Live, "up", cut)
        do(e, "update", version="1.3.0")
    e2 = Engine(e.conf)
    e2.recover()
    r = e2.store.runs("kind='update'")[0]
    assert r["status"] == "failed" and "back and healthy" in r["error"], r["log"]
    assert get(18104).startswith("1.0.0 3")
    e2.recover()  # nothing more to do
    assert len(e2.store.runs()) == 2

    # the power goes while the copy is made: the live containers are frozen, and nothing else is wrong
    docker("pause", "e2e-cut")
    e2.store.change_run(e2.store.add_run("cut", "drill", "you"), status="running", stage="copy")
    e2.recover()
    assert docker("inspect", "-f", "{{.State.Status}}", "e2e-cut") == "running"

    # the power goes right after the new version was found healthy: what was written since is kept
    e2.on_copy = lambda *a: None
    r = do(e2, "update", version="1.3.0")
    assert r["status"] == "ok", r["log"]
    get(18104, "/add")
    e2.store.change_run(r["id"], status="running", stage="check")
    e2.store.set_service("cut", version="1.0.0")
    e2.recover()
    assert e2.store.run(r["id"])["status"] == "ok" and view(e2)["version"] == "1.3.0"
    assert get(18104).startswith("1.3.0 4")


def test_host_network(registry):
    """A service on the host's network is tried in a private network with the same addresses, next to the real one on the same port."""
    e = make("host", 18105, net="network_mode: host", more_env=", PORT: 18105, BIND: 127.0.0.1")
    folder = pathlib.Path(e.conf.services["host"]["dir"])
    text = (folder / "compose.yaml").read_text().replace("    depends_on: {db: {condition: service_healthy}}\n", "")
    (folder / "compose.yaml").write_text(text)
    e.conf.services["host"].update({"with": [], "data": ["./data"], "only": r"^1\.(0|3)"})
    docker("compose", "--project-directory", str(folder), "up", "-d", "--pull", "never", "app")
    publish("1.3.0")
    e.check()
    assert do(e, "adopt")["status"] == "ok", e.store.runs()[0]["log"]
    r = do(e, "update", version="1.3.0")
    assert r["status"] == "ok", r["log"]
    assert get(18105).startswith("1.3.0 3")
    clean(e)


def test_refuses_undeclared_data(registry):
    e = make("lost", 18106, data=["./data"])
    e.check()
    assert "does not list" in view(e)["error"] or "do not list" in view(e)["error"] or "belay.yml" in view(e)["error"]
    with pytest.raises((Fail, AssertionError)):
        r = do(e, "adopt")
        assert r["status"] == "ok"


def test_refuses_what_it_cannot_keep_safe(registry):
    e = make("safe", 18107)
    folder = pathlib.Path(e.conf.services["safe"]["dir"])

    def refused(because):
        e.check()
        assert because in (view(e)["error"] or ""), view(e)["error"]

    e.check()
    assert not view(e)["error"]
    for name in ("compose.override.yaml", "docker-compose.override.yaml"):
        (folder / name).write_text("services: {app: {environment: {A: b}}}\n")
        refused("would clash")
        (folder / name).unlink()
    (folder / ".env").write_text("COMPOSE_FILE=other.yml\n")
    refused("COMPOSE_FILE")
    (folder / ".env").unlink()

    # another container on this server writes to the same folder
    docker("run", "-d", "--name", "e2e-foreign", "-v", f"{folder}/data:/x", "alpine:3.20", "sleep", "600")
    refused("e2e-foreign can write to the same data")
    docker("rm", "-f", "e2e-foreign")

    # the image declares a volume that the compose file does not mention
    text = (folder / "compose.yaml").read_text().replace('    volumes: ["pg:/var/lib/postgresql/data"]\n', "")
    (folder / "compose.yaml").write_text(text)
    e.conf.services["safe"]["data"] = ["./data"]
    docker("compose", "--project-directory", str(folder), "up", "-d", "--wait", "db")
    refused("a volume of the image (at /var/lib/postgresql/data in db)")
    e.check()


def teardown_module():
    for f in (ROOT / "apps").glob("*"):
        docker("compose", "--project-directory", str(f), "down", "-v", "--timeout", "2", check=False)
    docker("run", "--rm", "-v", f"{ROOT}:/p", "alpine:3.20", "sh", "-c", "rm -rf /p/*", check=False)
    shutil.rmtree(ROOT, ignore_errors=True)
