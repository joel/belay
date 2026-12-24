"""Small helpers shared by the engine. Standard library only."""

import datetime as dt
import json
import os
import pathlib
import re
import subprocess
import urllib.error
import urllib.request


class Fail(Exception):
    """Something did not work out; the text is shown to the user."""


class Refuse(Fail):
    """Belay will not touch this service the way it is configured."""


def now():
    return dt.datetime.now().astimezone()


def iso(when):
    return when.isoformat(timespec="seconds") if when else None


def when(text):
    return dt.datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone() if text else None


def sh(args, check=True, timeout=900, **kw):
    p = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout, **kw)
    if check and p.returncode:
        said = redact((p.stderr or p.stdout).strip())[-700:]
        raise Fail(f"{' '.join(map(str, args[:4]))} … exit {p.returncode}: {said}")
    return p


def fetch(url, headers=None, data=None, timeout=30, method=None):
    """Returns (parsed JSON or None, response headers)."""
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": "belay", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read()
        return (json.loads(body) if body else None), r.headers


def write_private(path, text, mode=0o600):
    """Atomic, and never readable by others, not even for a moment."""
    path = pathlib.Path(path)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(fd, "w") as f:
        f.write(text)
    os.replace(tmp, path)


def words_of(e):
    """An error as a sentence for the user, without secrets."""
    return redact(str(e) if isinstance(e, Fail) else f"{type(e).__name__}: {e}")


SECRET_NAME = r"(?:password|passwd|passphrase|secret|token|api_?key|private_?key|encryption_?key|credentials?)"


def redact(text):
    """Logs and errors can quote settings. Better to hide too much."""
    text = re.sub(r"\b\d{8,12}:[A-Za-z0-9_-]{30,}", "[bot-token]", text)
    text = re.sub(r"eyJ[\w-]{10,}\.[\w-]+\.[\w-]+", "[jwt]", text)
    text = re.sub(r"\b(?:sk|tk|ghp|gho|ghs|xox[a-z]|glpat)[-_][A-Za-z0-9_-]{12,}", "[key]", text)
    text = re.sub(r"://[^/\s:@]+:[^/\s@]+@", "://[login]@", text)
    return re.sub(rf"(?i)([\w-]*{SECRET_NAME}[\w-]*[\"']?\s*[:=]\s*[\"']?)[^\s\"',}}]+", r"\1[hidden]", text)
