"""Tests for optional app-wide HTTP Basic authentication."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi import FastAPI, WebSocket
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketDenialResponse

from app.config import Settings
from app.security import add_optional_basic_auth_middleware


def _auth_header(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return {"Authorization": f"Basic {token}"}


def _build_app(*, username: str = "", password: str = "", db_dir=None) -> FastAPI:
    import tempfile

    settings = Settings(
        serial_port="",
        tcp_host="",
        ble_address="",
        basic_auth_username=username,
        basic_auth_password=password,
        database_path=str((db_dir or Path(tempfile.mkdtemp())) / "meshcore.db"),
    )
    app = FastAPI()
    add_optional_basic_auth_middleware(app, settings)

    @app.get("/protected")
    async def protected():
        return {"ok": True}

    @app.websocket("/ws")
    async def websocket_endpoint(websocket: WebSocket) -> None:
        await websocket.accept()
        await websocket.send_json({"ok": True})
        await websocket.close()

    return app


def test_http_request_is_denied_without_basic_auth_credentials():
    app = _build_app(username="mesh", password="secret")

    with TestClient(app) as client:
        response = client.get("/protected")

    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}
    # No challenge header: browsers must not pop up their own prompt (login page instead)
    assert "www-authenticate" not in response.headers
    assert response.headers["cache-control"] == "no-store"


def test_http_request_is_allowed_with_valid_basic_auth_credentials():
    app = _build_app(username="mesh", password="secret")

    with TestClient(app) as client:
        response = client.get("/protected", headers=_auth_header("mesh", "secret"))

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_http_request_accepts_case_insensitive_basic_auth_scheme():
    app = _build_app(username="mesh", password="secret")
    header = _auth_header("mesh", "secret")
    header["Authorization"] = header["Authorization"].replace("Basic", "basic")

    with TestClient(app) as client:
        response = client.get("/protected", headers=header)

    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_websocket_handshake_is_denied_without_basic_auth_credentials():
    app = _build_app(username="mesh", password="secret")

    with TestClient(app) as client:
        with pytest.raises(WebSocketDenialResponse) as exc_info:
            with client.websocket_connect("/ws"):
                pass

    response = exc_info.value
    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}
    # No challenge header: browsers must not pop up their own prompt (login page instead)
    assert "www-authenticate" not in response.headers


def test_websocket_handshake_is_allowed_with_valid_basic_auth_credentials():
    app = _build_app(username="mesh", password="secret")

    with TestClient(app) as client:
        with client.websocket_connect("/ws", headers=_auth_header("mesh", "secret")) as websocket:
            assert websocket.receive_json() == {"ok": True}


# ── Login page + session cookie (SpokaneMesh fork) ──────────────────────────

HTML = {"Accept": "text/html,application/xhtml+xml"}


def _login(client, username="mesh", password="secret", nxt="/", headers=None):
    return client.post(
        "/auth/login",
        data={"username": username, "password": password, "next": nxt},
        headers=headers or {},
        follow_redirects=False,
    )


def test_browser_page_load_redirects_to_login_page():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = client.get("/protected?x=1", headers=HTML, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login?next=%2Fprotected%3Fx%3D1"


def test_login_page_is_a_fillable_form():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = client.get("/auth/login?next=/x")
    assert response.status_code == 200
    body = response.text
    assert 'autocomplete="username"' in body
    assert 'autocomplete="current-password"' in body
    assert 'value="/x"' in body
    csp = response.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in csp
    # the one inline script (keeps the URL fragment) is allowed by its hash only
    assert (
        "script-src 'sha256-" in csp
        and "unsafe-inline'" not in csp.split("script-src")[1].split(";")[0]
    )


def test_login_sets_session_cookie_that_grants_http_and_websocket():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = _login(client, nxt="/protected#chan")
        assert response.status_code == 303
        assert response.headers["location"] == "/protected#chan"
        cookie = response.headers["set-cookie"]
        assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Max-Age=" in cookie
        assert client.get("/protected").json() == {"ok": True}
        with client.websocket_connect("/ws") as websocket:
            assert websocket.receive_json() == {"ok": True}


def test_wrong_password_shows_error_and_no_cookie():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = _login(client, password="nope")
        assert response.status_code == 401
        assert "Wrong username or password" in response.text
        assert "set-cookie" not in response.headers
        assert client.get("/protected").status_code == 401


def test_tampered_or_expired_cookie_is_rejected():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        _login(client)
        token = client.cookies.get("rt_session")
        expires, nonce, sig = token.split(".")
        client.cookies.clear()
        client.cookies.set("rt_session", f"{int(expires) + 999}.{nonce}.{sig}")
        assert client.get("/protected").status_code == 401
        client.cookies.clear()
        client.cookies.set("rt_session", f"1.{nonce}.{sig}")
        assert client.get("/protected").status_code == 401


def test_password_change_ends_sessions(tmp_path):
    app1 = _build_app(username="mesh", password="secret", db_dir=tmp_path)
    with TestClient(app1) as client:
        _login(client)
        token = client.cookies.get("rt_session")
    app2 = _build_app(username="mesh", password="changed", db_dir=tmp_path)
    with TestClient(app2) as client:
        client.cookies.set("rt_session", token)
        assert client.get("/protected").status_code == 401
    app3 = _build_app(username="mesh", password="secret", db_dir=tmp_path)
    with TestClient(app3) as client:  # same secret file + same password: still valid after restart
        client.cookies.set("rt_session", token)
        assert client.get("/protected").status_code == 200
    assert oct((tmp_path / ".session_secret").stat().st_mode & 0o777) == "0o600"


def test_cross_origin_requests_with_cookie_are_refused():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        _login(client)
        evil = {"Origin": "https://other.example"}
        assert client.get("/protected", headers=evil).status_code == 403
        assert client.get("/protected", headers={"Origin": "http://testserver"}).status_code == 200
        with pytest.raises(WebSocketDenialResponse) as exc_info:
            with client.websocket_connect("/ws", headers=evil):
                pass
        assert exc_info.value.status_code == 403


def test_login_post_from_another_origin_is_refused():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = _login(client, headers={"Origin": "https://other.example"})
    assert response.status_code == 403
    assert "set-cookie" not in response.headers


@pytest.mark.parametrize(
    "nxt",
    [
        "https://evil.example/",
        "//evil.example/",
        "/\\evil.example",
        "javascript:alert(1)",
        "/auth/logout",
    ],
)
def test_next_only_allows_local_paths(nxt):
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        response = _login(client, nxt=nxt)
    assert response.status_code == 303
    assert response.headers["location"] == "/"


def test_failed_logins_are_rate_limited():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        for _ in range(5):
            assert _login(client, password="nope").status_code == 401
        blocked = _login(client)  # even the right password waits now
    assert blocked.status_code == 429
    assert "set-cookie" not in blocked.headers


def test_logout_clears_cookie():
    app = _build_app(username="mesh", password="secret")
    with TestClient(app) as client:
        _login(client)
        response = client.get("/auth/logout", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/auth/login"
    assert (
        "rt_session=;" in response.headers["set-cookie"]
        and "Max-Age=0" in response.headers["set-cookie"]
    )


def test_public_icons_load_without_session_but_api_does_not():
    app = _build_app(username="mesh", password="secret")

    @app.get("/favicon.svg")
    async def favicon():
        return {"icon": True}

    with TestClient(app) as client:
        assert client.get("/favicon.svg").status_code == 200
        assert client.get("/protected").status_code == 401
