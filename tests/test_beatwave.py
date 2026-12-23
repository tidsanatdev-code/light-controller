"""Beat wave: light order on the wave, the delayed kick, and chaser ripples."""

from __future__ import annotations

import unittest
from unittest import mock

import app
import beatwave
import chasers

TRUSSES = [
    {"id": "back", "depth_m": 0.8}, {"id": "mid", "depth_m": 2.6},
    {"id": "foh1", "depth_m": 10.5}, {"id": "foh2", "depth_m": 7.5},
]


def fx(fid, x, truss="back", addr=1):
    return {"id": fid, "label": fid, "universe": 1, "start_addr": addr, "mode": "RGB",
            "truss_id": truss, "x": x, "y": 0.1, "audio_sync": True}


class PositionTests(unittest.TestCase):
    def setUp(self):
        self.row = [fx("a", 0.1), fx("b", 0.3), fx("c", 0.5), fx("d", 0.7), fx("e", 0.9)]

    def test_centre_out_starts_in_the_middle_and_mirrors(self):
        p = beatwave.positions(self.row, TRUSSES, "out")
        self.assertEqual(p["c"], 0.0)
        self.assertAlmostEqual(p["b"], p["d"])
        self.assertAlmostEqual(p["a"], 1.0)
        self.assertAlmostEqual(p["e"], 1.0)
        inward = beatwave.positions(self.row, TRUSSES, "in")
        self.assertEqual((inward["a"], inward["c"]), (0.0, 1.0))

    def test_left_right(self):
        ltr = beatwave.positions(self.row, TRUSSES, "ltr")
        self.assertEqual([ltr[k] for k in "abcde"], [0.0, 0.25, 0.5, 0.75, 1.0])
        rtl = beatwave.positions(self.row, TRUSSES, "rtl")
        self.assertEqual(rtl["e"], 0.0)
        self.assertEqual(rtl["a"], 1.0)

    def test_top_down_goes_bar_by_bar_by_depth(self):
        rig = [fx("b1", 0.2, "back"), fx("b2", 0.8, "back"), fx("m", 0.5, "mid"),
               fx("f2", 0.5, "foh2"), fx("f1", 0.5, "foh1")]
        down = beatwave.positions(rig, TRUSSES, "down")
        self.assertEqual([down[k] for k in ("b1", "b2", "m", "f2", "f1")], [0.0, 0.0, 0.3333, 0.6667, 1.0])
        up = beatwave.positions(rig, TRUSSES, "up")
        self.assertEqual((up["f1"], up["b1"]), (0.0, 1.0))

    def test_off_and_bad_values(self):
        self.assertEqual(beatwave.positions(self.row, TRUSSES, "off"), {})
        self.assertEqual(beatwave.clean_mode("SIDEWAYS"), "off")
        self.assertEqual(beatwave.clamp_ms(99999), beatwave.MAX_MS)
        self.assertEqual(beatwave.clamp_ms("x"), beatwave.DEFAULT_MS)


class HistoryTests(unittest.TestCase):
    def test_sample_interpolates_and_forgets(self):
        h = beatwave.History(keep_sec=1.0)
        h.push(0.0, 0.0, 1.0)
        h.push(0.1, 1.0, 0.0)
        self.assertEqual(h.sample(0.05, (9, 9)), (0.5, 0.5))
        self.assertEqual(h.sample(5.0, (9, 9)), (1.0, 0.0))
        h.push(3.0, 0.2, 0.2)
        self.assertEqual(h.sample(0.0, (9, 9)), (0.2, 0.2))  # old frames dropped


class KickWaveTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            mock.patch.object(app.state, "fixtures", [fx("l", 0.1, addr=1), fx("c", 0.5, addr=4), fx("r", 0.9, addr=7)]),
            mock.patch.object(app.state, "trusses", TRUSSES),
            mock.patch.object(app.state, "beat_wave", "out"),
            mock.patch.object(app.state, "beat_wave_ms", 200),
            mock.patch.object(app.state, "wave_history", beatwave.History()),
            mock.patch.object(app.state, "wave_key", None),
            mock.patch.object(app.state, "wave_delays", {}),
            mock.patch.object(app.state, "beat_clock", None),
            mock.patch.object(app.state, "tap", app.beatclock.TapTempo()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_centre_light_hits_first_then_the_ends(self):
        app.refresh_wave_delays()
        self.assertEqual(app.state.wave_delays, {"l": 0.2, "c": 0.0, "r": 0.2})
        # A kick at t=1.0: beat 1 there, 0 before.
        for t, beat in ((0.8, 0.0), (0.98, 0.0), (1.0, 1.0), (1.1, 0.5), (1.2, 0.25)):
            app.state.wave_history.push(t, beat, 0.0)
        app.state.beat, app.state.bass, app.state.frame_now = 0.25, 0.0, 1.2
        centre = app.wave_beat_bass(app.state.fixtures[1])
        left = app.wave_beat_bass(app.state.fixtures[0])
        self.assertEqual(centre, (0.25, 0.0))  # now
        self.assertEqual(left, (1.0, 0.0))  # 200 ms ago: the kick itself

    def test_off_uses_the_shared_beat(self):
        app.state.beat_wave = "off"
        app.state.beat, app.state.bass = 0.7, 0.3
        self.assertEqual(app.wave_beat_bass(app.state.fixtures[0]), (0.7, 0.3))

    def test_locked_clock_is_read_exactly_with_the_peak_held(self):
        app.refresh_wave_delays()
        # Beats every 0.5 s on 0.0, 0.5, 1.0 ...; strength 1, fast release.
        app.state.beat_clock = (0.0, 0.5, 1.0, 0.05, "linear", None)
        offset = app.beat_clock_offset()
        # The end light's beat is 200 ms late: at grid + offset + 0.21 it is
        # within a frame of its peak, so it shows full.
        app.state.frame_now = 1.0 + offset + 0.21
        beat, _bass = app.wave_beat_bass(app.state.fixtures[0])
        self.assertAlmostEqual(beat, 1.0, places=3)

    def test_look_values_use_the_delayed_beat(self):
        app.refresh_wave_delays()
        with mock.patch.object(app, "wave_beat_bass", return_value=(1.0, 0.0)) as wave:
            app.current_look_values(app.state.fixtures[0], 0, 0.0)
        wave.assert_called_once()


class ChaserWaveTests(unittest.TestCase):
    def test_colour_change_ripples_out_from_the_middle(self):
        lights = [fx("l", 0.1, addr=1), fx("c", 0.5, addr=4), fx("r", 0.9, addr=7)]
        steps = chasers.make_steps(lights, "colours", [(255, 0, 0), (0, 0, 255)])
        chaser = {"name": "W", "beats": 1.0, "fade": 0, "order": "loop", "sync": "bpm", "bpm": 60.0,
                  "wave": "out", "wave_ms": 400, "steps": steps}
        p = chasers.ChaserPlayer()
        p.go(chaser, {}, 0.0)
        places = beatwave.positions(lights, TRUSSES, "out")
        p.wave_map = {ch: places[f["id"]] for f in lights for ch in range(f["start_addr"], f["start_addr"] + 3)}
        p.frame(0.0)
        # Step 2 (blue) starts at t=1: the centre turns blue first, the ends 400 ms later.
        v = p.frame(1.2)
        self.assertEqual((v[4], v[6]), (0, 255))  # centre blue
        self.assertEqual((v[1], v[3]), (255, 0))  # left still red
        v = p.frame(1.45)
        self.assertEqual((v[1], v[3], v[7], v[9]), (0, 255, 0, 255))

    def test_engine_builds_the_wave_map_from_the_patch(self):
        with mock.patch.object(app.state, "fixtures", [fx("l", 0.1, addr=1), fx("r", 0.9, addr=4)]), \
                mock.patch.object(app.state, "trusses", TRUSSES):
            chaser = {"wave": "ltr", "steps": [{"label": "", "channels": {1: 1, 2: 1, 4: 1}}]}
            self.assertEqual(app.chaser_wave_map(chaser), {1: 0.0, 2: 0.0, 4: 1.0})
            chaser["wave"] = "off"
            self.assertEqual(app.chaser_wave_map(chaser), {})

    def test_settings_round_trip(self):
        out = chasers.normalize_chasers([{"name": "A", "wave": "down", "wave_ms": 5}])[0]
        self.assertEqual((out["wave"], out["wave_ms"]), ("down", beatwave.MIN_MS))
        self.assertEqual(chasers.to_json([out])[0]["wave"], "down")


if __name__ == "__main__":
    unittest.main()


class TestWaveButtonTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            mock.patch.object(app.state, "fixtures", [fx("l", 0.1, addr=1), fx("c", 0.5, addr=4), fx("r", 0.9, addr=7)]),
            mock.patch.object(app.state, "trusses", TRUSSES),
            mock.patch.object(app.state, "test_wave", beatwave.TestWave()),
            mock.patch.object(app.state, "test_wave_lit", set()),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()

    def test_centre_out_lights_middle_first_then_ends_then_releases(self):
        self.assertEqual(app.start_test_wave("out", 400, 10.0), 3)
        frame = dict(app.test_wave_frame([], 10.05))
        self.assertEqual(frame, {4: 255, 5: 255, 6: 255})  # only the centre (RGB)
        frame = dict(app.test_wave_frame([], 10.45))
        self.assertEqual((frame[1], frame[7]), (255, 255))  # ends reached at 400 ms
        self.assertLess(frame[4], 255)  # centre already fading
        frame = dict(app.test_wave_frame([], 12.0))  # done: everything back to 0
        self.assertEqual(frame, {ch: 0 for ch in range(1, 10)})
        self.assertEqual(app.test_wave_frame([], 12.1), [])

    def test_off_still_flashes_everything_at_once_and_engine_values_stay_if_higher(self):
        app.start_test_wave("off", 400, 0.0)
        frame = dict(app.test_wave_frame([(1, 100)], 0.01))
        self.assertEqual(set(frame), set(range(1, 10)))
        self.assertTrue(all(v == 255 for v in frame.values()))
