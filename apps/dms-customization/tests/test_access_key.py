from fastapi.testclient import TestClient

from ops_console.main import create_app


def test_without_a_key_configured_everything_is_open(monkeypatch):
    monkeypatch.delenv("CONSOLE_ACCESS_KEY", raising=False)
    assert TestClient(create_app("mock")).get("/api/meta").status_code == 200


def test_with_a_key_the_link_opens_it_and_sets_a_cookie_and_others_get_401(monkeypatch):
    monkeypatch.setenv("CONSOLE_ACCESS_KEY", "s3cret")
    c = TestClient(create_app("mock"))
    assert c.get("/api/meta").status_code == 401
    assert c.get("/", params={"key": "wrong"}).status_code == 401
    assert c.get("/api/health").status_code == 200                      # health check stays open (no data)
    r = c.get("/", params={"key": "s3cret"}, follow_redirects=False)
    assert r.status_code in (302, 307) and "console_key=s3cret" in r.headers["set-cookie"]
    c.cookies.set("console_key", "s3cret")
    assert c.get("/api/meta").status_code == 200
