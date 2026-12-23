"""Built-in Chasers: storage, the quick maker, step timing, and the engine's ws handling."""

from __future__ import annotations

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import app
import chasers
import looks


def rgb(fid, x, addr, truss="t", mode="RGB", universe=1):
    return {"id": fid, "label": fid.upper(), "universe": universe, "start_addr": addr,
            "mode": mode, "truss_id": truss, "x": x, "y": 0.1, "audio_sync": True}


class NormalizeTests(unittest.TestCase):
    def test_settings_are_clamped(self):
        out = chasers.normalize_chasers([
            {"name": " Run ", "beats": 3, "fade": 250, "order": "weird", "sync": "x", "bpm": 9999,
             "steps": [{"label": "a", "channels": {"1": 300}}, {"channels": {}}, "junk"]},
            {"name": "run"},  # duplicate
            {"name": ""},
        ])
        self.assertEqual(len(out), 1)
        c = out[0]
        self.assertEqual((c["name"], c["beats"], c["fade"], c["order"], c["sync"], c["bpm"]),
                         ("Run", 4.0, 100, "loop", "music", chasers.MAX_BPM))
        self.assertEqual(c["steps"], [{"label": "a", "channels": {1: 255}}])

    def test_json_round_trip(self):
        data = chasers.to_json(chasers.normalize_chasers([
            {"name": "A", "steps": [{"label": "s", "channels": {"10": 1, "2": 3}}]}]))
        self.assertEqual(list(data[0]["steps"][0]["channels"]), ["2", "10"])
        again = chasers.normalize_chasers(json.loads(json.dumps(data)))
        self.assertEqual(again[0]["steps"][0]["channels"], {2: 3, 10: 1})

    def test_unique_name(self):
        lst = [{"name": "Chase"}, {"name": "Chase 2"}]
        self.assertEqual(chasers.unique_name(lst, "chase"), "chase 3")
        self.assertEqual(chasers.unique_name(lst, "Fill"), "Fill")

    def test_parse_colour(self):
        self.assertEqual(chasers.parse_colour("#ff8000"), (255, 128, 0))
        self.assertEqual(chasers.parse_colour("f00"), (255, 0, 0))
        self.assertEqual(chasers.parse_colour([1, 2, 300]), (1, 2, 255))
        self.assertIsNone(chasers.parse_colour("nope"))


class MakerTests(unittest.TestCase):
    def setUp(self):
        self.fx = [rgb("c", 0.5, 7), rgb("a", 0.1, 1), rgb("b", 0.3, 4)]

    def lit(self, step):
        """Labels of fixtures with any colour channel up."""
        on = []
        for fx in sorted(self.fx, key=lambda f: f["x"]):
            base = fx["start_addr"]
            if any(step["channels"].get(base + i, 0) for i in range(3)):
                on.append(fx["id"])
        return on

    def test_chase_goes_left_to_right_one_at_a_time(self):
        steps = chasers.make_steps(self.fx, "chase", [(255, 0, 0)])
        self.assertEqual([self.lit(s) for s in steps], [["a"], ["b"], ["c"]])
        # Every step sets every light (off ones to 0), so steps never mix.
        self.assertEqual(set(steps[0]["channels"]), set(range(1, 10)))
        self.assertEqual(steps[0]["channels"][1], 255)

    def test_right_to_left_and_centre_out(self):
        rtl = chasers.make_steps(self.fx, "chase", [(255, 0, 0)], "rtl")
        self.assertEqual([self.lit(s) for s in rtl], [["c"], ["b"], ["a"]])
        out = chasers.make_steps(self.fx, "chase", [(255, 0, 0)], "out")
        self.assertEqual([self.lit(s) for s in out], [["b"], ["a", "c"]])

    def test_patterns_step_counts(self):
        two = [(255, 0, 0), (0, 0, 255)]
        self.assertEqual(len(chasers.make_steps(self.fx, "chase", two)), 6)
        self.assertEqual(len(chasers.make_steps(self.fx, "fill", two)), 8)
        self.assertEqual(len(chasers.make_steps(self.fx, "alternate", two)), 4)
        self.assertEqual(len(chasers.make_steps(self.fx, "colours", two)), 2)
        self.assertEqual(len(chasers.make_steps(self.fx, "rotate", two)), 2)
        rnd = chasers.make_steps(self.fx, "random", [(255, 0, 0)])
        lit = [self.lit(s) for s in rnd]
        self.assertTrue(all(len(x) == 1 for x in lit))
        self.assertTrue(all(lit[i] != lit[i + 1] for i in range(len(lit) - 1)))

    def test_dimmer_only_and_r20_holds(self):
        steps = chasers.make_steps([rgb("d", 0.5, 20, mode="DIMMER")], "colours", [(0, 0, 200)])
        self.assertEqual(steps[0]["channels"], {20: 200})
        par = rgb("p", 0.5, 1, mode="DRGBW")
        on = chasers.fixture_state(par, (255, 255, 255))
        self.assertEqual(on, {1: 255, 2: 255, 3: 255, 4: 255, 5: 255})
        self.assertEqual(chasers.fixture_state(par, None), {1: 0, 2: 0, 3: 0, 4: 0, 5: 0})

    def test_moving_head_pan_tilt_untouched(self):
        head = rgb("m", 0.5, 1, mode="MOVING")
        self.assertNotIn(1, chasers.fixture_state(head, (255, 0, 0)))
        self.assertNotIn(2, chasers.fixture_state(head, (255, 0, 0)))


def three_step(order="loop", fade=0, beats=1.0, sync="bpm", bpm=60.0):
    return {"name": "T", "beats": beats, "fade": fade, "order": order, "sync": sync, "bpm": bpm,
            "steps": [{"label": str(i), "channels": {1: v}} for i, v in enumerate((10, 20, 30))]}


class PlayerTests(unittest.TestCase):
    def run_frames(self, player, times, **kw):
        return [player.frame(t, **kw).get(1) for t in times]

    def test_bpm_steps_once_per_beat(self):
        p = chasers.ChaserPlayer()
        p.go(three_step(), {}, 0.0)
        # 60 BPM, 1 beat per step: a step per second, looping.
        got = self.run_frames(p, [0.0, 0.5, 1.01, 2.01, 3.01, 4.01])
        self.assertEqual(got, [10, 10, 20, 30, 10, 20])

    def test_bounce_and_once(self):
        p = chasers.ChaserPlayer()
        p.go(three_step("bounce"), {}, 0.0)
        self.assertEqual(self.run_frames(p, [0.0, 1.01, 2.01, 3.01, 4.01, 5.01]), [10, 20, 30, 20, 10, 20])
        p.go(three_step("once"), {}, 0.0)
        self.assertEqual(self.run_frames(p, [0.0, 1.01, 2.01, 3.01, 9.0]), [10, 20, 30, 30, 30])

    def test_random_never_repeats_a_step(self):
        p = chasers.ChaserPlayer()
        p.go(three_step("random"), {}, 0.0)
        got = self.run_frames(p, [0.0] + [i + 0.5 for i in range(40)])[1:]
        self.assertTrue(all(a != b for a, b in zip(got, got[1:])))

    def test_fade_crossfades_from_previous_step(self):
        p = chasers.ChaserPlayer()
        p.go(three_step(fade=50), {1: 0}, 0.0)
        # Step 1 fades in from the output (0) over the first half second.
        self.assertEqual(self.run_frames(p, [0.0, 0.25, 0.5, 0.75]), [0, 5, 10, 10])
        # Step 2 crossfades 10 -> 20.
        self.assertEqual(self.run_frames(p, [1.0, 1.25, 1.6]), [10, 15, 20])

    def test_follows_music_clock_and_pulls_onto_the_beat(self):
        p = chasers.ChaserPlayer()
        p.go(three_step(sync="music", bpm=200), {}, 0.0)
        # Clock: beats every 0.5 s at t = 0.1, 0.6, 1.1 ... (120 BPM).
        clock = (0.1, 0.5, 1.0, 0.1, "linear", None)
        t = 0.3
        p.frame(t, clock=clock)
        self.assertEqual(p.source, "music")
        self.assertEqual(p.bpm, 120.0)
        # Started on the beat that passed (0.1), so step 2 starts at 0.6.
        self.assertEqual(p.frame(0.58, clock=clock)[1], 10)
        self.assertEqual(p.frame(0.62, clock=clock)[1], 20)
        # Without a clock it falls back to its own BPM.
        p.frame(0.7)
        self.assertEqual(p.source, "bpm")
        self.assertEqual(p.bpm, 200.0)

    def test_phase_error_is_pulled_in(self):
        p = chasers.ChaserPlayer()
        p.go(three_step(sync="music"), {}, 0.0)
        clock = (0.0, 0.5, 1.0, 0.1, "linear", None)
        p.frame(0.0, clock=clock)
        p.pos += 0.2  # knock it off the grid
        for i in range(1, 200):
            p.frame(i / 45.0, clock=clock)
        beat = (199 / 45.0) / 0.5
        err = (beat - p.pos) - round(beat - p.pos)
        self.assertLess(abs(err), 0.01)


class EngineChaserTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [
            mock.patch.object(app, "CHASERS_FILE", Path(self.tmp.name) / "chasers.json"),
            mock.patch.object(app.state, "chasers", []),
            mock.patch.object(app.state, "chaser_player", chasers.ChaserPlayer()),
            mock.patch.object(app.state, "looks", []),
            mock.patch.object(app.state, "look_player", looks.LookPlayer()),
            mock.patch.object(app.state, "manual_channels", {}),
            mock.patch.object(app.state, "channels", {}),
            mock.patch.object(app.state, "show_channels", {}),
            mock.patch.object(app.state, "audio_enabled", False),
            mock.patch.object(app.state, "fixtures", [rgb("a", 0.2, 1, truss="front"), rgb("b", 0.8, 4, truss="back")]),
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
                return await app.handle_chaser_message(mtype, {"type": mtype, **msg})
        return asyncio.run(go())

    def test_make_go_frame_and_stop_releases(self):
        result = self.run_msg("make_chaser", pattern="chase", colours=["#ff0000"], go=True, sync="bpm", bpm=60)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["name"], result["steps"]), ("Chase", 2))
        disk = json.loads(app.CHASERS_FILE.read_text(encoding="utf-8"))
        self.assertEqual(len(disk[0]["steps"]), 2)
        now = app.time.monotonic()
        frame = dict(app.chaser_frame([], now))
        self.assertEqual(frame[1], 255)
        self.assertEqual(frame[4], 0)
        # Desk still wins over the chaser.
        app.state.manual_channels[(1, 1)] = 7
        updates = app.chaser_frame([], now + 0.01)
        app.apply_manual_channels(updates, app.state.manual_channels)
        self.assertEqual(dict(updates)[1], 7)
        self.assertTrue(self.run_msg("stop_chaser")["ok"])
        released = dict(app.chaser_frame([], now + 0.02))
        self.assertEqual(released, {ch: 0 for ch in range(1, 7)})
        self.assertEqual(app.chaser_frame([], now + 0.03), [])

    def test_make_by_bar_and_bad_input(self):
        self.assertTrue(self.run_msg("make_chaser", trusses=["back"], pattern="colours", colours=["00f", "f00"])["ok"])
        chaser = app.state.chasers[0]
        self.assertEqual(set(chaser["steps"][0]["channels"]), {4, 5, 6})
        self.assertFalse(self.run_msg("make_chaser", fixtures=["nope"])["ok"])
        self.assertFalse(self.run_msg("go_chaser", name="nope")["ok"])

    def test_steps_from_looks_and_capture_edit_and_delete(self):
        app.state.looks.append({"name": "Red", "fade_ms": 0, "channels": {1: 255}})
        self.assertTrue(self.run_msg("new_chaser", name="Mine")["ok"])
        self.assertFalse(self.run_msg("go_chaser", name="Mine")["ok"])  # no steps yet
        self.assertTrue(self.run_msg("add_chaser_step", name="Mine", look="red")["ok"])
        app.state.channels.update({4: 99})
        self.assertTrue(self.run_msg("add_chaser_step", name="Mine")["ok"])
        steps = app.state.chasers[0]["steps"]
        self.assertEqual([s["label"] for s in steps], ["Red", "Snapshot"])
        self.assertEqual(steps[1]["channels"][4], 99)
        self.assertTrue(self.run_msg("move_chaser_step", name="Mine", index=1, step=-1)["ok"])
        self.assertEqual([s["label"] for s in steps], ["Snapshot", "Red"])
        self.assertTrue(self.run_msg("update_chaser", name="Mine", beats=0.5, fade=30, order="bounce", new_name="Intro")["ok"])
        c = app.state.chasers[0]
        self.assertEqual((c["name"], c["beats"], c["fade"], c["order"]), ("Intro", 0.5, 30, "bounce"))
        self.assertTrue(self.run_msg("delete_chaser_step", name="Intro", index=0)["ok"])
        self.assertFalse(self.run_msg("delete_chaser_step", name="Intro", index=5)["ok"])
        self.assertTrue(self.run_msg("go_chaser", name="Intro")["ok"])
        self.assertTrue(self.run_msg("delete_chaser", name="Intro")["ok"])
        self.assertIsNone(app.state.chaser_player.chaser)
        self.assertEqual(app.state.chasers, [])

    def test_chaser_releases_a_look_and_a_look_stops_the_chaser(self):
        app.state.looks.append({"name": "L", "fade_ms": 0, "channels": {1: 50}})
        app.state.look_player.name = "L"
        app.state.manual_channels[(1, 1)] = 50
        self.run_msg("make_chaser", pattern="chase", go=True)
        self.assertEqual(app.state.manual_channels, {})
        self.assertIsNone(app.state.look_player.name)

        async def go_look():
            with mock.patch.object(app.qlc, "set_channels", mock.AsyncMock(return_value=True)):
                return await app.handle_look_message("go_look", {"name": "L"})
        self.assertTrue(asyncio.run(go_look())["ok"])
        self.assertIsNone(app.state.chaser_player.chaser)

    def test_chaser_darkens_look_channels_it_does_not_use(self):
        # A Look lit ch1 (used by the chase) and ch20 (not used). Starting
        # the chase must not leave ch20 stuck at the Look's value.
        app.state.looks.append({"name": "L", "fade_ms": 0, "channels": {1: 50, 20: 180}})
        app.state.look_player.name = "L"
        app.state.manual_channels.update({(1, 1): 50, (1, 20): 180})
        app.state.channels.update({1: 50, 20: 180})
        sent = mock.AsyncMock(return_value=True)

        async def go():
            with mock.patch.object(app.qlc, "set_channels", sent):
                return await app.handle_chaser_message(
                    "make_chaser", {"type": "make_chaser", "pattern": "chase", "go": True, "fade": 100})
        self.assertTrue(asyncio.run(go())["ok"])
        sent.assert_awaited_once_with([(20, 0)])
        # ch1 fades from the Look's value instead of blinking to 0.
        self.assertEqual(app.state.chaser_player._from[1], 50)

    def test_snapshot_lists_chasers(self):
        self.run_msg("make_chaser", pattern="alternate", colours=["fff"])
        snap = app.get_full_snapshot()
        self.assertEqual(snap["chasers"][0]["name"], "Alternate")
        self.assertEqual(len(snap["chasers"][0]["steps"]), 2)
        self.assertNotIn("channels", snap["chasers"][0]["steps"][0])

    def test_unreadable_file_is_kept(self):
        app.CHASERS_FILE.write_text("[{", encoding="utf-8")
        with mock.patch("builtins.print"):
            self.assertEqual(app.load_chasers_from_disk(), [])
        self.assertEqual(len(list(Path(self.tmp.name).glob("chasers.json.unreadable-*"))), 1)


if __name__ == "__main__":
    unittest.main()
