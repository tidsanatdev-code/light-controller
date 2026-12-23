"""Static UI files (dashboard, service worker, vendor scripts).

Shared by ``app.py`` (the DMX engine, which still serves the UI when run on
its own) and ``web.py`` (the separate web server started by ``run.py``).
"""

from __future__ import annotations

import asyncio
import hmac
import time
from pathlib import Path
from typing import Any

from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response

import version

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

VENDOR_FILES = {
    "litegraph.min.js": "text/javascript",
    "litegraph.css": "text/css",
    "three-stage.min.js": "text/javascript",
}


def static_file_path(name: str) -> Path | None:
    """Look up a static file in static/ first, then the project root."""
    for base in (STATIC_DIR, BASE_DIR):
        candidate = base / name
        if candidate.exists():
            return candidate
    return None


def dashboard_index_path() -> Path | None:
    return static_file_path("index.html")


def service_worker_build_id() -> str:
    """Cache-busting id for the offline shell.

    Covers both the dashboard and the worker itself so editing either file
    produces a new service-worker cache name.
    """
    parts: list[str] = []
    for name in ("index.html", "sw.js"):
        path = static_file_path(name)
        if path is None:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        parts.append(f"{st.st_mtime_ns}-{st.st_size}")
    return "_".join(parts) if parts else "dev"


def service_worker_response() -> Response:
    sw_path = static_file_path("sw.js")
    if sw_path is None:
        return Response("/* sw.js missing */", status_code=404, media_type="application/javascript")
    try:
        content = sw_path.read_text(encoding="utf-8").replace("__BUILD_ID__", service_worker_build_id())
    except OSError:
        return Response("/* sw.js unavailable */", status_code=500, media_type="application/javascript")
    return Response(
        content,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


def vendor_response(name: str) -> Response:
    media_type = VENDOR_FILES.get(name)
    if media_type is None:
        return Response("", status_code=404)
    path = STATIC_DIR / "vendor" / name
    if not path.exists():
        return Response("", status_code=404)
    return FileResponse(path, media_type=media_type)


def dashboard_response() -> Response:
    index = dashboard_index_path()
    if index is not None:
        try:
            html = index.read_text(encoding="utf-8")
        except OSError:
            return JSONResponse({"error": "index.html unavailable"}, status_code=500)
        return HTMLResponse(html.replace("__APP_VERSION__", version.app_version()))
    return JSONResponse({"error": "index.html not found in static/ or root directory"}, status_code=404)


def _is_peer_reset_noise(context: dict[str, Any]) -> bool:
    """A client that vanished mid-close (tab closed, PC asleep, engine restart).

    On Windows the Proactor loop logs these from
    `_ProactorBasePipeTransport._call_connection_lost` as a scary traceback
    (WinError 10054). The socket is gone either way; nothing to handle.
    """
    exc = context.get("exception")
    if not isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
        return False
    text = f"{context.get('message', '')} {context.get('handle', '')}"
    return "_call_connection_lost" in text or "connection_lost" in text


def quiet_connection_resets(loop: asyncio.AbstractEventLoop | None = None) -> None:
    """Drop asyncio's peer-reset noise; every other loop error is still logged."""
    loop = loop or asyncio.get_running_loop()
    previous = loop.get_exception_handler()

    def handler(the_loop: asyncio.AbstractEventLoop, context: dict[str, Any]) -> None:
        if _is_peer_reset_noise(context):
            return
        if previous is not None:
            previous(the_loop, context)
        else:
            the_loop.default_exception_handler(context)

    loop.set_exception_handler(handler)


# ---------------------------------------------------------------------------
# Phone remote: /remote page and the LAN key gate
# ---------------------------------------------------------------------------

REMOTE_COOKIE = "lc_remote"


def remote_response() -> Response:
    path = static_file_path("remote.html")
    if path is None:
        return Response("remote.html missing", status_code=404)
    return FileResponse(path, media_type="text/html", headers={"Cache-Control": "no-cache"})


def _is_loopback(host: str | None) -> bool:
    return host in ("127.0.0.1", "::1", "localhost") or bool(host and host.startswith("127."))


# Headers a reverse proxy or tunnel (ngrok, cloudflared, opentunnel...) adds.
_PROXY_HEADERS = (b"x-forwarded-for", b"x-forwarded-host", b"forwarded", b"x-real-ip")


def _host_name(scope: dict[str, Any]) -> str:
    """The Host header without its port (``[::1]:8000`` -> ``::1``)."""
    for name, value in scope.get("headers", []):
        if name == b"host":
            host = value.decode("latin-1").strip().lower()
            if host.startswith("["):
                return host[1:].split("]", 1)[0]
            return host.rsplit(":", 1)[0] if host.count(":") == 1 else host
    return ""


def is_local_request(scope: dict[str, Any]) -> bool:
    """True only for this computer talking to itself.

    A tunnel runs on this computer, so its requests also come from
    127.0.0.1; it is told apart by its forwarding headers or by a Host
    that is not a loopback name. Those visitors need the key like a phone.
    """
    client = scope.get("client") or (None, None)
    if not _is_loopback(client[0]):
        return False
    if any(name in _PROXY_HEADERS for name, _ in scope.get("headers", [])):
        return False
    host = _host_name(scope)
    return host == "" or _is_loopback(host)


def _query_key(scope: dict[str, Any]) -> str | None:
    from urllib.parse import parse_qs

    raw = scope.get("query_string", b"").decode("latin-1")
    values = parse_qs(raw).get("key")
    return values[0] if values else None


def _cookie_key(scope: dict[str, Any]) -> str | None:
    for name, value in scope.get("headers", []):
        if name == b"cookie":
            for part in value.decode("latin-1").split(";"):
                key, _, val = part.strip().partition("=")
                if key == REMOTE_COOKIE:
                    return val
    return None


def _same(given: str | None, key: str) -> bool:
    """Constant-time key check (no timing hint about how many digits match)."""
    return given is not None and hmac.compare_digest(given.encode("utf-8"), key.encode("utf-8"))


class RemoteKeyGate:
    """ASGI middleware: other devices on the network need the remote key.

    This computer (loopback, not via a tunnel) is always let in. Anyone
    else, a tunnel visitor included, must bring the
    key once as ``?key=...`` (the link shown in Settings > Connection), which
    is then kept as a cookie for the page, its socket and its API calls.
    With no key set, other devices are refused outright.

    The key is only 6 digits, and a tunnel puts it on the internet, so
    wrong keys are rate limited: after ``FAIL_LIMIT`` different wrong keys
    within ``FAIL_WINDOW_SEC`` every key is refused (right ones too, so
    guessing learns nothing) until the window has passed. Different keys,
    so a phone retrying an old cookie cannot lock everyone out. This
    computer still gets in.
    """

    FAIL_LIMIT = 20
    FAIL_WINDOW_SEC = 60.0

    def __init__(self, app: Any, get_key: Any, clock: Any = time.monotonic) -> None:
        self.app = app
        self.get_key = get_key
        self.clock = clock
        self._fails: dict[str, float] = {}  # wrong key -> last tried

    def _locked(self, now: float) -> bool:
        self._fails = {k: t for k, t in self._fails.items() if now - t < self.FAIL_WINDOW_SEC}
        return len(self._fails) >= self.FAIL_LIMIT

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        if is_local_request(scope):
            await self.app(scope, receive, send)
            return
        key = str(self.get_key() or "")
        given = _query_key(scope)
        cookie_key = _cookie_key(scope)
        now = self.clock()
        locked = self._locked(now)
        ok = (
            not locked
            and bool(key)
            and (_same(given, key) or _same(cookie_key, key))
        )
        if not ok and not locked:
            for wrong in (given, cookie_key):
                if wrong and not _same(wrong, key):
                    self._fails[wrong[:32]] = now
        if not ok:
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 4403})
                return
            response = Response(
                "This Light Controller needs the remote link from Settings > Connection.",
                status_code=403,
                media_type="text/plain",
            )
            await response(scope, receive, send)
            return
        if _same(given, key) and scope["type"] == "http":
            cookie = f"{REMOTE_COOKIE}={key}; Path=/; Max-Age=31536000; SameSite=Strict; HttpOnly"

            async def send_with_cookie(message: dict[str, Any]) -> None:
                if message.get("type") == "http.response.start":
                    headers = list(message.get("headers", []))
                    headers.append((b"set-cookie", cookie.encode("latin-1")))
                    message = {**message, "headers": headers}
                await send(message)

            await self.app(scope, receive, send_with_cookie)
            return
        await self.app(scope, receive, send)
