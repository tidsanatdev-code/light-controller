"""Grand Master: which channels it scales, the scaling math, and set_master."""

from __future__ import annotations

import json
import unittest

import app


def fixture(**overrides):
    base = {
        "id": "fx_1",
        "label": "Light",
        "universe": 1,
        "start_addr": 1,
        "mode": "DRGBW",
        "truss_id": "truss_1",
        "x": 0.5,
        "y": 0.12,
        "audio_sync": True,
    }
    base.update(overrides)
    return base


class MasterChannelTests(unittest.TestCase):
    def test_dimmer_only_when_fixture_has_one(self):
        self.assertEqual(app.master_channels_for_fixture(fixture(mode="DRGBW", start_addr=8)), (8,))
        self.assertEqual(app.master_channels_for_fixture(fixture(mode="DIMMER", start_addr=201)), (201,))

    def test_moving_head_scales_dimmer_not_pan_tilt(self):
        self.assertEqual(app.master_channels_for_fixture(fixture(mode="MOVING", start_addr=1)), (3,))

    def test_rgb_without_dimmer_scales_colours(self):
        self.assertEqual(app.master_channels_for_fixture(fixture(mode="RGB", start_addr=5)), (5, 6, 7))

    def test_universe_offset(self):
        self.assertEqual(app.master_channels_for_fixture(fixture(mode="DIMMER", universe=2, start_addr=1)), (513,))


class ApplyMasterTests(unittest.TestCase):
    def setUp(self):
        self.fixtures = [fixture(mode="MOVING", start_addr=1), fixture(id="fx_2", mode="RGB", start_addr=20)]
        self.frame = [(1, 200), (2, 100), (3, 255), (4, 255), (20, 100), (21, 50), (22, 0), (99, 77)]

    def test_full_is_untouched(self):
        self.assertIs(app.apply_master(self.frame, self.fixtures, 1.0), self.frame)

    def test_half_scales_only_intensity(self):
        out = dict(app.apply_master(self.frame, self.fixtures, 0.5))
        self.assertEqual(out[1], 200)  # pan
        self.assertEqual(out[2], 100)  # tilt
        self.assertEqual(out[3], 128)  # dimmer 255 * 0.5
        self.assertEqual(out[4], 255)  # head red: the dimmer already scales it
        self.assertEqual(out[20], 50)
        self.assertEqual(out[21], 25)
        self.assertEqual(out[99], 77)  # unpatched channel

    def test_zero_is_dark_and_keeps_order(self):
        out = app.apply_master(self.frame, self.fixtures, 0.0)
        self.assertEqual([ch for ch, _ in out], [ch for ch, _ in self.frame])
        self.assertEqual(dict(out)[3], 0)

    def test_repatch_in_place_is_picked_up(self):
        fixtures = [fixture(mode="DIMMER", start_addr=10)]
        self.assertEqual(dict(app.apply_master([(10, 200)], fixtures, 0.5))[10], 100)
        fixtures[0]["start_addr"] = 11
        out = dict(app.apply_master([(10, 200), (11, 200)], fixtures, 0.5))
        self.assertEqual(out, {10: 200, 11: 100})


class SetMasterMessageTests(unittest.IsolatedAsyncioTestCase):
    class FakeWs:
        def __init__(self, messages):
            self.inbox = list(messages)
            self.sent = []

        async def accept(self):
            pass

        async def send_text(self, text):
            self.sent.append(json.loads(text))

        async def receive_text(self):
            if self.inbox:
                return self.inbox.pop(0)
            raise app.WebSocketDisconnect()

    def setUp(self):
        self.saved = app.state.master

    def tearDown(self):
        app.state.master = self.saved

    async def _send(self, *messages):
        ws = self.FakeWs([json.dumps(m) for m in messages])
        await app.dashboard_ws(ws)
        return ws

    async def test_sets_and_clamps(self):
        await self._send({"type": "set_master", "level": 0.4})
        self.assertAlmostEqual(app.state.master, 0.4)
        await self._send({"type": "set_master", "level": 3})
        self.assertEqual(app.state.master, 1.0)
        await self._send({"type": "set_master", "level": -1})
        self.assertEqual(app.state.master, 0.0)

    async def test_bad_values_are_ignored(self):
        app.state.master = 0.7
        await self._send({"type": "set_master", "level": "x"}, {"type": "set_master", "level": float("nan")}, {"type": "set_master"})
        self.assertAlmostEqual(app.state.master, 0.7)

    async def test_snapshot_reports_level(self):
        app.state.master = 0.25
        self.assertEqual(app.get_full_snapshot()["master"], 0.25)


if __name__ == "__main__":
    unittest.main()
