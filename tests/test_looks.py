"""Built-in Looks: storage format, fade math, and the engine's ws handling."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
import looks


class NormalizeTests(unittest.TestCase):
    def test_bad_entries_dropped_and_values_clamped(self):
        raw = [
            {"name": "  Warm   wash ", "fade_ms": 99999999, "channels": {"1": 300, "x": 5, "9999": 1, "2": -4}},
            {"name": ""},
            "junk",
            {"name": "warm WASH", "channels": {"3": 1}},  # duplicate name
        ]
        out = looks.normalize_looks(raw)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["name"], "Warm wash")
        self.assertEqual(out[0]["fade_ms"], looks.MAX_FADE_MS)
        self.assertEqual(out[0]["channels"], {1: 255, 2: 0})

    def test_json_round_trip(self):
        data = looks.to_json([{"name": "A", "fade_ms": 500, "channels": {10: 1, 2: 3}}])
        self.assertEqual(list(data[0]["channels"]), ["2", "10"])
        self.assertEqual(looks.normalize_looks(json.loads(json.dumps(data)))[0]["channels"], {2: 3, 10: 1})


class CaptureTests(unittest.TestCase):
    def test_desk_only(self):
        self.assertEqual(looks.capture("desk", {5: 10}, {1: 200, 5: 9}, {1, 5}), {5: 10})

    def test_output_takes_patched_channels_and_desk_wins(self):
        got = looks.capture("output", {5: 10, 700: 4}, {1: 200, 5: 9, 3: 77}, {1, 2, 5})
        self.assertEqual(got, {1: 200, 2: 0, 5: 10, 700: 4})


class PlayerTests(unittest.TestCase):
    def test_fades_from_current_values_and_releases_at_end(self):
        player = looks.LookPlayer()
        look = {"name": "L", "fade_ms": 1000, "channels": {1: 200, 2: 0}}
        # ch1 is on the desk at 100; ch2 only on the output at 50; ch9 is a desk
        # override the Look does not hold.
        player.go(look, {1: 100, 9: 30}, {2: 50}, now=10.0)
        values, release = player.step(10.5)
        self.assertEqual(values, {1: 150, 2: 25})
        self.assertEqual(release, set())
        values, release = player.step(11.2)
        self.assertEqual(values, {1: 200, 2: 0})
        self.assertEqual(release, {9})
        self.assertFalse(player.fading)
        self.assertEqual(player.step(12.0), ({}, set()))
        self.assertEqual(player.status(12.0)["name"], "L")

    def test_zero_fade_snaps(self):
        player = looks.LookPlayer()
        player.go({"name": "L", "fade_ms": 0, "channels": {1: 9}}, {}, {}, now=0.0)
        self.assertEqual(player.step(0.0), ({1: 9}, set()))

    def test_desk_touch_wins_the_channel(self):
        player = looks.LookPlayer()
        player.go({"name": "L", "fade_ms": 1000, "channels": {1: 200, 2: 200}}, {3: 1}, {}, now=0.0)
        player.touch([1, 3])
        values, release = player.step(2.0)
        self.assertEqual(values, {2: 200})
        self.assertEqual(release, set())


class EngineLookTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(app, "LOOKS_FILE", Path(self.tmp.name) / "looks.json"),
            mock.patch.object(app.state, "looks", []),
            mock.patch.object(app.state, "look_player", looks.LookPlayer()),
            mock.patch.object(app.state, "manual_channels", {}),
            mock.patch.object(app.state, "channels", {}),
            mock.patch.object(app.state, "show_channels", {}),
            mock.patch.object(app.state, "audio_enabled", False),
            mock.patch.object(app.state, "fixtures", [
                {"id": "p", "label": "Par", "universe": 1, "start_addr": 1, "mode": "RGB",
                 "truss_id": "t", "x": 0.5, "y": 0.1, "audio_sync": True},
            ]),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def run_msg(self, mtype, **msg):
        async def go():
            with mock.patch.object(app.qlc, "set_channels", mock.AsyncMock(return_value=True)):
                return await app.handle_look_message(mtype, {"type": mtype, **msg})
        return asyncio.run(go())

    def test_save_from_output_persists_and_recall_fades(self):
        app.state.channels.update({1: 255, 2: 128, 3: 0})
        result = self.run_msg("save_look", name="Red", fade_ms=500)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["count"], 3)
        disk = json.loads(app.LOOKS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(disk[0]["channels"], {"1": 255, "2": 128, "3": 0})

        app.state.channels.update({1: 0, 2: 0})
        with mock.patch("time.monotonic", return_value=100.0):
            self.assertTrue(self.run_msg("go_look", name="red")["ok"])
        app.step_look_fade(100.25)
        self.assertEqual(app.state.manual_channels[(1, 1)], 128)
        app.step_look_fade(101.0)
        self.assertEqual(app.state.manual_channels, {(1, 1): 255, (1, 2): 128, (1, 3): 0})

    def test_save_and_recall_ignore_the_grand_master_and_flash(self):
        # The output was sent at master 50 % (and ch3 flashed white); the
        # show itself had 200 / 100 / 0. The Look keeps the show values, so
        # recalling it at 50 % does not dim it twice.
        app.state.channels.update({1: 100, 2: 50, 3: 255})
        app.state.show_channels.update({1: 200, 2: 100, 3: 0})
        self.assertTrue(self.run_msg("save_look", name="Warm")["ok"])
        self.assertEqual(app.state.looks[0]["channels"], {1: 200, 2: 100, 3: 0})
        # A fade starts from the show value too, not the dimmed one.
        with mock.patch("time.monotonic", return_value=50.0):
            self.run_msg("go_look", name="Warm", fade_ms=1000)
        app.step_look_fade(50.0)
        self.assertEqual(app.state.manual_channels[(1, 1)], 200)

    def test_desk_source_needs_faders(self):
        result = self.run_msg("save_look", name="Empty", source="desk")
        self.assertFalse(result["ok"])
        app.state.manual_channels[(2, 5)] = 40
        result = self.run_msg("save_look", name="Desk", source="desk")
        self.assertEqual(result["count"], 1)
        self.assertEqual(app.state.looks[0]["channels"], {517: 40})

    def test_update_rename_move_delete_release(self):
        app.state.channels.update({1: 1})
        self.run_msg("save_look", name="A")
        self.run_msg("save_look", name="B")
        self.assertTrue(self.run_msg("update_look", name="A", fade_ms=2500, new_name="Intro")["ok"])
        self.assertEqual(app.state.looks[0]["fade_ms"], 2500)
        self.assertFalse(self.run_msg("update_look", name="Intro", new_name="b")["ok"])
        self.run_msg("move_look", name="B", step=-1)
        self.assertEqual([l["name"] for l in app.state.looks], ["B", "Intro"])
        self.assertFalse(self.run_msg("go_look", name="nope")["ok"])
        self.run_msg("delete_look", name="B")
        self.assertEqual([l["name"] for l in app.state.looks], ["Intro"])
        app.state.manual_channels[(1, 4)] = 99
        self.assertTrue(self.run_msg("release_look")["ok"])
        self.assertEqual(app.state.manual_channels, {})

    def test_unreadable_looks_file_is_kept(self):
        app.LOOKS_FILE.write_text("[{", encoding="utf-8")
        with mock.patch("builtins.print"):
            self.assertEqual(app.load_looks_from_disk(), [])
        kept = list(Path(self.tmp.name).glob("looks.json.unreadable-*"))
        self.assertEqual(len(kept), 1)


if __name__ == "__main__":
    unittest.main()
