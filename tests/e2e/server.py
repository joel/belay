"""A tiny notes app that misbehaves in chosen versions, to test Belay with."""

import http.server
import os
import sqlite3
import sys

V = os.environ["APP_VERSION"]
db = sqlite3.connect("/data/notes.db", check_same_thread=False)
db.execute("create table if not exists notes (text)")
if V == "1.1.0":  # loses data without a word
    db.execute("delete from notes")
if V == "1.2.0":  # breaks the file, then dies
    db.execute("drop table notes")
    db.commit()
    sys.exit("fatal: cannot open the new index")
if V.startswith("1.3"):
    db.execute("create table if not exists tags (name)")
if V.startswith("2") and "WELCOME" not in os.environ:
    sys.exit("fatal: GREETING was renamed to WELCOME")
db.commit()


class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        n = db.execute("select count(*) from notes").fetchone()[0]
        if self.path == "/add":
            db.execute("insert into notes values ('x')")
            db.commit()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{V} {n} {os.environ.get('WELCOME') or os.environ.get('GREETING')}".encode())


http.server.ThreadingHTTPServer(
    (os.environ.get("BIND", "0.0.0.0"), int(os.environ.get("PORT", 8000))), H
).serve_forever()
