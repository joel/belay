"""Belay's memory: one SQLite file. Every call opens its own connection, so threads do not share any."""

import contextlib
import json
import pathlib
import sqlite3
import threading

from .util import iso, now

SCHEMA = """
create table if not exists kv (key text primary key, value text not null);
create table if not exists versions (service text, version text, digest text, tag text, published text, seen text, url text,
  notes text, primary key (service, version, digest));
create table if not exists runs (id integer primary key autoincrement, service text not null, kind text not null, version_from text,
  version_to text, target text, status text not null, asked_by text, created text, started text, finished text, stage text,
  stages text not null default '[]', log text not null default '', error text, backup text, extra text not null default '{}');
create index if not exists runs_service on runs (service, id);
"""


class Store:
    def __init__(self, path):
        self.path = pathlib.Path(path)
        self.lock = threading.RLock()  # for read-then-write; the page and the engine's loop use the same Store
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.db() as db:
            db.executescript("pragma journal_mode=wal;" + SCHEMA)
        self.path.chmod(0o600)

    @contextlib.contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def get(self, key, default=None):
        with self.db() as db:
            row = db.execute("select value from kv where key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        with self.db() as db:
            if value is None:
                db.execute("delete from kv where key=?", (key,))
            else:
                db.execute(
                    "insert into kv values (?,?) on conflict(key) do update set value=excluded.value",
                    (key, json.dumps(value)),
                )

    def service(self, sid):
        return self.get(f"service:{sid}", {})

    def set_service(self, sid, **changes):
        with self.lock:
            s = self.service(sid)
            s.update(changes)
            self.put(f"service:{sid}", {k: v for k, v in s.items() if v is not None})

    def skip(self, sid, version, why):
        with self.lock:
            self.set_service(sid, skipped={**(self.service(sid).get("skipped") or {}), version: why})

    # --- versions
    def know(self, sid, version, digest, tag, published, url, notes):
        """Returns True the first time this version is seen."""
        with self.db() as db:
            new = (
                db.execute(
                    "insert or ignore into versions values (?,?,?,?,?,?,?,?)",
                    (sid, version, digest or "", tag, published, iso(now()), url, notes),
                ).rowcount
                == 1
            )
            if not new:
                db.execute(
                    "update versions set url=coalesce(?,url), notes=coalesce(nullif(?,''),notes) where service=? and version=? and digest=?",
                    (url, notes, sid, version, digest or ""),
                )
        return new

    def versions(self, sid):
        with self.db() as db:
            return [dict(r) for r in db.execute("select * from versions where service=? order by seen", (sid,))]

    def forget_versions(self, sid, keep):
        with self.db() as db:
            for r in db.execute("select version, digest from versions where service=?", (sid,)).fetchall():
                if (r["version"], r["digest"]) not in keep:
                    db.execute(
                        "delete from versions where service=? and version=? and digest=?",
                        (sid, r["version"], r["digest"]),
                    )

    # --- runs
    def add_run(self, service, kind, asked_by, version_from=None, version_to=None, target=None):
        with self.db() as db:
            return db.execute(
                "insert into runs (service, kind, asked_by, version_from, version_to, target, status, created) values (?,?,?,?,?,?,'queued',?)",
                (service, kind, asked_by, version_from, version_to, json.dumps(target) if target else None, iso(now())),
            ).lastrowid

    def drop_run(self, rid):
        with self.db() as db:
            db.execute("delete from runs where id=? and status='queued'", (rid,))

    def change_run(self, rid, **c):
        c = {k: json.dumps(v) if k in ("stages", "extra", "target") else v for k, v in c.items()}
        with self.db() as db:
            db.execute(f"update runs set {', '.join(k + '=?' for k in c)} where id=?", (*c.values(), rid))

    def add_log(self, rid, line):
        with self.db() as db:
            db.execute("update runs set log = log || ? where id=?", (line + "\n", rid))

    def run(self, rid):
        with self.db() as db:
            return self.row(db.execute("select * from runs where id=?", (rid,)).fetchone())

    def runs(self, where="1=1", args=(), limit=50, newest=True):
        with self.db() as db:
            return [
                self.row(r)
                for r in db.execute(
                    f"select * from runs where {where} order by id {'desc' if newest else 'asc'} limit ?",
                    (*args, limit),
                )
            ]

    @staticmethod
    def row(r):
        if r is None:
            return None
        d = dict(r)
        for k in ("stages", "extra", "target"):
            d[k] = json.loads(d[k]) if d[k] else None
        return d
