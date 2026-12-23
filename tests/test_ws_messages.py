"""The UI socket survives bad messages instead of dropping the page."""

from __future__ import annotations

import asyncio
import json
import unittest
from unittest import mock

import app


class FakeSocket:
    def __init__(self, messages):
        self.incoming = list(messages)
        self.sent: list[dict] = []

    async def accept(self):
        pass

    async def receive_text(self):
        if not self.incoming:
            raise app.WebSocketDisconnect()
        return self.incoming.pop(0)

    async def send_text(self, text):
        self.sent.append(json.loads(text))


def run_socket(messages):
    ws = FakeSocket(messages)
    with mock.patch("builtins.print"):
        asyncio.run(app.dashboard_ws(ws))
    return ws


class BadMessageTests(unittest.TestCase):
    def test_bad_messages_are_answered_and_the_socket_keeps_going(self):
        ws = run_socket([
            "{not json",
            json.dumps({"type": "set_channels", "updates": [{"channel": "x", "value": 1}]}),
            json.dumps(["a list"]),
            json.dumps({"type": "go_look", "name": "nope"}),
        ])
        types = [m["type"] for m in ws.sent]
        self.assertEqual(types[0], "snapshot")
        self.assertEqual(types[1:4], ["error", "error", "error"])
        # The message after the bad ones was still handled.
        self.assertEqual(ws.sent[4]["type"], "look_result")
        self.assertFalse(ws.sent[4]["ok"])
        self.assertNotIn(ws, app.ui_hub.clients)

    def test_a_flood_of_bad_messages_drops_the_client(self):
        ws = run_socket(["{bad"] * (app.WS_ERROR_LIMIT + 10) + [json.dumps({"type": "release_look"})])
        errors = [m for m in ws.sent if m["type"] == "error"]
        self.assertEqual(len(errors), app.WS_ERROR_LIMIT)
        self.assertFalse(any(m["type"] == "look_result" for m in ws.sent))
        self.assertEqual(app._ws_errors, {})


if __name__ == "__main__":
    unittest.main()
