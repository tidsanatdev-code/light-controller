"""All White overlay: latch state, pure math, transition frames, protocol.

Same style as test_manual_channels.py: stdlib unittest, fake QLC+ bridge with
a recorded send_raw, no real socket.
"""

from __future__ import annotations

import asyncio
import time
import unittest

import app


def fixture(**overrides):
    base = {
        "id": "fx_1",
        "label": "Head",
        "universe": 1,
        "start_addr": 1,
        "mode": "MOVING",
        "truss_id": "truss_1",
        "x": 0.5,
        "y": 0.12,
        "audio_sync": True,
    }
    base.update(overrides)
    return base


class ProbeBridge(app.QlcBridge):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []
        self.forced: list[bool] = []

        real_set = self.set_channels

        async def spy_set(updates, force=False, aim_channels=None):
            self.forced.append(bool(force))
            return await real_set(updates, force=force, aim_channels=aim_channels)

        self.set_channels = spy_set

    async def send_raw(self, message: str) -> bool:
        self.sent.append(message)
        return True


class AllWhiteOverlayTests(unittest.TestCase):
    def test_rgb_writes_r_g_b_at_255(self):
        fx = fixture(mode="RGB", start_addr=5)
        channels = app.all_white_channels_for_fixture(fx)
        self.assertEqual(channels, (5, 6, 7))

    def test_drgbw_writes_dimmer_and_colors(self):
        fx = fixture(mode="DRGBW", start_addr=8)
        channels = app.all_white_channels_for_fixture(fx)
        self.assertEqual(channels, (8, 9, 10, 11, 12))

    def test_moving_never_touches_pan_tilt(self):
        fx = fixture(mode="MOVING", start_addr=1)
        channels = app.all_white_channels_for_fixture(fx)
        self.assertEqual(channels, (3, 4, 5, 6, 7))
        self.assertNotIn(1, channels)
        self.assertNotIn(2, channels)

    def test_apply_all_white_overlay_values(self):
        fixtures = [
            fixture(mode="RGB", start_addr=5, universe=1),
            fixture(mode="MOVING", start_addr=1, universe=1),
        ]
        # U1: MOVING at addr 1 (channels 1..7) and RGB at addr 5 (channels
        # 5..7) overlap on 5..7; both must end white, pan/tilt (1,2) intact.
        updates = [(1, 100), (2, 140), (3, 10), (5, 1), (6, 2), (7, 3)]
        result = app.apply_all_white(updates, fixtures, {1})
        values = dict(result)
        self.assertEqual(values[1], 100)  # pan untouched
        self.assertEqual(values[2], 140)  # tilt untouched
        for ch in (3, 4, 5, 6, 7):
            self.assertEqual(values[ch], 255, ch)

    def test_other_universe_untouched(self):
        fixtures = [fixture(mode="DRGBW", start_addr=1, universe=1)]
        updates = [(600, 40), (601, 50)]
        result = app.apply_all_white(updates, fixtures, {1})
        values = dict(result)
        self.assertEqual(values[600], 40)
        self.assertEqual(values[601], 50)
        # No non-fixture channel from universe 1 appeared.
        self.assertEqual(
            sorted(ch for ch in values if ch <= 512),
            [1, 2, 3, 4, 5],
        )

    def test_empty_universes_is_identity(self):
        updates = [(1, 100)]
        self.assertIs(app.apply_all_white(updates, [fixture()], set()), updates)

    def test_white_beats_engine_manual_and_aim(self):
        fixtures = [fixture(mode="MOVING", start_addr=1, universe=1)]
        # Engine + manual + Aim-ish frame (pan/tilt/dimmer/colors).
        updates = [(1, 90), (2, 150), (3, 0), (4, 10), (5, 20), (6, 30), (7, 0)]
        app.state.manual_channels[(1, 4)] = 77
        try:
            updates = app.apply_manual_channels(updates, app.state.manual_channels)
            overlay = app.apply_all_white(updates, fixtures, {1})
            values = dict(overlay)
            self.assertEqual(values[1], 90)   # pan untouched
            self.assertEqual(values[2], 150)  # tilt untouched
            for ch in (3, 4, 5, 6, 7):
                self.assertEqual(values[ch], 255, ch)
        finally:
            app.state.manual_channels.pop((1, 4), None)

    def test_works_with_audio_disabled(self):
        # build_engine_updates returns [] with audio off; the overlay must
        # still produce the white channels from an empty frame.
        fixtures = [fixture(mode="DRGBW", start_addr=1, universe=1)]
        result = app.apply_all_white([], fixtures, {1})
        self.assertEqual(
            sorted(result),
            [(1, 255), (2, 255), (3, 255), (4, 255), (5, 255)],
        )


class AllWhiteTransitionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.bridge = ProbeBridge()
        self.real_qlc = app.qlc
        app.qlc = self.bridge
        app.state.white_universes = set()
        app.state.manual_channels.clear()
        self.real_fixtures = app.state.fixtures
        self.real_audio = app.state.audio_enabled

    async def asyncTearDown(self) -> None:
        app.qlc = self.real_qlc
        app.state.white_universes = set()
        app.state.manual_channels.clear()
        app.state.fixtures = self.real_fixtures
        app.state.audio_enabled = self.real_audio

    async def test_activation_sets_universes_and_force_sends_white(self):
        app.state.fixtures = [
            fixture(mode="MOVING", start_addr=1, universe=1),
            fixture(mode="RGB", start_addr=10, universe=2),
        ]
        await app.handle_all_white(True)
        self.assertEqual(app.state.white_universes, {1, 2})
        self.assertTrue(self.bridge.forced and all(self.bridge.forced))
        sent = {int(m.split("|")[1]): int(m.split("|")[2]) for m in self.bridge.sent}
        self.assertEqual(sent[3], 255)   # U1 dimmer
        self.assertNotIn(1, sent)        # pan never written
        self.assertNotIn(2, sent)        # tilt never written
        # U2 RGB at start 10 -> global channels 522..524.
        self.assertEqual(sent[522], 255)
        self.assertEqual(sent[523], 255)
        self.assertEqual(sent[524], 255)

    async def test_double_on_is_idempotent(self):
        app.state.fixtures = [fixture(mode="RGB", start_addr=1, universe=1)]
        await app.handle_all_white(True)
        count = len(self.bridge.sent)
        await app.handle_all_white(True)
        self.assertEqual(app.state.white_universes, {1})
        # Second activation sends the same forced frame; values unchanged.
        sent = {int(m.split("|")[1]) for m in self.bridge.sent[count:]}
        self.assertEqual(sent, {1, 2, 3})

    async def test_release_audio_off_zeroes_colors_restores_manual(self):
        app.state.audio_enabled = False
        app.state.fixtures = [fixture(mode="MOVING", start_addr=1, universe=1)]
        await app.handle_all_white(True)
        self.bridge.sent.clear()
        self.bridge.forced.clear()
        # A manual override on the dimmer must be restored, not zeroed.
        app.state.manual_channels[(1, 3)] = 120
        await app.handle_all_white(False)
        self.assertEqual(app.state.white_universes, set())
        sent = {int(m.split("|")[1]): int(m.split("|")[2]) for m in self.bridge.sent}
        self.assertEqual(sent[3], 120)  # manual restored
        self.assertEqual(sent[4], 0)    # R zeroed
        self.assertEqual(sent[5], 0)
        self.assertEqual(sent[6], 0)
        self.assertEqual(sent[7], 0)
        self.assertNotIn(1, sent)       # pan never zeroed
        self.assertNotIn(2, sent)       # tilt never zeroed
        self.assertTrue(self.bridge.forced and all(self.bridge.forced))
        self.assertFalse(app.state.audio_enabled)
        self.assertFalse(app.state.audio_paused_by_blackout)

    async def test_release_audio_on_sends_no_zeroes(self):
        app.state.audio_enabled = True
        app.state.fixtures = [fixture(mode="RGB", start_addr=1, universe=1)]
        await app.handle_all_white(True)
        self.bridge.sent.clear()
        await app.handle_all_white(False)
        self.assertEqual(app.state.white_universes, set())
        self.assertEqual(self.bridge.sent, [])
        self.assertTrue(app.state.audio_enabled)

    async def test_release_with_no_white_state_is_harmless(self):
        await app.handle_all_white(False)
        self.assertEqual(app.state.white_universes, set())

    async def test_blackout_universe_clears_only_that_universe(self):
        app.state.fixtures = [
            fixture(mode="RGB", start_addr=1, universe=1),
            fixture(mode="RGB", start_addr=1, universe=2),
        ]
        await app.handle_all_white(True)
        app.state.clear_white_universe(1)
        self.assertEqual(app.state.white_universes, {2})

    async def test_blackout_one_universe_keeps_the_other_desk(self):
        app.state.fixtures = [
            fixture(mode="RGB", start_addr=1, universe=1),
            fixture(mode="RGB", start_addr=1, universe=2),
        ]
        app.state.manual_channels.clear()
        app.state.manual_channels.update({(1, 1): 200, (2, 1): 150})
        broadcast = app.ui_hub.broadcast

        async def quiet(_payload):
            pass

        app.ui_hub.broadcast = quiet  # type: ignore[assignment]
        try:
            await app.blackout_universe(1)
        finally:
            app.ui_hub.broadcast = broadcast  # type: ignore[assignment]
            app.state.set_audio_enabled(False)
        # U2's fader is still on the Desk (and still driven); U1's is gone.
        self.assertEqual(app.state.manual_channels, {(2, 1): 150})
        app.state.manual_channels.clear()

    async def test_blackout_all_clears_everything(self):
        app.state.fixtures = [
            fixture(mode="RGB", start_addr=1, universe=1),
            fixture(mode="RGB", start_addr=1, universe=2),
        ]
        await app.handle_all_white(True)
        for universe in (1, 2):
            app.state.clear_white_universe(universe)
        self.assertEqual(app.state.white_universes, set())

    async def test_snapshot_and_telemetry_carry_all_white(self):
        app.state.fixtures = [fixture(mode="RGB", start_addr=1, universe=1)]
        self.assertEqual(app.get_full_snapshot()["all_white"], [])
        await app.handle_all_white(True)
        self.assertEqual(app.get_full_snapshot()["all_white"], [1])

        captured: list[dict] = []
        real_broadcast = app.ui_hub.broadcast

        async def capture(payload):
            captured.append(payload)

        app.ui_hub.broadcast = capture  # type: ignore[assignment]
        task = asyncio.create_task(app.telemetry_loop())
        try:
            await asyncio.sleep(0.15)
        finally:
            task.cancel()
            app.ui_hub.broadcast = real_broadcast  # type: ignore[assignment]
        self.assertTrue(captured)
        for payload in captured:
            self.assertEqual(payload["all_white"], [1])


if __name__ == "__main__":
    unittest.main()
