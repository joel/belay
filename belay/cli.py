"""belay: engine, web page and commands.

belay engine                 run the engine (needs Docker)
belay web                    run the web page (needs only the engine's socket)
belay demo                   the web page with invented services, to look around

belay status                 every service in one line
belay check                  look for new versions now
belay drill SERVICE          fire drill on a copy; the real service only freezes for a moment
belay adopt SERVICE          fire drill, then let Belay look after it
belay update SERVICE         install the version on offer now
belay rollback SERVICE       back to before the last update, data included
belay config                 check belay.yml and what it says about each compose file
belay setup-code             the code for the first visit of the web page
"""

import argparse
import os
import signal
import sys
import threading
import time

from . import __version__, api, config
from .util import Fail

CONFIG = os.environ.get("BELAY_CONFIG", "/etc/belay/belay.yml")


def engine():
    from .engine import Engine

    e = Engine(config.load(CONFIG))
    server = api.serve(e, e.conf.socket)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def stop(*_):
        e.say("stopping after the current step")
        e.stopping = True
        e.wake.set()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    e.loop()


def follow(sock, rid):
    """Prints the log of a run until it ends. Returns the exit code."""
    seen = 0
    while True:
        r = api.call(sock, "run", run=rid)
        if not r["ok"]:
            raise Fail(r["error"])
        print(r["log"][seen:], end="", flush=True)
        seen = len(r["log"])
        if r["status"] not in ("queued", "running"):
            return 0 if r["status"] == "ok" else 1
        time.sleep(1)


def ask(sock, do, **a):
    r = api.call(sock, do, **a)
    if not r["ok"]:
        raise Fail(r["error"])
    return r


def main():
    ap = argparse.ArgumentParser(
        prog="belay", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "command",
        choices=[
            "engine",
            "web",
            "demo",
            "status",
            "check",
            "drill",
            "adopt",
            "update",
            "rollback",
            "config",
            "setup-code",
        ],
    )
    ap.add_argument("service", nargs="?")
    ap.add_argument("--yes", action="store_true", help="do not ask before a rollback")
    ap.add_argument("--version", action="version", version=__version__)
    a = ap.parse_args()
    try:
        sys.exit(run(a) or 0)
    except Fail as e:
        print(e, file=sys.stderr)
        sys.exit(1)
    except (FileNotFoundError, ConnectionRefusedError):
        print("the engine is not running", file=sys.stderr)
        sys.exit(1)


def run(a):
    if a.command == "engine":
        return engine()
    if a.command in ("web", "demo", "setup-code"):
        from .web import app

        return {"web": app.serve, "demo": app.demo, "setup-code": app.print_code}[a.command]()
    conf = config.load(CONFIG)
    if a.command == "config":
        from .stack import Docker, Live

        bad = 0
        for sid, c in conf.services.items():
            try:
                if c["mode"] != "watch":
                    Live(Docker(conf.helper), sid, c)
                print(f"ok      {sid}")
            except Fail as e:
                bad = 1
                print(f"refused {sid}: {e}")
        return bad
    sock = conf.socket
    if a.command == "status":
        for s in ask(sock, "overview")["services"]:
            n = s["next"]
            print(
                f"{s['id']:18} {s['version'] or '?':12} {s['status']:9}"
                + (f" {n['version']} {n['slot'] or ''}" if n else "")
                + (f" {s['error']}" if s["error"] else "")
            )
        return 0
    if a.command == "check":
        ask(sock, "check")
        return 0
    if not a.service:
        raise Fail(f"which service? belay {a.command} SERVICE")
    if a.command == "update":
        n = ask(sock, "detail", service=a.service)["next"]
        if not n:
            raise Fail("it is up to date")
        return follow(sock, ask(sock, "update", service=a.service, version=n["version"])["run"])
    if a.command == "rollback":
        back = ask(sock, "detail", service=a.service)["back"]
        if not back:
            raise Fail("there is no backup to go back to")
        if (
            back["data"]
            and not a.yes
            and input(f"Everything written since {back['at']} is lost. Type the service name to go on: ") != a.service
        ):
            raise Fail("nothing was changed")
        return follow(sock, ask(sock, "rollback", service=a.service, run=back["run"])["run"])
    return follow(sock, ask(sock, a.command, service=a.service)["run"])


if __name__ == "__main__":
    main()
