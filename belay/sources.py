"""Where versions come from: container registries, GitHub releases, npm. Anonymous and read-only."""

import json
import re
import urllib.error
import urllib.parse

from . import versions
from .util import Fail, fetch

ACCEPT = ", ".join(
    (
        "application/vnd.oci.image.index.v1+json",
        "application/vnd.docker.distribution.manifest.list.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v2+json",
    )
)


def split_image(ref):
    """'traefik:v3' -> ('traefik', 'v3', None); digests come back third."""
    ref, _, digest = ref.partition("@")
    head, _, last = ref.rpartition("/")
    name, _, tag = last.partition(":")
    return (f"{head}/{name}" if head else name), tag or None, digest or None


class Registry:
    """The part of the registry API that Belay needs."""

    def __init__(self, repo):
        first = repo.split("/")[0]
        if "/" in repo and ("." in first or ":" in first or first == "localhost"):
            self.host, self.name = first, repo.split("/", 1)[1]
        else:
            self.host, self.name = "registry-1.docker.io", repo if "/" in repo else f"library/{repo}"
        if self.host == "docker.io":
            self.host = "registry-1.docker.io"
        self.scheme = "http" if re.match(r"(localhost|127\.0\.0\.1)(:|$)", self.host) else "https"
        self.token = None

    def call(self, path, method=None, headers=None):
        url = path if path.startswith("http") else f"{self.scheme}://{self.host}{path}"
        for attempt in (1, 2):
            try:
                auth = {"Authorization": f"Bearer {self.token}"} if self.token else {}
                return fetch(url, {**(headers or {}), **auth}, method=method, timeout=60)
            except urllib.error.HTTPError as e:
                ask = e.headers.get("WWW-Authenticate", "")
                if e.code != 401 or attempt == 2 or not ask.lower().startswith("bearer"):
                    raise Fail(f"{self.host}/{self.name}: the registry answered {e.code}") from None
                part = dict(re.findall(r'(\w+)="([^"]*)"', ask))
                q = {"scope": part.get("scope") or f"repository:{self.name}:pull"}
                if part.get("service"):
                    q["service"] = part["service"]
                body, _ = fetch(part["realm"] + "?" + urllib.parse.urlencode(q))
                self.token = body.get("token") or body.get("access_token")

    def tags(self):
        out, path = [], f"/v2/{self.name}/tags/list?n=1000"
        for _ in range(60):
            body, headers = self.call(path)
            out += body.get("tags") or []
            m = re.search(r'<([^>]+)>;\s*rel="?next', headers.get("Link", ""))
            if not m:
                break
            path = m[1]
        return out

    def digest(self, tag):
        _, headers = self.call(f"/v2/{self.name}/manifests/{tag}", "HEAD", {"Accept": ACCEPT})
        return headers.get("Docker-Content-Digest")

    def created(self, ref):
        """Build date from the image config. For an index, the first real platform."""
        body, _ = self.call(f"/v2/{self.name}/manifests/{ref}", headers={"Accept": ACCEPT})
        if "manifests" in body:
            real = [m for m in body["manifests"] if m.get("platform", {}).get("os") not in (None, "unknown")]
            pick = next((m for m in real if m["platform"].get("architecture") == "amd64"), real[0] if real else None)
            if not pick:
                return None
            body, _ = self.call(f"/v2/{self.name}/manifests/{pick['digest']}", headers={"Accept": ACCEPT})
        cfg, _ = self.call(f"/v2/{self.name}/blobs/{body['config']['digest']}")
        return cfg.get("created")


def image_versions(repo, pattern, only=None):
    """{version: tag} for every tag of the wanted shape."""
    rx, keep = versions.tag_regex(pattern), re.compile(only) if only else None
    out = {}
    for tag in Registry(repo).tags():
        m = rx.match(tag)
        if m and (not keep or keep.search(m[1])):
            # prefer the more precise or v-less spelling only if it is the first one seen
            out.setdefault(m[1], tag)
    # 2.9 next to 2.9.1 is a moving line tag, not a release
    return {v: t for v, t in out.items() if not any(o.startswith(v + ".") for o in out)}


def github_releases(repo, token=None, pages=2):
    """{version: {date, url, notes}} for stable releases."""
    out = {}
    headers = {"Accept": "application/vnd.github+json", **({"Authorization": f"Bearer {token}"} if token else {})}
    for page in range(1, pages + 1):
        try:
            body, _ = fetch(f"https://api.github.com/repos/{repo}/releases?per_page=100&page={page}", headers)
        except urllib.error.HTTPError as e:
            raise Fail(f"GitHub answered {e.code} for {repo}") from None
        for r in body:
            m = re.search(r"(?:^|[^\d.])v?(\d+(?:\.\d+){1,3})$", r["tag_name"])
            if m and not r["prerelease"] and not r["draft"]:
                out.setdefault(m[1], {"date": r["published_at"], "url": r["html_url"], "notes": r.get("body") or ""})
        if len(body) < 100:
            break
    return out


def npm_version(package, channel="latest"):
    body, _ = fetch("https://registry.npmjs.org/" + urllib.parse.quote(package, safe="@"), timeout=60)
    v = body["dist-tags"][channel]
    return {v: {"date": body["time"][v], "url": f"https://www.npmjs.com/package/{package}/v/{v}", "notes": ""}}


BREAKING = re.compile(
    r"breaking|migrat|upgrad(?:e|ing) (?:notes?|guide|steps?)|action required|before (?:you )?upgrad|"
    r"backward.incompatible|deprecat|removed",
    re.I,
)


def breaking_parts(notes):
    """Sections of the notes whose heading speaks of breaking changes or migration, and single lines that do."""
    out, keep, level = [], False, 0
    for text in notes.splitlines():
        m = re.match(r"\s{0,3}(#{1,6})\s+(.*)|\s*\*\*([^*]+)\*\*:?\s*$", text)
        if m:
            depth = len(m[1]) if m[1] else 7
            if keep and depth > level:
                out.append(text)
                continue
            keep, level = bool(BREAKING.search(m[2] or m[3] or "")), depth
            if keep:
                out.append(text)
        elif keep or re.match(r"\s*[-*]\s.*(breaking|\(!\)|!:)", text, re.I):
            out.append(text)
    return "\n".join(out).strip()[:12000]


def dumps(obj):
    return json.dumps(obj, ensure_ascii=False)
