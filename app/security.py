"""ASGI middleware for optional app-wide authentication.

Upstream protects everything with HTTP Basic auth, which makes browsers show their
own username/password popup. Password managers such as Bitwarden can't fill that
popup, so this fork (SpokaneMesh) adds a login page:

- Browsers: an unauthenticated page load is redirected to `/auth/login`, a normal
  HTML form (`autocomplete="username"` / `"current-password"`). Signing in sets an
  HttpOnly session cookie (HMAC-signed, 30 days) that covers HTTP and the WebSocket.
- Scripts: an `Authorization: Basic ...` header with the same credentials keeps
  working, so API clients and watchdogs need no change.
- 401 responses no longer carry `WWW-Authenticate`, so the browser never pops up
  its own prompt; the frontend sends the user to the login page instead.

Cookie-authenticated requests must come from this site: a request whose Origin
header names another origin is refused (the CORS middleware allows any origin with
credentials, and a session cookie would otherwise ride along from sibling
subdomains). Failed sign-ins are rate limited per address and overall.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import html
import json
import logging
import os
import secrets
import time
from collections import deque
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from starlette.datastructures import Headers

logger = logging.getLogger(__name__)

_AUTH_REALM = "RemoteTerm"
_UNAUTHORIZED_BODY = json.dumps({"detail": "Unauthorized"}).encode("utf-8")
_FORBIDDEN_BODY = json.dumps({"detail": "Forbidden: cross-origin request"}).encode("utf-8")

SESSION_COOKIE = "rt_session"
SESSION_SECONDS = 30 * 24 * 3600
LOGIN_PATH = "/auth/login"
LOGOUT_PATH = "/auth/logout"
_MAX_FORM_BYTES = 8192
_FAIL_WINDOW = 15 * 60
_FAIL_PER_CLIENT = 5
_FAIL_OVERALL = 30
# Files the browser fetches without (or before) a session: icons and the manifest.
_PUBLIC_FILES = {
    "/favicon.ico",
    "/favicon.svg",
    "/favicon-96x96.png",
    "/favicon-256x256.png",
    "/apple-touch-icon.png",
    "/robots.txt",
    "/site.webmanifest",
    "/web-app-manifest-192x192.png",
    "/web-app-manifest-512x512.png",
}


def _session_secret_file(database_path: str) -> Path:
    return Path(database_path).expanduser().resolve().parent / ".session_secret"


def load_session_secret(database_path: str) -> bytes:
    """A random 32-byte secret kept next to the database (created 0600 on first use),
    so sessions survive restarts. Falls back to a per-process secret if the
    directory isn't writable (sessions then end at restart)."""
    path = _session_secret_file(database_path)
    try:
        data = path.read_bytes()
        if len(data) >= 32:
            return data
    except FileNotFoundError:
        pass
    except OSError as exc:
        logger.warning("Can't read session secret %s: %s", path, exc)
        return secrets.token_bytes(32)
    secret = secrets.token_bytes(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secret)
    except OSError as exc:
        logger.warning("Can't save session secret %s (sessions end at restart): %s", path, exc)
    return secret


class BasicAuthMiddleware:
    """Protect all HTTP and WebSocket entrypoints: login page + session cookie for
    browsers, HTTP Basic for scripts."""

    def __init__(
        self,
        app,
        *,
        username: str,
        password: str,
        realm: str = _AUTH_REALM,
        session_secret: bytes | None = None,
    ) -> None:
        self.app = app
        self.username = username
        self.password = password
        self.realm = realm
        secret = session_secret or secrets.token_bytes(32)
        # The key depends on the credentials too: changing the password ends every session.
        self._key = hmac.new(secret, f"{username}\0{password}".encode(), hashlib.sha256).digest()
        self._fails: dict[str, deque[float]] = {}
        self._all_fails: deque[float] = deque()

    # ── credentials ──────────────────────────────────────────────────────────
    def _credentials_ok(self, username: str, password: str) -> bool:
        user_ok = secrets.compare_digest(username.encode("utf-8"), self.username.encode("utf-8"))
        pass_ok = secrets.compare_digest(password.encode("utf-8"), self.password.encode("utf-8"))
        return user_ok and pass_ok

    def _basic_ok(self, headers: Headers) -> bool:
        authorization = headers.get("authorization")
        if not authorization:
            return False
        scheme, _, token = authorization.partition(" ")
        if not token or scheme.lower() != "basic":
            return False
        try:
            decoded = base64.b64decode(token.strip(), validate=True).decode("utf-8")
        except (binascii.Error, UnicodeDecodeError):
            logger.debug("Rejecting malformed basic auth header")
            return False
        username, sep, password = decoded.partition(":")
        if not sep:
            return False
        return self._credentials_ok(username, password)

    # ── session cookie ───────────────────────────────────────────────────────
    def _sign(self, payload: str) -> str:
        return hmac.new(self._key, payload.encode("ascii"), hashlib.sha256).hexdigest()

    def new_session_token(self, now: float | None = None) -> str:
        expires = int((now if now is not None else time.time()) + SESSION_SECONDS)
        payload = f"{expires}.{secrets.token_hex(8)}"
        return f"{payload}.{self._sign(payload)}"

    def _session_ok(self, headers: Headers) -> bool:
        token = _cookie(headers, SESSION_COOKIE)
        if not token:
            return False
        payload, _, sig = token.rpartition(".")
        if not payload or not hmac.compare_digest(sig, self._sign(payload)):
            return False
        try:
            expires = int(payload.split(".", 1)[0])
        except ValueError:
            return False
        return expires > time.time()

    # ── rate limiting ────────────────────────────────────────────────────────
    def _prune(self, q: deque[float], now: float) -> None:
        while q and q[0] < now - _FAIL_WINDOW:
            q.popleft()

    def _blocked(self, client: str) -> bool:
        now = time.time()
        self._prune(self._all_fails, now)
        q = self._fails.get(client)
        if q is not None:
            self._prune(q, now)
        return len(self._all_fails) >= _FAIL_OVERALL or (
            q is not None and len(q) >= _FAIL_PER_CLIENT
        )

    def _record_fail(self, client: str) -> None:
        now = time.time()
        self._all_fails.append(now)
        self._fails.setdefault(client, deque()).append(now)
        if len(self._fails) > 1000:  # bound memory; stale entries only
            for k in [k for k, q in self._fails.items() if not q or q[-1] < now - _FAIL_WINDOW]:
                del self._fails[k]

    # ── ASGI entrypoint ──────────────────────────────────────────────────────
    async def __call__(self, scope, receive, send) -> None:
        scope_type = scope["type"]
        if scope_type not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        root = scope.get("root_path", "") or ""
        path = scope.get("path", "")
        rel = path[len(root) :] if root and path.startswith(root) else path

        if scope_type == "http" and rel in (LOGIN_PATH, LOGOUT_PATH):
            await self._auth_endpoint(scope, receive, send, headers, rel, root)
            return

        if self._basic_ok(headers):
            await self.app(scope, receive, send)
            return

        if self._session_ok(headers):
            if not _same_origin(headers, scope):
                await _send_json(send, scope_type, 403, _FORBIDDEN_BODY)
                return
            await self.app(scope, receive, send)
            return

        if scope_type == "http" and scope.get("method") in ("GET", "HEAD") and rel in _PUBLIC_FILES:
            await self.app(scope, receive, send)
            return

        if (
            scope_type == "http"
            and scope.get("method") in ("GET", "HEAD")
            and "text/html" in headers.get("accept", "")
        ):
            target = rel + (
                ("?" + scope["query_string"].decode("latin-1")) if scope.get("query_string") else ""
            )
            await _redirect(send, f"{root}{LOGIN_PATH}?next={quote(target, safe='')}")
            return

        await _send_json(send, scope_type, 401, _UNAUTHORIZED_BODY)

    async def _auth_endpoint(
        self, scope, receive, send, headers: Headers, rel: str, root: str
    ) -> None:
        method = scope.get("method")
        secure = _is_https(scope, headers)
        if rel == LOGOUT_PATH:
            await _redirect(send, f"{root}{LOGIN_PATH}", cookie=_cookie_header("", 0, secure, root))
            return

        query = parse_qs(scope.get("query_string", b"").decode("latin-1"))
        if method in ("GET", "HEAD"):
            nxt = _safe_next(query.get("next", [""])[0])
            if self._session_ok(headers):
                await _redirect(send, root + nxt)
                return
            await _send_page(send, 200, _login_page(nxt, ""))
            return
        if method != "POST":
            await _send_json(
                send, "http", 405, json.dumps({"detail": "Method Not Allowed"}).encode()
            )
            return
        if not _same_origin(headers, scope):
            await _send_json(send, "http", 403, _FORBIDDEN_BODY)
            return

        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if len(body) > _MAX_FORM_BYTES:
                await _send_json(send, "http", 413, json.dumps({"detail": "Too large"}).encode())
                return
            if not message.get("more_body"):
                break
        form = parse_qs(body.decode("utf-8", "replace"))
        nxt = _safe_next(form.get("next", [""])[0])
        client = _client_ip(scope, headers)
        if self._blocked(client):
            logger.warning("Login refused for %s: too many failed sign-ins", client)
            await _send_page(
                send,
                429,
                _login_page(nxt, "Too many failed sign-ins. Wait 15 minutes and try again."),
            )
            return
        if not self._credentials_ok(form.get("username", [""])[0], form.get("password", [""])[0]):
            self._record_fail(client)
            logger.warning("Failed sign-in from %s", client)
            await _send_page(send, 401, _login_page(nxt, "Wrong username or password."))
            return
        logger.info("Signed in from %s", client)
        await _redirect(
            send,
            root + nxt,
            cookie=_cookie_header(self.new_session_token(), SESSION_SECONDS, secure, root),
        )


# ── helpers ──────────────────────────────────────────────────────────────────
def _cookie(headers: Headers, name: str) -> str:
    for part in headers.get("cookie", "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == name:
            return v
    return ""


def _is_https(scope, headers: Headers) -> bool:
    proto = headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    return scope.get("scheme") in ("https", "wss") or proto == "https"


def _same_origin(headers: Headers, scope) -> bool:
    origin = headers.get("origin")
    if not origin:
        return True  # same-origin GETs and non-browser clients send none
    if origin == "null":
        return False
    host = headers.get("x-forwarded-host") or headers.get("host") or ""
    return urlsplit(origin).netloc.lower() == host.split(",")[0].strip().lower()


def _client_ip(scope, headers: Headers) -> str:
    fwd = headers.get("x-forwarded-for", "")
    if fwd:
        return fwd.split(",")[0].strip()[:64]
    client = scope.get("client")
    return client[0] if client else "?"


def _safe_next(nxt: str) -> str:
    """Only local paths: no scheme, no host, no //evil.example or backslash tricks."""
    if (
        not nxt.startswith("/")
        or nxt.startswith("//")
        or "\\" in nxt
        or any(ord(c) < 32 for c in nxt)
    ):
        return "/"
    if nxt.startswith(LOGIN_PATH) or nxt.startswith(LOGOUT_PATH):
        return "/"
    return nxt


def _cookie_header(value: str, max_age: int, secure: bool, root: str) -> bytes:
    parts = [
        f"{SESSION_COOKIE}={value}",
        f"Path={root or '/'}",
        f"Max-Age={max_age}",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts).encode("latin-1")


async def _redirect(send, location: str, cookie: bytes | None = None) -> None:
    location = quote(location, safe="/?&=#%:;,+@!$'()*~-._")
    headers = [
        (b"location", location.encode("latin-1")),
        (b"cache-control", b"no-store"),
        (b"content-length", b"0"),
    ]
    if cookie is not None:
        headers.append((b"set-cookie", cookie))
    await send({"type": "http.response.start", "status": 303, "headers": headers})
    await send({"type": "http.response.body", "body": b""})


async def _send_json(send, scope_type: str, status: int, body: bytes) -> None:
    prefix = "websocket.http" if scope_type == "websocket" else "http"
    await send(
        {
            "type": f"{prefix}.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"cache-control", b"no-store"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": f"{prefix}.response.body", "body": body})


async def _send_page(send, status: int, page: str) -> None:
    body = page.encode("utf-8")
    await send(
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"text/html; charset=utf-8"),
                (b"cache-control", b"no-store"),
                (b"content-length", str(len(body)).encode("ascii")),
                (
                    b"content-security-policy",
                    (
                        f"default-src 'none'; script-src {_KEEP_HASH_CSP}; style-src 'unsafe-inline'; "
                        "img-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
                    ).encode("ascii"),
                ),
                (b"x-frame-options", b"DENY"),
                (b"referrer-policy", b"same-origin"),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})


# The server never sees the URL fragment (RemoteTerm keeps the open conversation there),
# so the page adds it to "next" just before the form is sent.
_KEEP_HASH_JS = (
    "document.addEventListener('submit',function(){var n=document.getElementById('next');"
    "if(location.hash&&n.value.indexOf('#')<0){n.value+=location.hash;}});"
)
_KEEP_HASH_CSP = (
    "'sha256-" + base64.b64encode(hashlib.sha256(_KEEP_HASH_JS.encode()).digest()).decode() + "'"
)


def _login_page(nxt: str, error: str) -> str:
    err = f'<p class="err" role="alert">{html.escape(error)}</p>' if error else ""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex">
<title>Sign in · RemoteTerm</title>
<link rel="icon" href="../favicon.svg">
<style>
:root{{color-scheme:dark}}
body{{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
background:#0b0f14;color:#e5e7eb;font:16px/1.4 system-ui,-apple-system,Segoe UI,Roboto,sans-serif}}
main{{width:min(340px,90vw);padding:28px;border:1px solid #263041;border-radius:12px;background:#111827}}
h1{{margin:0 0 18px;font-size:20px;font-weight:600}}
label{{display:block;margin:12px 0 4px;font-size:14px;color:#9ca3af}}
input{{width:100%;box-sizing:border-box;padding:10px 12px;font-size:16px;color:#e5e7eb;
background:#0b0f14;border:1px solid #374151;border-radius:8px}}
input:focus{{outline:2px solid #3b82f6;border-color:#3b82f6}}
button{{width:100%;margin-top:20px;padding:11px;font-size:16px;font-weight:600;color:#fff;
background:#2563eb;border:0;border-radius:8px;cursor:pointer}}
button:hover{{background:#1d4ed8}}
.err{{margin:0 0 8px;padding:8px 10px;border-radius:8px;background:#451a1a;color:#fecaca;font-size:14px}}
</style></head>
<body><main>
<h1>RemoteTerm</h1>
{err}
<form method="post" action="login" autocomplete="on">
<input type="hidden" id="next" name="next" value="{html.escape(nxt)}">
<label for="username">Username</label>
<input id="username" name="username" type="text" autocomplete="username" autocapitalize="none" spellcheck="false" required autofocus>
<label for="password">Password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
<button type="submit">Sign in</button>
</form>
</main><script>{_KEEP_HASH_JS}</script></body></html>
"""


def add_optional_basic_auth_middleware(app, settings) -> None:
    """Enable app-wide auth (login page + Basic) when configured via environment variables."""
    if not settings.basic_auth_enabled:
        return

    app.add_middleware(
        BasicAuthMiddleware,
        username=settings.basic_auth_username,
        password=settings.basic_auth_password,
        session_secret=load_session_secret(settings.database_path),
    )
