import re

import pytest

pytest.importorskip("flask")
from belay.web.app import Door, create  # noqa: E402

URL = "https://updates.example"
HERE = {"Origin": URL}


@pytest.fixture
def door(tmp_path):
    return Door(tmp_path)


@pytest.fixture
def web(door):
    seen = []
    app = create(lambda do, **a: (seen.append((do, a)), {"ok": True})[1], door, URL)
    c = app.test_client()
    c.seen = seen
    return c


def code(door):
    return (door.folder / "setup-code").read_text()


def setup(web, door, password="correct horse"):
    return web.post(
        "/setup", base_url=URL, headers=HERE, data={"code": code(door), "password": password, "again": password}
    )


def test_first_visit_needs_the_code(web, door):
    assert web.get("/", base_url=URL).location == "/setup"
    assert (
        web.post(
            "/setup",
            base_url=URL,
            headers=HERE,
            data={"code": "nope", "password": "correct horse", "again": "correct horse"},
        ).status_code
        == 403
    )
    assert not door.account()
    r = setup(web, door)
    cookie = r.headers["Set-Cookie"]
    assert r.status_code == 302 and all(x in cookie for x in ("__Host-belay=", "Secure", "HttpOnly", "SameSite=Strict"))
    assert not (door.folder / "setup-code").exists()
    assert "correct horse" not in (door.folder / "account.json").read_text()
    assert re.search("[0-7]00$", oct((door.folder / "account.json").stat().st_mode))
    assert web.post("/setup", base_url=URL, headers=HERE, data={}).location == "/"  # only once


def test_nothing_without_signing_in(web, door):
    setup(web, door)
    web.post("/logout", base_url=URL, headers=HERE)
    assert web.get("/", base_url=URL).location == "/login"
    assert web.get("/api/overview", base_url=URL).status_code == 401
    assert web.post("/api/update", base_url=URL, headers=HERE, json={"service": "a"}).status_code == 401
    assert web.seen == []


def test_only_from_its_own_page(web, door):
    setup(web, door)
    for headers in ({"Origin": "https://evil.example"}, {}, {"Origin": "null"}):
        assert web.post("/api/update", base_url=URL, headers=headers, json={"service": "a"}).status_code == 403
    assert web.post("/api/update", base_url=URL, headers=HERE, data="service=a").status_code == 403
    assert web.get("/api/update?service=a", base_url=URL).status_code == 404
    assert web.post("/api/overview", base_url=URL, headers=HERE, json={}).status_code == 403
    assert web.seen == []
    assert (
        web.post(
            "/api/update", base_url=URL, headers=HERE, json={"service": "a", "version": "1", "path": "/etc"}
        ).status_code
        == 200
    )
    assert web.seen == [("update", {"service": "a", "version": "1"})]


def test_guessing_gets_slow(web, door):
    setup(web, door)
    web.post("/logout", base_url=URL, headers=HERE)
    codes = [web.post("/login", base_url=URL, headers=HERE, data={"password": "wrong"}).status_code for _ in range(9)]
    assert codes[:8] == [403] * 8 and codes[8] == 429
    assert web.post("/login", base_url=URL, headers=HERE, data={"password": "correct horse"}).status_code == 429


def test_headers_and_offline(door):
    def away(do, **a):
        raise FileNotFoundError

    c = create(away, door, URL).test_client()
    setup(c, door)
    r = c.get("/api/overview", base_url=URL)
    assert r.status_code == 503 and r.json["offline"]
    csp = c.get("/", base_url=URL).headers["Content-Security-Policy"]
    assert "default-src 'none'" in csp and "unsafe" not in csp
