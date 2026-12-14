"""Fast paths added for DMX-frame performance keep the old results exactly."""

from __future__ import annotations

import random
import unittest

import app


def reference_apply_manual_channels(updates, manual):
    """The original O(manual * frame) overlay, kept as the oracle."""
    if not manual:
        return updates
    for (universe, channel), value in manual.items():
        global_ch = (universe - 1) * 512 + channel
        replaced = False
        for i, (ch, _old) in enumerate(updates):
            if ch == global_ch:
                updates[i] = (ch, value)
                replaced = True
        if not replaced:
            updates.append((global_ch, value))
    return updates


class ApplyManualChannelsEquivalenceTest(unittest.TestCase):
    def test_matches_reference_on_random_frames(self) -> None:
        rng = random.Random(1234)
        for _ in range(300):
            frame = [
                (rng.randint(1, 80), rng.randint(0, 255))
                for _ in range(rng.randint(0, 40))
            ]  # duplicates on purpose
            manual = {
                (rng.randint(1, 2), rng.randint(1, 60)): rng.randint(0, 255)
                for _ in range(rng.randint(0, 30))
            }
            expected = reference_apply_manual_channels(list(frame), dict(manual))
            got = list(frame)
            result = app.apply_manual_channels(got, dict(manual))
            self.assertIs(result, got)  # still in place
            self.assertEqual(result, expected)


class HeldFastPathTest(unittest.TestCase):
    def test_no_holds_short_circuits(self) -> None:
        detector = app.QlcEditDetector()
        self.assertFalse(detector.has_holds())
        detector._holds[1] = {}
        self.assertFalse(detector.has_holds())
        detector._holds[1][5] = (200, 0.0)
        self.assertTrue(detector.has_holds())


if __name__ == "__main__":
    unittest.main()
