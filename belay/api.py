"""The narrow door between the web page and the engine: one JSON line in, one JSON line out, over a Unix socket.

Only the actions below exist. They name services and versions that the engine offered; nothing from outside ever
becomes part of a command, a path or a file."""

import json
import os
import pathlib
import socket
import socketserver

from . import __version__, sources, versions
from .engine import step_words
from .util import Fail, iso, now, words_of


def service_view(e, sid):
    """What the page may know about a service. No paths of secrets, no settings, no logs of the service."""
    c, s = e.conf.services[sid], e.store.service(sid)
    p = e.plan(sid, s)
    busy = e.store.runs("service=? and status in ('queued','running')", (sid,), 1)
    last = e.store.runs("service=? and status not in ('queued','running') and kind<>'review'", (sid,), 1)
    halted = e.store.get("halted")
    out = {
        "id": sid,
        "title": c["title"],
        "about": c.get("about"),
        "group": c.get("group"),
        "link": c.get("link"),
        "mode": c["mode"],
        "why": c.get("why"),
        "version": s.get("version"),
        "since": s.get("since"),
        "checked": s.get("checked"),
        "error": s.get("error"),
        "paused": bool(s.get("paused")),
        "adopted": s.get("adopted"),
        "drill": (s.get("drill") or {}).get("at"),
        "held": s.get("held"),
        "skipped": s.get("skipped") or {},
        "busy": {"id": busy[0]["id"], "kind": busy[0]["kind"], "status": busy[0]["status"], "stage": busy[0]["stage"]}
        if busy
        else None,
        "last": brief(last[0]) if last else None,
        "next": None,
    }
    if p:
        out["next"] = {
            "version": p["version"],
            "number": p["pick"]["version"],
            "rebuild": p["rebuild"],
            "major": p["major"],
            "published": p["pick"]["published"],
            "url": p["pick"]["url"],
            "ready": iso(p["ready"]),
            "slot": iso(p["slot"]),
            "blocked": p["blocked"],
            "then": p["then"],
            "newest": e.name(p["newest"]),
            "review": p["review"],
        }
    out["status"] = status(out, halted and halted["service"] == sid)
    can = []
    if c["mode"] != "watch" and not busy and not halted:
        if not s.get("adopted"):
            can.append("adopt")
        else:
            can += (["update", "skip"] if p else []) + ["resume" if s.get("paused") else "pause"]
            if e.way_back(sid):
                can.append("rollback")
        if s.get("skipped"):
            can.append("unskip")
    out["can"] = can
    return out


def status(v, halted):
    if halted:
        return "halted"
    if v["busy"] and v["busy"]["status"] == "running" and v["busy"]["kind"] != "review":
        return "running"
    if v["error"] and not v["version"]:
        return "unknown"
    if v["mode"] != "watch" and not v["adopted"]:
        return "new"
    if not v["next"]:
        return "current"
    if v["mode"] == "watch":
        return "newer"
    b = v["next"]["blocked"]
    return {"held": "held", "review": "waits", "asks": "waits", "manual": "waits", "paused": "paused"}.get(b, "planned")


def brief(r):
    return {
        k: r[k]
        for k in (
            "id",
            "service",
            "kind",
            "version_from",
            "version_to",
            "status",
            "asked_by",
            "started",
            "finished",
            "error",
        )
    }


def overview(e, a):
    run = e.store.runs("status='running'", limit=1)
    return {
        "box": e.conf.box,
        "belay": __version__,
        "now": iso(now()),
        "checked": e.store.get("checked"),
        "checking": bool(e.store.get("checking") or e.store.get("check_now")),
        "paused": bool(e.store.get("paused")),
        "halted": halted_view(e),
        "quiet": e.is_quiet(),
        "time": f"{e.conf.time:%H:%M}",
        "quiet_hours": [f"{x:%H:%M} to {y:%H:%M}" for x, y in e.conf.quiet],
        "reader": e.agent.on,
        "running": run_view(e, run[0], False) if run else None,
        "queue": [brief(r) for r in e.store.runs("status='queued'", newest=False)],
        "services": [service_view(e, s) for s in e.conf.services],
        "history": [brief(r) for r in e.store.runs("status not in ('queued','running') and kind<>'review'", limit=40)],
    }


def halted_view(e):
    h = e.store.get("halted")
    return h and {**h, "title": e.conf.services.get(h["service"], {}).get("title", h["service"])}


def run_view(e, r, log=True):
    x = r["extra"] or {}
    return {
        **brief(r),
        "stages": r["stages"],
        "title": e.conf.services.get(r["service"], {}).get("title", r["service"]),
        "review": x.get("review"),
        "changes": [step_words(s) for s in x.get("steps") or []],
        "log": r["log"] if log else r["log"][-1500:],
    }


def detail(e, a):
    sid = need_service(e, a)
    c, s, p, back = e.conf.services[sid], e.store.service(sid), e.plan(sid), e.way_back(sid)
    notes = (
        [
            {
                "version": v["version"],
                "published": v["published"],
                "url": v["url"],
                "notes": v["notes"],
                "breaking": sources.breaking_parts(v["notes"] or ""),
                "major": versions.line(v["version"], c.get("major")) != versions.line(s["version"], c.get("major")),
            }
            for v in reversed(p["between"])
        ]
        if p
        else []
    )
    folder = e.conf.backups / sid
    backups = sorted(d.name for d in folder.iterdir() if (d / "backup.json").is_file()) if folder.is_dir() else []
    return {
        **service_view(e, sid),
        "notes": notes,
        "back": back and {k: back[k] for k in ("run", "version", "from", "at", "data")},
        "safety": {
            "data": [str(d) for d in c.get("data") or []],
            "check": c["check"].get("url") or c["check"].get("log_fail"),
            "counts": [x.get("what") or "a count in " + x["in"] for x in c["counts"]],
            "with": c["with"],
            "update": c.get("update") or [],
            "wait_days": c.get("wait_days", e.conf.wait_days),
            "backups": len(backups),
            "keep": c.get("keep", 3),
        },
        "steps": [step_words(x) for x in ((p or {}).get("review") or {}).get("steps") or []],
        "history": [
            brief(r)
            for r in e.store.runs("service=? and kind<>'review' and status not in ('queued','running')", (sid,), 15)
        ],
    }


def run(e, a):
    r = e.store.run(int(a["run"]))
    if not r:
        raise Fail("no such run")
    return run_view(e, r)


def need_service(e, a, managed=False):
    sid = a.get("service")
    if sid not in e.conf.services or managed and e.conf.services[sid]["mode"] == "watch":
        raise Fail("no such service")
    return sid


def offered(e, a):
    """The version must be the one the engine offers right now; otherwise the page is out of date."""
    sid = need_service(e, a, True)
    p = e.plan(sid)
    if not p or a.get("version") not in (p["version"], e.name(p["newest"])):
        raise Fail("this version is no longer on offer; look again")
    if a["version"] != p["version"]:
        p = {**p, "pick": p["newest"], "version": a["version"]}
    return sid, p


def may_start(e):
    if e.store.get("halted"):
        raise Fail("all updates are stopped until the failed one is looked at")
    if e.is_quiet():
        raise Fail("nothing starts during the quiet hours, because of the backups")


def update(e, a):
    may_start(e)
    sid, p = offered(e, a)
    if not e.store.service(sid).get("adopted"):
        raise Fail("it has not passed its fire drill yet")
    return {"run": e.queue(sid, "update", "you", p)}


def adopt(e, a):
    may_start(e)
    sid = need_service(e, a, True)
    if e.store.service(sid).get("adopted"):
        raise Fail("Belay already looks after it")
    return {"run": e.queue(sid, "adopt", "you")}


def drill(e, a):
    may_start(e)
    return {"run": e.queue(need_service(e, a, True), "drill", "you")}


def rollback(e, a):
    may_start(e)
    sid = need_service(e, a, True)
    back = e.way_back(sid)
    if not back or back["run"] != a.get("run"):
        raise Fail("that backup is no longer the last one; look again")
    return {"run": e.queue(sid, "rollback", "you")}


def skip(e, a):
    sid, p = offered(e, a)
    e.store.skip(sid, a["version"], "you skipped it")
    return {}


def unskip(e, a):
    e.store.set_service(need_service(e, a, True), skipped=None)
    return {}


def pause(e, a):
    e.store.set_service(need_service(e, a, True), paused=True)
    return {}


def resume(e, a):
    e.store.set_service(need_service(e, a, True), paused=None)
    return {}


def pause_all(e, a):
    e.store.put("paused", True)
    return {}


def resume_all(e, a):
    e.store.put("paused", None)
    return {}


def check(e, a):
    e.store.put("check_now", True)
    e.wake.set()
    return {}


def works_again(e, a):
    """The owner repaired a service whose way back had failed. Believed only when the check agrees."""
    h = e.store.get("halted")
    if not h:
        return {}
    from .stack import Live

    Live(e.docker, h["service"], e.conf.services[h["service"]]).healthy(None, 20, 3, e.say)
    e.store.put("halted", None)
    e.store.put("check_now", True)
    e.wake.set()
    return {}


ACTIONS = {
    f.__name__: f
    for f in (
        overview,
        detail,
        run,
        update,
        adopt,
        drill,
        rollback,
        skip,
        unskip,
        pause,
        resume,
        pause_all,
        resume_all,
        check,
        works_again,
    )
}


def answer(engine, text):
    try:
        a = json.loads(text)
        f = ACTIONS.get(a.pop("do", None)) if isinstance(a, dict) else None
        if not f or not all(isinstance(v, (str, int)) and len(str(v)) < 100 for v in a.values()):
            raise Fail("unknown action")
        return {"ok": True, **f(engine, a)}
    except Fail as e:
        return {"ok": False, "error": words_of(e)}
    except Exception as e:
        print(f"api: {type(e).__name__}: {words_of(e)}", flush=True)
        return {"ok": False, "error": "the engine could not do that; its log says why"}


def serve(engine, path):
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)

    class Handler(socketserver.StreamRequestHandler):
        timeout = 60

        def handle(self):
            text = self.rfile.readline(10000)
            if text:
                self.wfile.write(json.dumps(answer(engine, text)).encode() + b"\n")

    class Server(socketserver.ThreadingUnixStreamServer):
        daemon_threads = True

    server = Server(str(path), Handler)
    if os.environ.get("BELAY_SOCKET_GID"):  # the web page may run as another user
        os.chown(path, -1, int(os.environ["BELAY_SOCKET_GID"]))
    os.chmod(path, 0o660)
    return server


def call(path, do, timeout=60, **a):
    """Used by the web page and the command line."""
    with socket.socket(socket.AF_UNIX) as s:
        s.settimeout(timeout)
        s.connect(str(path))
        s.sendall(json.dumps({"do": do, **a}).encode() + b"\n")
        with s.makefile("rb") as f:
            line = f.readline()
    if not line:  # the engine stopped halfway, usually for a restart
        raise ConnectionResetError("the engine closed the line")
    return json.loads(line)
