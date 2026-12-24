"""Reads and checks belay.yml. Every mistake is reported at once, in words."""

import datetime as dt
import os
import pathlib
import re

import yaml

from . import versions
from .util import Fail

TOP = {
    "box",
    "state",
    "backups",
    "socket",
    "schedule",
    "services",
    "notify",
    "agent",
    "helper_image",
    "github_token_file",
}
SERVICE = {
    "title",
    "about",
    "group",
    "link",
    "dir",
    "file",
    "mode",
    "update",
    "with",
    "image",
    "tag",
    "only",
    "major",
    "github",
    "npm",
    "channel",
    "current",
    "data",
    "ignore",
    "check",
    "counts",
    "commands",
    "wait_days",
    "ready_seconds",
    "stable_seconds",
    "keep",
    "majors",
    "why",
}
AGENT = {"enabled", "command", "model", "max_usd", "timeout", "env_file"}
NOTIFY = {"telegram", "ntfy", "webhook"}
CHECK = {"url", "host", "status", "contains", "log_fail"}
MODES = ("auto", "manual", "watch")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def clock(text):
    # YAML 1.1 reads an unquoted 10:30 as 630
    if isinstance(text, int):
        text = f"{text // 60:02}:{text % 60:02}"
    return dt.time.fromisoformat(text)


class Config:
    def __init__(self, raw, where="belay.yml"):
        bad = []
        if not isinstance(raw, dict):
            raise Fail(f"{where} is empty")
        for k in raw.keys() - TOP:
            bad.append(f"unknown setting '{k}'")
        self.box = str(raw.get("box", "this server"))
        self.state = pathlib.Path(raw.get("state", "/var/lib/belay"))
        self.backups = pathlib.Path(raw.get("backups", self.state / "backups"))
        self.socket = pathlib.Path(raw.get("socket", self.state / "run" / "engine.sock"))
        self.helper = raw.get("helper_image", "curlimages/curl:8.16.0")
        self.notify = raw.get("notify") or {}
        self.agent = raw.get("agent") or {}
        self.github_token_file = raw.get("github_token_file")
        for name, given, known in (("agent", self.agent, AGENT), ("notify", self.notify, NOTIFY)):
            bad += [f"unknown setting '{name}.{k}'" for k in given.keys() - known]
        for p in (self.state, self.backups, self.socket):
            if not p.is_absolute():
                bad.append(f"{p} must be an absolute path")
        s = raw.get("schedule") or {}
        try:
            self.time = clock(s.get("time", "10:30"))
            self.days = [DAYS.index(d[:3].lower()) for d in s.get("days", DAYS)]
            self.quiet = [tuple(clock(x) for x in q.split("-")) for q in s.get("quiet", [])]
            self.wait_days = float(s.get("wait_days", 3))
            self.check_hours = float(s.get("check_hours", 6))
        except (ValueError, TypeError, AttributeError) as e:
            bad.append(f"schedule: {e}")
        self.services = {}
        for sid, c in (raw.get("services") or {}).items():
            c = dict(c or {})
            bad += [f"{sid}: {x}" for x in self.check(str(sid), c)]
            self.services[str(sid)] = c
        bad += self.clashes()
        if bad:
            raise Fail(f"{where} has {len(bad)} problem(s):\n- " + "\n- ".join(bad))

    def clashes(self):
        """Services in one compose folder share the file that holds the pins."""
        owner, file = {}, {}
        for sid, c in self.services.items():
            if c["mode"] == "watch" or not c.get("dir"):
                continue
            if file.setdefault(c["dir"], c.get("file")) != c.get("file"):
                yield f"{sid}: two services in {c['dir']} name different compose files"
            for s in c.get("update") or []:
                if owner.setdefault((c["dir"], s), sid) != sid:
                    yield f"{sid}: {owner[c['dir'], s]} already updates '{s}'"

    def check(self, sid, c):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,40}", sid):
            yield "the name may hold small letters, digits and dashes only"
        for k in c.keys() - SERVICE:
            yield f"unknown setting '{k}'"
        c.setdefault("title", sid)
        c.setdefault("mode", "manual")
        c.setdefault("tag", "{v}")
        c.setdefault("with", [])
        c.setdefault("check", {})
        c.setdefault("counts", [])
        c.setdefault("commands", {})
        c.setdefault("ignore", [])
        if c["mode"] not in MODES:
            yield f"mode must be one of {', '.join(MODES)}"
        if c.get("majors", "auto") not in ("auto", "ask"):
            yield "majors must be auto or ask"
        try:
            versions.tag_regex(c["tag"])
            re.compile(c.get("only") or "")
            re.compile(c["check"].get("log_fail") or "")
        except (ValueError, re.error) as e:
            yield str(e)
        for k in c["check"].keys() - CHECK:
            yield f"unknown setting 'check.{k}'"
        if c["mode"] == "watch":
            if not c.get("current"):
                yield "a watched service needs 'current' (container, url or command)"
            if not (c.get("image") or c.get("github") or c.get("npm")):
                yield "a watched service needs image, github or npm to know the newest version"
            return
        if not c.get("dir") or not pathlib.Path(str(c["dir"])).is_absolute():
            yield "'dir' must be the absolute path of the compose folder"
        else:
            c["dir"] = os.path.realpath(c["dir"])
        if not c.get("update"):
            yield "'update' must list the compose services that carry the version"
        if "data" not in c:
            yield "no backup, no update: list what it stores under 'data', or write 'data: none'"
        elif c["data"] == "none":
            c["data"] = []
        elif not isinstance(c["data"], list) or not c["data"]:
            yield "'data' must be a list of folders and volume:names, or the word none"
        if not c["check"].get("url") and not c["check"].get("log_fail"):
            yield "'check' needs a url (or log_fail): running is not the same as working"


def load(path):
    try:
        return Config(yaml.safe_load(pathlib.Path(path).read_text()), str(path))
    except OSError as e:
        raise Fail(f"cannot read {path}: {e.strerror}") from None
    except yaml.YAMLError as e:
        raise Fail(f"{path} is not valid YAML: {e}") from None
