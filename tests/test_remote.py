"""Phone remote: the LAN key gate, the /remote page and the engine setting."""

from __future__ import annotations

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
import webstatic


async def inner(scope, receive, send):
    if scope["type"] == "websocket":
        await send({"type": "websocket.accept"})
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def call(scope, key="123456"):
    sent = []

    async def receive():
        return {"type": "http.request", "body": b""}

    async def send(message):
        sent.append(message)

    gate = webstatic.RemoteKeyGate(inner, get_key=lambda: key)
    asyncio.run(gate(scope, receive, send))
    return sent


def http(client, query=b"", cookie=None):
    headers = [(b"cookie", cookie.encode())] if cookie else []
    return {"type": "http", "client": (client, 5000), "query_string": query, "headers": headers,
            "method": "GET", "path": "/remote"}


class GateTests(unittest.TestCase):
    def test_this_computer_is_always_let_in(self):
        self.assertEqual(call(http("127.0.0.1"), key="")[0]["status"], 200)

    def test_other_devices_need_the_key(self):
        self.assertEqual(call(http("192.168.1.20"))[0]["status"], 403)
        self.assertEqual(call(http("192.168.1.20", b"key=999999"))[0]["status"], 403)
        ok = call(http("192.168.1.20", b"key=123456"))
        self.assertEqual(ok[0]["status"], 200)
        cookies = [v for k, v in ok[0]["headers"] if k == b"set-cookie"]
        self.assertTrue(cookies and cookies[0].startswith(b"lc_remote=123456"))
        self.assertEqual(call(http("192.168.1.20", cookie="a=1; lc_remote=123456"))[0]["status"], 200)

    def test_tunnel_on_this_computer_needs_the_key(self):
        def tunnel(headers):
            scope = http("127.0.0.1")
            scope["headers"] = headers
            return scope
        self.assertEqual(call(tunnel([(b"host", b"localhost:8000")]))[0]["status"], 200)
        self.assertEqual(call(tunnel([(b"host", b"[::1]:8000")]))[0]["status"], 200)
        self.assertEqual(call(tunnel([(b"host", b"abc.opentunnel.xyz")]))[0]["status"], 403)
        self.assertEqual(call(tunnel([(b"host", b"127.0.0.1:8000"),
                                      (b"x-forwarded-for", b"203.0.113.9")]))[0]["status"], 403)
        ok = tunnel([(b"host", b"abc.opentunnel.xyz"), (b"cookie", b"lc_remote=123456")])
        self.assertEqual(call(ok)[0]["status"], 200)

    def test_no_key_refuses_everyone_else(self):
        self.assertEqual(call(http("192.168.1.20", b"key="), key="")[0]["status"], 403)

    def test_websocket_without_key_is_closed(self):
        ws = {"type": "websocket", "client": ("10.0.0.5", 1), "query_string": b"", "headers": []}
        self.assertEqual(call(ws)[0]["type"], "websocket.close")
        ws["headers"] = [(b"cookie", b"lc_remote=123456")]
        self.assertEqual(call(ws)[0]["type"], "websocket.accept")


class GateRateLimitTests(unittest.TestCase):
    def setUp(self):
        self.now = [100.0]
        self.gate = webstatic.RemoteKeyGate(inner, get_key=lambda: "123456", clock=lambda: self.now[0])

    def status(self, scope):
        sent = []

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(message):
            sent.append(message)

        asyncio.run(self.gate(scope, receive, send))
        return sent[0]["status"]

    def test_guessing_locks_every_key_out_for_a_while(self):
        for n in range(webstatic.RemoteKeyGate.FAIL_LIMIT):
            self.assertEqual(self.status(http("203.0.113.9", f"key={n:06d}".encode())), 403)
        # Locked: even the right key is refused, so a guess cannot be confirmed.
        self.assertEqual(self.status(http("203.0.113.9", b"key=123456")), 403)
        self.assertEqual(self.status(http("192.168.1.20", cookie="lc_remote=123456")), 403)
        # This computer is never locked out.
        self.assertEqual(self.status(http("127.0.0.1")), 200)
        self.now[0] += webstatic.RemoteKeyGate.FAIL_WINDOW_SEC + 1
        self.assertEqual(self.status(http("192.168.1.20", b"key=123456")), 200)

    def test_one_stale_cookie_retrying_does_not_lock(self):
        for _ in range(100):
            self.assertEqual(self.status(http("192.168.1.30", cookie="lc_remote=654321")), 403)
        self.assertEqual(self.status(http("192.168.1.20", cookie="lc_remote=123456")), 200)


class RemoteSettingTests(unittest.TestCase):
    def test_turning_on_sets_host_and_a_key(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(app, "CONFIG_FILE", Path(tmp) / "config.json"), \
                mock.patch.dict(app.state.config, {"server": dict(app.DEFAULT_CONFIG["server"])}), \
                mock.patch.object(app, "remote_ips", lambda: ["192.168.1.9"]):
            info = app.set_remote_access(True)
            self.assertTrue(info["lan"])
            self.assertRegex(info["key"], r"^\d{6}$")
            self.assertEqual(info["urls"], [f"http://192.168.1.9:8000/remote?key={info['key']}"])
            again = app.set_remote_access(True)
            self.assertEqual(again["key"], info["key"])
            off = app.set_remote_access(False)
            self.assertFalse(off["lan"])
            self.assertEqual(off["urls"], [])
            self.assertEqual(app.state.config["server"]["host"], "127.0.0.1")

    def test_qr_code_only_for_shown_urls(self):
        server = dict(app.DEFAULT_CONFIG["server"], host="0.0.0.0", remote_key="654321")
        with mock.patch.dict(app.state.config, {"server": server}), \
                mock.patch.object(app, "remote_ips", lambda: ["192.168.1.9"]):
            res = asyncio.run(app.api_remote_qr(0))
            self.assertEqual(res.status_code, 200)
            self.assertEqual(res.media_type, "image/svg+xml")
            self.assertIn(b"<svg", res.body)
            self.assertEqual(asyncio.run(app.api_remote_qr(1)).status_code, 404)
            self.assertEqual(asyncio.run(app.api_remote_qr(-1)).status_code, 404)
            with mock.patch.object(app, "remote_qr_available", lambda: False):
                self.assertEqual(asyncio.run(app.api_remote_qr(0)).status_code, 501)

    def test_qr_code_for_tunnel_origin(self):
        self.assertEqual(app.remote_origin_url("https://abc.opentunnel.xyz", "654321"),
                         "https://abc.opentunnel.xyz/remote?key=654321")
        self.assertEqual(app.remote_origin_url("http://pc.local:8000/", "1"), "http://pc.local:8000/remote?key=1")
        for bad in ("javascript:alert(1)", "https://a.b/evil", "https://u:p@a.b", "https://a.b?x=1",
                    "ftp://a.b", "https://", "https://a.b:99999"):
            self.assertIsNone(app.remote_origin_url(bad, "654321"), bad)
        self.assertIsNone(app.remote_origin_url("https://a.b", ""))
        server = dict(app.DEFAULT_CONFIG["server"], host="0.0.0.0", remote_key="654321")
        with mock.patch.dict(app.state.config, {"server": server}), \
                mock.patch.object(app, "remote_ips", lambda: []):
            self.assertEqual(asyncio.run(app.api_remote_qr(0, "https://abc.opentunnel.xyz")).status_code, 200)
            self.assertEqual(asyncio.run(app.api_remote_qr(0, "https://a.b/x")).status_code, 404)

    def test_qr_code_encodes_the_url(self):
        import segno.helpers  # noqa: F401  (segno is in requirements.txt)
        svg = app.remote_qr_svg("http://192.168.1.9:8000/remote?key=654321")
        self.assertTrue(svg.lstrip().startswith(b"<svg"))

    def test_remote_page_is_served(self):
        self.assertEqual(webstatic.remote_response().status_code, 200)


if __name__ == "__main__":
    unittest.main()
