"""Flash buttons: full white on held bars, holds expire, blackout clears."""

from __future__ import annotations

import unittest

import app


def fx(fid, truss, addr, mode="RGB"):
    return {"id": fid, "label": fid, "universe": 1, "start_addr": addr, "mode": mode,
            "truss_id": truss, "x": 0.5, "y": 0.1, "audio_sync": True}


class FlashTests(unittest.TestCase):
    def test_only_held_bars_flash(self):
        fixtures = [fx("a", "front", 1), fx("b", "back", 4)]
        out = dict(app.apply_flash([(1, 10), (4, 10)], fixtures, {"front"}))
        self.assertEqual([out[1], out[2], out[3]], [255, 255, 255])
        self.assertEqual(out[4], 10)
        everything = dict(app.apply_flash([], fixtures, {"*"}))
        self.assertEqual(everything[6], 255)
        self.assertEqual(app.apply_flash([(1, 3)], fixtures, set()), [(1, 3)])

    def test_holds_expire(self):
        flash = {"*": 10.0, "front": 12.0}
        self.assertEqual(app.active_flash_targets(flash, 11.0), {"front"})
        self.assertEqual(flash, {"front": 12.0})


    def test_release_zeroes_channels_nothing_else_drives(self):
        from unittest import mock
        fixtures = [fx("a", "front", 1), fx("b", "back", 4)]
        with mock.patch.object(app.state, "fixtures", fixtures), \
                mock.patch.object(app.state, "flash", {"front": 100.0}), \
                mock.patch.object(app.state, "flash_lit", set()):
            lit = dict(app.flash_frame([(2, 40)], 1.0))
            self.assertEqual(lit[1], 255)
            app.state.flash.clear()
            after = dict(app.flash_frame([(2, 40)], 2.0))
            # ch 2 is driven by the show (40); ch 1 and 3 were only the flash.
            self.assertEqual(after, {2: 40, 1: 0, 3: 0})
            self.assertEqual(app.flash_frame([], 3.0), [])


if __name__ == "__main__":
    unittest.main()
