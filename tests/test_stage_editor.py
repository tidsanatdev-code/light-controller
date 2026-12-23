"""Stage editor data: light rotation, landing point, lock, and their mapping."""

from __future__ import annotations

import copy
import unittest

import aim
import app


TRUSSES = [
    {"id": "back", "label": "Back", "y": 0.1, "depth_m": 0.8},
    {"id": "foh", "label": "FOH", "y": 0.5, "depth_m": 9.0},
]
CFG = aim.normalize_config({"hall": {"enabled": True}})


def light(**overrides):
    fixture = {
        "id": "fx",
        "label": "Light",
        "universe": 1,
        "start_addr": 1,
        "mode": "MOVING",
        "truss_id": "back",
        "x": 0.3,
        "audio_sync": True,
    }
    fixture.update(overrides)
    return fixture


class NormalizeTests(unittest.TestCase):
    def test_keeps_rotation_land_and_lock(self):
        out = app.normalize_fixtures(
            [light(rotation_deg=370, land={"u": 0.4, "v": 1.3}, locked=True)], TRUSSES
        )[0]
        self.assertAlmostEqual(out["rotation_deg"], 10.0)
        self.assertEqual(out["land"], {"u": 0.4, "v": 1.3})
        self.assertIs(out["locked"], True)

    def test_drops_bad_values(self):
        out = app.normalize_fixtures(
            [light(rotation_deg="x", land={"u": "a", "v": 1}, locked="yes")], TRUSSES
        )[0]
        self.assertNotIn("rotation_deg", out)
        self.assertNotIn("land", out)
        self.assertNotIn("locked", out)

    def test_land_is_clamped_to_plan_limits(self):
        out = app.normalize_land({"u": 99, "v": -3})
        self.assertEqual(out, {"u": aim.PLAN_U_MAX, "v": 0.0})

    def test_old_fixture_has_no_new_keys(self):
        out = app.normalize_fixtures([light()], TRUSSES)[0]
        for key in ("rotation_deg", "land", "locked"):
            self.assertNotIn(key, out)


class RotationMathTests(unittest.TestCase):
    def test_wrap(self):
        self.assertEqual(aim.wrap_deg(190), -170)
        self.assertEqual(aim.wrap_deg(-190), 170)
        self.assertEqual(aim.wrap_deg(180), 180)

    def test_zero_rotation_matches_old_math(self):
        fx = light()
        head = aim.plan_position(fx, TRUSSES, CFG)
        plain = aim.aim_bytes_raw(head, (0.7, 0.8), aim.normalize_calibration({}), CFG, 4.5)
        turned = aim.aim_bytes_raw(head, (0.7, 0.8), aim.fixture_calibration(light(rotation_deg=0)), CFG, 4.5)
        self.assertEqual(plain, turned)

    def test_rotation_shifts_pan_by_its_angle(self):
        head = aim.plan_position(light(), TRUSSES, CFG)
        base = aim.aim_bytes_raw(head, (0.7, 0.8), aim.fixture_calibration(light()), CFG, 4.5)
        turned = aim.aim_bytes_raw(head, (0.7, 0.8), aim.fixture_calibration(light(rotation_deg=30)), CFG, 4.5)
        self.assertAlmostEqual(base[0] - turned[0], 30 / (540 / 255), places=6)
        self.assertAlmostEqual(base[1], turned[1], places=6)

    def test_rotated_head_round_trips(self):
        for rotation in (-135, -40, 0, 75, 180):
            fx = light(rotation_deg=rotation)
            cal = aim.fixture_calibration(fx)
            head = aim.plan_position(fx, TRUSSES, CFG)
            pan, tilt = aim.aim_bytes(head, (0.55, 0.7), cal, CFG, 4.5, 0.0)
            hit = aim.forward_floor_point(head, 4.5, cal, CFG, pan, tilt)
            self.assertAlmostEqual(hit["u"], 0.55, places=3, msg=rotation)
            self.assertAlmostEqual(hit["v"], 0.7, places=3, msg=rotation)

    def test_fixture_rotation_wins_over_calibration(self):
        cal = aim.fixture_calibration(light(rotation_deg=45, aim={"rotation_deg": 10}))
        self.assertEqual(cal["rotation_deg"], 45)


class HomeTests(unittest.TestCase):
    _ATTRS = ("trusses", "aim_config", "mh_energy", "mh_bass", "bass", "mid")

    def setUp(self):
        self._saved = {name: copy.deepcopy(getattr(app.state, name)) for name in self._ATTRS}
        app.state.trusses = copy.deepcopy(TRUSSES)
        app.state.aim_config = CFG

    def tearDown(self):
        for name, value in self._saved.items():
            setattr(app.state, name, value)

    def test_no_land_no_home(self):
        self.assertIsNone(app.mover_home_bytes(light()))

    def test_home_puts_beam_on_land_point(self):
        fx = light(land={"u": 0.6, "v": 0.7}, rotation_deg=20)
        pan, tilt = app.mover_home_bytes(fx)
        head = aim.plan_position(fx, TRUSSES, CFG)
        hit = aim.forward_floor_point(head, 4.5, aim.fixture_calibration(fx), CFG, pan, tilt)
        self.assertAlmostEqual(hit["u"], 0.6, places=3)
        self.assertAlmostEqual(hit["v"], 0.7, places=3)

    def test_engine_moves_around_home(self):
        fx = light(land={"u": 0.6, "v": 0.7})
        home_pan, home_tilt = app.mover_home_bytes(fx)
        app.state.mh_energy = 0.0
        app.state.mh_bass = 0.0
        pans, tilts = [], []
        for step in range(40):
            values = app.current_look_values(fx, 0, step * 0.2)
            pans.append(values[5] * 255)
            tilts.append(values[6] * 255)
        # No energy: pan sits on home; tilt sways a little around it.
        for pan in pans:
            self.assertLessEqual(abs(pan - home_pan), 0.51)
        self.assertLessEqual(max(abs(t - home_tilt) for t in tilts), 0.35 * 52 + 0.51)


if __name__ == "__main__":
    unittest.main()
