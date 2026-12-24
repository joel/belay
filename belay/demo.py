"""Invented services on an invented server: to look around, and for the pictures in the README. Nothing here is real."""

import datetime as dt
import time

from .util import iso, now

T0 = time.time()


def ago(**k):
    return iso(now() - dt.timedelta(**k))


def slot(days):
    d = now().date() + dt.timedelta(days=days)
    return iso(dt.datetime.combine(d, dt.time(10, 30)).astimezone())


NOTES = """## Highlights

- Lists load faster when they hold more than a few hundred items
- Reminders can repeat on weekdays only
- New translations, thanks to 14 contributors

## Fixes

- The calendar feed no longer skips all-day entries (#1204)
- Uploads with a very long name are kept
"""
MAJOR = """## Breaking changes

- **SMTP_HOST is now MAIL_HOST.** The old name is no longer read.
- The search index is built again at the first start. This takes a few minutes for large archives.

## New

- Documents can be shared with a link that expires
- A calmer reading view
"""


def service(sid, title, about, version, status="current", group=None, mode="auto", nxt=None, can=("pause",), **more):
    return {
        "id": sid,
        "title": title,
        "about": about,
        "group": group,
        "link": "https://example.com" if mode != "watch" else None,
        "mode": mode,
        "why": None,
        "version": version,
        "since": ago(days=len(title) * 2),
        "checked": ago(minutes=12),
        "error": None,
        "paused": False,
        "adopted": ago(days=60),
        "drill": ago(days=60),
        "held": None,
        "skipped": {},
        "busy": None,
        "last": None,
        "next": nxt,
        "status": status,
        "can": list(can),
        **more,
    }


def offer(version, days=None, blocked=None, major=False, then=(), review=None, published=3):
    return {
        "version": version,
        "number": version,
        "rebuild": False,
        "major": major,
        "published": ago(days=published),
        "url": "https://example.com/release",
        "ready": ago(days=0),
        "slot": slot(days) if days is not None else None,
        "blocked": blocked,
        "then": list(then),
        "newest": version,
        "review": review,
    }


REVIEW = {
    "decision": "go",
    "summary": "The mail server setting gets a new name, and Belay moves your value to it. The first start takes a few minutes because the search index is built again.",
    "changes": [
        "SMTP_HOST is now called MAIL_HOST",
        "The search index is rebuilt once",
        "Documents can be shared with a link that expires",
    ],
    "steps": [{"do": "rename_env", "service": "paperwork", "name": "SMTP_HOST", "to": "MAIL_HOST", "why": "renamed"}],
}
STAGES = [
    ("download", "Download", 4),
    ("copy", "Try it on a copy", 9),
    ("backup", "Back up", 4),
    ("update", "Update", 3),
    ("check", "Check", 8),
]


class Demo:
    def __init__(self):
        ch = ("update", "skip", "pause")
        self.started = None
        self.services = [
            service(
                "tasks",
                "Tasks",
                "To-do lists for the family",
                "2.9.1",
                "planned",
                nxt=offer("2.9.2", 1),
                can=(*ch, "rollback"),
            ),
            service(
                "paperwork",
                "Paperwork",
                "Scanned documents",
                "2.14.3",
                "planned",
                nxt=offer("3.0.1", 3, major=True, review=REVIEW),
                can=ch,
            ),
            service(
                "photos",
                "Photos",
                "Albums and phone backup",
                "1.142.0",
                "held",
                nxt=offer("1.143.0", blocked="held"),
                can=ch,
                held={
                    "version": "1.143.0",
                    "at": ago(days=1),
                    "why": "It failed on the copy, the real one was not touched: the number of photos fell from 48,212 to 0: data is missing",
                },
            ),
            service("recipes", "Recipes", "The cookbook", "1.35.4"),
            service("reader", "Reader", "News feeds", "2.2.12"),
            service("passwords", "Passwords", "The family vault", "1.34.1"),
            service("films", "Films", "The living room", "10.11.2", can=("pause", "rollback")),
            service("door", "Front door proxy", "Every web address", "3.8.3", group="Network"),
            service("names", "Name server", "Ad filter", "0.107.69", group="Network"),
            service(
                "home",
                "Home Assistant",
                "Lights and heating",
                "2026.11.3",
                "newer",
                mode="watch",
                nxt=offer("2026.12.1", blocked="watch"),
                can=(),
                why="You update it by hand",
            ),
            service("camera", "Cameras", "Front and garden", "0.18.4", mode="watch", can=()),
        ]
        h = lambda i, s, k, a, b, st="ok", d=1, e=None: {
            "id": i,
            "service": s,
            "kind": k,
            "version_from": a,
            "version_to": b,
            "status": st,
            "asked_by": "plan",
            "started": ago(days=d, minutes=4),
            "finished": ago(days=d),
            "error": e,
        }
        self.history = [
            h(
                41,
                "photos",
                "update",
                "1.142.0",
                "1.143.0",
                "failed",
                1,
                "it failed on the copy, the real one was not touched: the number of photos fell from 48,212 to 0: data is missing",
            ),
            h(40, "door", "update", "3.8.2", "3.8.3", d=2),
            h(39, "films", "update", "10.11.1", "10.11.2", d=4),
            h(38, "reader", "update", "2.2.11", "2.2.12", d=9),
            h(37, "names", "adopt", "0.107.69", "0.107.69", d=12),
        ]

    def get(self, sid):
        return next(s for s in self.services if s["id"] == sid)

    def progress(self):
        """A pretend update that takes half a minute."""
        if not self.started:
            return None
        sid, t0, version, old = self.started
        t, stages, log = t0, [], []
        begin = dt.datetime.fromtimestamp(t0).astimezone()
        for i, title, secs in STAGES:
            if time.time() < t:
                break
            s = {"id": i, "title": title, "start": iso(dt.datetime.fromtimestamp(t).astimezone())}
            log.append(f"{dt.datetime.fromtimestamp(t):%H:%M:%S} --- {title}")
            t += secs
            if time.time() >= t:
                s["end"] = iso(dt.datetime.fromtimestamp(t).astimezone())
            stages.append(s)
        done = time.time() >= t0 + sum(x[2] for x in STAGES)
        run = {
            "id": 42,
            "service": sid,
            "title": self.get(sid)["title"],
            "kind": "update",
            "version_from": old,
            "version_to": version,
            "status": "ok" if done else "running",
            "asked_by": "you",
            "started": iso(begin),
            "finished": iso(dt.datetime.fromtimestamp(t).astimezone()) if done else None,
            "error": None,
            "stages": stages,
            "review": None,
            "changes": [],
            "log": "\n".join(log) + "\n",
        }
        if done and self.get(sid)["version"] != version:
            self.get(sid).update(
                version=version,
                status="current",
                next=None,
                busy=None,
                can=["pause", "rollback"],
                since=iso(now()),
                held=None,
            )
            self.history.insert(
                0,
                {
                    k: run[k]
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
                },
            )
        return run

    def call(self, do, **a):
        try:
            return {"ok": True, **(getattr(self, do)(**a) or {})}
        except (StopIteration, TypeError, ValueError) as e:
            return {"ok": False, "error": str(e) or "no such service"}

    def overview(self):
        run = self.progress()
        return {
            "box": "homeserver",
            "belay": "demo",
            "now": iso(now()),
            "checked": ago(minutes=12),
            "checking": False,
            "paused": False,
            "halted": None,
            "quiet": False,
            "time": "10:30",
            "quiet_hours": [],
            "reader": True,
            "running": run if run and run["status"] == "running" else None,
            "queue": [],
            "services": self.services,
            "history": self.history,
        }

    def detail(self, service):
        s = self.get(service)
        n = s["next"]
        notes = (
            [
                {
                    "version": n["number"],
                    "published": n["published"],
                    "url": n["url"],
                    "notes": (MAJOR if n["major"] else "") + NOTES,
                    "breaking": MAJOR.split("## New")[0].strip() if n["major"] else "",
                    "major": n["major"],
                }
            ]
            if n
            else []
        )
        back = (
            {
                "run": 39,
                "version": "2.9.0" if service == "tasks" else "10.11.1",
                "from": s["version"],
                "at": ago(days=4),
                "data": True,
            }
            if "rollback" in s["can"]
            else None
        )
        return {
            **s,
            "notes": notes,
            "back": back,
            "steps": ["SMTP_HOST renamed to MAIL_HOST"] if n and n["review"] else [],
            "history": [r for r in self.history if r["service"] == service],
            "safety": {
                "data": ["./data", "volume:db"],
                "check": "http://127.0.0.1:8080/health",
                "counts": ["the number of entries"],
                "with": ["db"],
                "update": ["app"],
                "wait_days": 3,
                "backups": 3,
                "keep": 3,
            },
        }

    def run(self, run):
        r = self.progress()
        if int(run) == 42 and r:
            return r
        h = next(x for x in self.history if x["id"] == int(run))
        end = h["status"] == "ok"
        ids = [x[:2] for x in STAGES][: 5 if end else 2]
        return {
            **h,
            "title": self.get(h["service"])["title"],
            "stages": [{"id": i, "title": t, "start": h["started"], "end": h["finished"]} for i, t in ids],
            "review": None,
            "changes": [],
            "log": "10:30:00 This is the demo; a real run writes every step here.\n",
        }

    def update(self, service, version):
        s = self.get(service)
        if self.started and self.progress()["status"] == "running":
            raise ValueError("one update at a time")
        self.started = (service, time.time(), version, s["version"])
        s.update(status="running", busy={"id": 42, "kind": "update", "status": "running", "stage": "download"}, can=[])
        return {"run": 42}

    def nothing(self, **a):
        raise ValueError("this button does nothing in the demo")

    skip = unskip = pause = resume = pause_all = resume_all = rollback = adopt = drill = works_again = nothing

    def check(self):
        return {}
