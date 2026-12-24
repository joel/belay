"""Version numbers, tags, and the way from one version to another."""

import re

NUMBER = r"v?(\d+(?:\.\d+){1,3})"


def key(version):
    return tuple(int(x) for x in re.findall(r"\d+", version)[:4])


def tag_regex(pattern="{v}"):
    """'{v}-alpine' -> matches '17.10-alpine' and captures '17.10'. A leading v is optional."""
    if pattern.count("{v}") != 1:
        raise ValueError("tag needs {v} exactly once, for example '{v}-alpine'")
    before, after = pattern.split("{v}")
    return re.compile(f"^{re.escape(before)}{NUMBER}{re.escape(after)}$")


def line(version, parts=None):
    """The release line whose change can break things: 3.x, or 0.18.x, or 2026.12 with parts=2."""
    k = key(version)
    return k[:parts] if parts else (k[:2] if k and k[0] == 0 else k[:1])


def path(installed, candidates, parts=None):
    """Versions to step through, oldest first: the newest of the current line, then the newest of each later line.

    Never two lines at once, so that a failure points at one set of release notes."""
    newer = sorted((v for v in candidates if key(v) > key(installed)), key=key)
    return [v for i, v in enumerate(newer) if i + 1 == len(newer) or line(newer[i + 1], parts) != line(v, parts)]
