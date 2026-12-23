"""Tap tempo: tempo from taps, re-sync, and the clock it hands the engine."""

from __future__ import annotations

import unittest
from unittest import mock

import app
import beatclock


class TapTempoTests(unittest.TestCase):
    def test_taps_set_tempo_and_phase(self):
        tap = beatclock.TapTempo()
        self.assertFalse(tap.active)
        tap.tap(0.0)
        self.assertFalse(tap.active)  # one tap is not a tempo
        for t in (0.5, 1.0, 1.52, 2.0):
            tap.tap(t)
        self.assertAlmostEqual(tap.bpm, 120.0, places=3)
        self.assertEqual(tap.anchor, 2.0)
        self.assertAlmostEqual(tap.next_beat(2.1), 2.5)

    def test_fumbled_tap_is_ignored(self):
        tap = beatclock.TapTempo()
        for t in (0.0, 0.5, 1.0, 1.15, 1.5, 2.0):  # 1.15 is a double tap
            tap.tap(t)
        self.assertAlmostEqual(tap.bpm, 120.0, delta=8.0)

    def test_single_tap_after_pause_resyncs_only(self):
        tap = beatclock.TapTempo()
        for t in (0.0, 0.5, 1.0):
            tap.tap(t)
        tap.tap(10.3)
        self.assertAlmostEqual(tap.bpm, 120.0)
        self.assertEqual(tap.anchor, 10.3)

    def test_out_of_range_and_clear(self):
        tap = beatclock.TapTempo()
        tap.tap(0.0)
        tap.tap(1.9)  # 31.6 BPM: too slow
        self.assertFalse(tap.active)
        self.assertFalse(tap.set_bpm(300.0, 0.0))
        self.assertTrue(tap.set_bpm(128.0, 5.0))
        self.assertTrue(tap.active)
        tap.clear()
        self.assertFalse(tap.active)


class EngineClockTests(unittest.TestCase):
    def test_tap_clock_replaces_the_detected_one(self):
        tap = beatclock.TapTempo()
        with mock.patch.object(app.state, "tap", tap), \
                mock.patch.object(app.state, "beat_clock", ("detected",)):
            self.assertEqual(app.active_beat_clock(), ("detected",))
            tap.set_bpm(120.0, 10.0)
            clock = app.active_beat_clock()
            self.assertEqual(clock[0], 10.0)
            self.assertAlmostEqual(clock[1], 0.5)
            # Full flash on the beat, decayed between beats.
            on = app.clock_beat_value(clock, 10.5, 0.0)
            mid = app.clock_beat_value(clock, 10.75, 0.0)
            self.assertGreater(on, 0.9)
            self.assertLess(mid, on)
            self.assertAlmostEqual(app.clock_next_show_time(clock, 10.6, 0.0), 11.0)


if __name__ == "__main__":
    unittest.main()
