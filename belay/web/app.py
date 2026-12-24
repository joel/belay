"""The web page. It has no access to Docker, to the backups or to belay.yml: it can only pass on the actions in api.py.

One account. The first visit needs a code that only somebody with access to the server can read."""

import hashlib
import json
import os
import pathlib
import secrets
import threading
import time
import urllib.parse

from flask import Flask, jsonify, make_response, redirect, render_template, request

from .. import __version__, api
from ..util import write_private

READ = {"overview", "detail", "run"}
WRITE = {
    "update",
    "adopt",
    "drill",
    "rollback",
    "skip",
    "unskip",
    "pause",
    "resume",
    "pause_all",
    "resume_all",
    "check",
    "works_again",
}
DAYS = 30


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def scramble(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**15, r=8, p=1, maxmem=2**26).hex()


class Door:
    """Password, sessions and the brake on guessing."""

    def __init__(self, folder):
        self.folder, self.lock, self.wrong = pathlib.Path(folder), threading.Lock(), {}
        self.folder.mkdir(parents=True, exist_ok=True)
        if not self.account() and not (self.folder / "setup-code").exists():
            write_private(self.folder / "setup-code", "-".join(secrets.token_hex(2) for _ in range(4)) + "\n")

    def read(self, name):
        try:
            return json.loads((self.folder / name).read_text())
        except (OSError, ValueError):
            return None

    def account(self):
        return self.read("account.json")

    def set_password(self, password):
        salt = secrets.token_hex(16)
        write_private(self.folder / "account.json", json.dumps({"salt": salt, "hash": scramble(password, salt)}))
        write_private(self.folder / "sessions.json", "{}")
        (self.folder / "setup-code").unlink(missing_ok=True)

    def code_fits(self, code):
        try:
            return secrets.compare_digest(
                code.strip().encode(), (self.folder / "setup-code").read_text().strip().encode()
            )
        except OSError:
            return False

    def password_fits(self, password):
        a = self.account()
        return bool(a) and secrets.compare_digest(scramble(password, a["salt"]), a["hash"])

    def tired(self, who):
        """Too many wrong tries: 8 from one address, or 60 from everywhere, in 15 minutes."""
        with self.lock:
            since = time.time() - 900
            self.wrong = {k: [t for t in v if t > since] for k, v in self.wrong.items()}
            self.wrong = {k: v for k, v in self.wrong.items() if v}
            return len(self.wrong.get(who, [])) >= 8 or sum(map(len, self.wrong.values())) >= 60

    def note_wrong(self, who):
        with self.lock:
            self.wrong.setdefault(who, []).append(time.time())

    def open(self):
        token = secrets.token_urlsafe(32)
        with self.lock:
            s = {k: t for k, t in (self.read("sessions.json") or {}).items() if t > time.time()}
            s[digest(token)] = time.time() + DAYS * 86400
            write_private(self.folder / "sessions.json", json.dumps(s))
        return token

    def knows(self, token):
        return bool(token) and (self.read("sessions.json") or {}).get(digest(token), 0) > time.time()

    def close(self, token):
        with self.lock:
            s = self.read("sessions.json") or {}
            s.pop(digest(token or ""), None)
            write_private(self.folder / "sessions.json", json.dumps(s))


def create(call, door, url=None, proxies=0, demo=False):
    """call(do, **args) reaches the engine. door=None only for the demo."""
    app = Flask(__name__, static_folder="static", template_folder="templates")
    app.config["MAX_CONTENT_LENGTH"] = 20_000
    secure = bool(url and url.startswith("https://"))
    cookie = "__Host-belay" if secure else "belay"

    def who():
        if proxies:
            hops = [x.strip() for x in request.headers.get("X-Forwarded-For", "").split(",") if x.strip()]
            if len(hops) >= proxies:
                return hops[-proxies]
        return request.remote_addr or "?"

    def inside():
        return demo or door.knows(request.cookies.get(cookie))

    def own_page():
        """A request that changes something must come from this very page."""
        origin = request.headers.get("Origin")
        if origin:
            return origin == url if url else urllib.parse.urlsplit(origin).netloc == request.host
        return request.headers.get("Sec-Fetch-Site") == "same-origin"

    def let_in():
        r = make_response(redirect("/"))
        r.set_cookie(
            cookie, door.open(), max_age=DAYS * 86400, httponly=True, secure=secure, samesite="Strict", path="/"
        )
        return r

    @app.after_request
    def headers(r):
        r.headers.update(
            {
                "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; "
                "manifest-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "same-origin",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
            }
        )
        r.headers["Cache-Control"] = "no-cache" if request.path.startswith("/static/") else "no-store"
        return r

    @app.get("/healthz")
    def healthz():
        return "ok"

    @app.get("/")
    def home():
        if not inside():
            return redirect("/login" if door.account() else "/setup")
        return render_template("app.html", demo=demo)

    def form(page, error=None, code=200):
        return render_template("door.html", page=page, error=error), code

    @app.route("/setup", methods=["GET", "POST"])
    def setup():
        if demo or door.account():
            return redirect("/")
        if request.method == "GET":
            return form("setup")
        if not own_page():
            return form("setup", "Open this page again and retry.", 403)
        if door.tired(who()):
            return form("setup", "Too many tries. Wait 15 minutes.", 429)
        password = request.form.get("password", "")
        if not door.code_fits(request.form.get("code", "")):
            door.note_wrong(who())
            return form("setup", "That is not the setup code. It is written on the server.", 403)
        if not 10 <= len(password) <= 200:
            return form("setup", "The password needs at least 10 characters.", 400)
        if password != request.form.get("again"):
            return form("setup", "The two passwords are not the same.", 400)
        door.set_password(password)
        return let_in()

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if demo or inside():
            return redirect("/")
        if not door.account():
            return redirect("/setup")
        if request.method == "GET":
            return form("login")
        if not own_page():
            return form("login", "Open this page again and retry.", 403)
        if door.tired(who()):
            return form("login", "Too many wrong passwords. Wait 15 minutes.", 429)
        if not door.password_fits(request.form.get("password", "")[:200]):
            door.note_wrong(who())
            return form("login", "That password is not right.", 403)
        return let_in()

    @app.post("/logout")
    def logout():
        if not demo and own_page():
            door.close(request.cookies.get(cookie))
        r = make_response(redirect("/"))
        r.delete_cookie(cookie, path="/", secure=secure, httponly=True, samesite="Strict")
        return r

    def engine(do, args):
        try:
            r = call(do, **args)
        except (OSError, ValueError):
            return jsonify(ok=False, offline=True, error="The engine does not answer."), 503
        return jsonify(r), 200 if r.get("ok") else 409

    @app.get("/api/<do>")
    def read(do):
        if not inside():
            return jsonify(ok=False, error="Sign in again."), 401
        if do not in READ:
            return jsonify(ok=False, error="No such page."), 404
        return engine(do, {k: request.args[k] for k in ("service", "run") if k in request.args})

    @app.post("/api/<do>")
    def write(do):
        if not inside():
            return jsonify(ok=False, error="Sign in again."), 401
        if do not in WRITE or not request.is_json or not own_page():
            return jsonify(ok=False, error="Not from this page."), 403
        body = request.get_json(silent=True)
        body = body if isinstance(body, dict) else {}
        return engine(do, {k: body[k] for k in ("service", "version", "run") if isinstance(body.get(k), str | int)})

    @app.get("/favicon.ico")
    def icon():
        return redirect("/static/icon.svg")

    return app


def folder():
    return os.environ.get("BELAY_WEB_DATA", "/data")


def listen(app):
    from waitress import serve as run

    host, port = os.environ.get("BELAY_HOST", "0.0.0.0"), int(os.environ.get("BELAY_PORT", "8080"))
    print(f"Belay {__version__}: http://{host}:{port}", flush=True)
    run(app, host=host, port=port, threads=8, ident=None, clear_untrusted_proxy_headers=False)


def serve():
    sock = os.environ.get("BELAY_SOCKET", "/run/belay/engine.sock")
    door = Door(folder())
    if not door.account():
        print("No password yet. The setup code: belay setup-code (in this container)", flush=True)
    listen(
        create(
            lambda do, **a: api.call(sock, do, **a),
            door,
            os.environ.get("BELAY_URL"),
            int(os.environ.get("BELAY_PROXIES", "0")),
        )
    )


def demo():
    from ..demo import Demo

    listen(create(Demo().call, None, demo=True))


def print_code():
    f = pathlib.Path(folder()) / "setup-code"
    print(
        f.read_text().strip()
        if f.exists()
        else "A password is set already. To start over, delete account.json in the web data folder and restart."
    )
