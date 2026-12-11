"""Pure tests for Aim geometry, smoothing, validation and layering."""

from __future__ import annotations

import math
import unittest

import aim
import app


DEFAULT_CFG = aim.normalize_config({})
DEFAULT_CAL = aim.normalize_calibration({})


def moving_fixture(**overrides):
    fixture = {
        "id": "fx_move",
        "label": "Move",
        "universe": 1,
        "start_addr": 1,
        "mode": "MOVING",
        "truss_id": "truss_1",
        "x": 0.5,
        "y": 0.12,
        "audio_sync": True,
    }
    fixture.update(overrides)
    return fixture


TRUSSES = [{"id": "truss_1", "label": "Back", "y": 0.12}]


class GeometryTests(unittest.TestCase):
    def test_head_directly_above_target_points_down(self):
        pan, tilt = aim.aim_bytes((0.5, 0.3), (0.5, 0.3), DEFAULT_CAL, DEFAULT_CFG)
        self.assertAlmostEqual(pan, DEFAULT_CAL["pan_center_byte"])
        self.assertAlmostEqual(tilt, DEFAULT_CAL["tilt_down_byte"])

    def test_left_and_right_are_symmetric_around_center(self):
        left = aim.aim_bytes((0.5, 0.3), (0.35, 0.7), DEFAULT_CAL, DEFAULT_CFG)
        right = aim.aim_bytes((0.5, 0.3), (0.65, 0.7), DEFAULT_CAL, DEFAULT_CFG)
        center = DEFAULT_CAL["pan_center_byte"]
        self.assertAlmostEqual(left[0] + right[0], center * 2.0)
        self.assertLess(left[0], center)
        self.assertGreater(right[0], center)
        self.assertAlmostEqual(left[1], right[1])

    def test_invert_pan_mirrors_pan(self):
        left = aim.aim_bytes((0.5, 0.3), (0.35, 0.7), DEFAULT_CAL, DEFAULT_CFG)
        inverted_cal = aim.normalize_calibration({"invert_pan": True})
        inverted = aim.aim_bytes((0.5, 0.3), (0.35, 0.7), inverted_cal, DEFAULT_CFG)
        center = DEFAULT_CAL["pan_center_byte"]
        self.assertAlmostEqual(left[0] + inverted[0], center * 2.0)
        self.assertAlmostEqual(left[1], inverted[1])

    def test_invert_tilt_mirrors_tilt(self):
        normal = aim.aim_bytes((0.5, 0.3), (0.55, 0.5), DEFAULT_CAL, DEFAULT_CFG)
        inverted_cal = aim.normalize_calibration({"invert_tilt": True})
        inverted = aim.aim_bytes((0.5, 0.3), (0.55, 0.5), inverted_cal, DEFAULT_CFG)
        down = DEFAULT_CAL["tilt_down_byte"]
        self.assertAlmostEqual(normal[0], inverted[0])
        self.assertAlmostEqual(normal[1] + inverted[1], down * 2.0)

    def test_pan_and_tilt_clamp_to_byte_range(self):
        narrow_pan = aim.normalize_calibration({"pan_total_deg": 90})
        low_pan, _ = aim.aim_bytes((0.5, 0.3), (0.0, 0.3), narrow_pan, DEFAULT_CFG)
        high_pan, _ = aim.aim_bytes((0.5, 0.3), (1.0, 0.3), narrow_pan, DEFAULT_CFG)
        self.assertEqual(low_pan, 0.0)
        self.assertEqual(high_pan, 255.0)

        low_tilt_cfg = dict(DEFAULT_CFG, truss_height_m=0.5)
        low_tilt_cal = aim.normalize_calibration({"tilt_total_deg": 30})
        _, low_tilt = aim.aim_bytes((0.5, 0.3), (1.0, 0.7), low_tilt_cal, low_tilt_cfg)
        self.assertEqual(low_tilt, 0.0)

        high_tilt_cal = aim.normalize_calibration(
            {"tilt_total_deg": 30, "invert_tilt": True}
        )
        _, high_tilt = aim.aim_bytes((0.5, 0.3), (1.0, 0.7), high_tilt_cal, low_tilt_cfg)
        self.assertEqual(high_tilt, 255.0)

    def test_plan_position_uses_truss_row_and_overrides(self):
        fixture = moving_fixture()
        u, v = aim.plan_position(fixture, TRUSSES, DEFAULT_CFG)
        self.assertAlmostEqual(u, 0.5)
        self.assertAlmostEqual(v, 0.10 + 0.40 * (0.12 / 0.62))

        overridden = moving_fixture(aim={"plan_u": 0.2, "plan_v": 0.8})
        self.assertEqual(aim.plan_position(overridden, TRUSSES, DEFAULT_CFG), (0.2, 0.8))

        no_truss = moving_fixture(truss_id="missing")
        self.assertAlmostEqual(aim.plan_position(no_truss, TRUSSES, DEFAULT_CFG)[1], 0.15)


class SmootherTests(unittest.TestCase):
    def test_speed_cap_is_never_exceeded(self):
        smoother = aim.AimSmoother(0.0, 0.0)
        dt = 0.02
        max_speed = 100.0
        previous = (0.0, 0.0)
        for _ in range(200):
            pan, tilt = smoother.step(255.0, 0.0, dt, 5.0, max_speed, DEFAULT_CAL)
            delta_deg = math.hypot(
                (pan - previous[0]) * DEFAULT_CAL["pan_total_deg"] / 255.0,
                (tilt - previous[1]) * DEFAULT_CAL["tilt_total_deg"] / 255.0,
            )
            self.assertLessEqual(delta_deg, max_speed * dt + 1e-9)
            previous = (pan, tilt)

    def test_converges_to_target(self):
        smoother = aim.AimSmoother(0.0, 0.0)
        for _ in range(200):
            pan, tilt = smoother.step(200.0, 90.0, 0.02, 0.01, 3600.0, DEFAULT_CAL)
        self.assertAlmostEqual(pan, 200.0, places=3)
        self.assertAlmostEqual(tilt, 90.0, places=3)

    def test_dt_zero_is_safe(self):
        smoother = aim.AimSmoother(10.0, 20.0)
        self.assertEqual(smoother.step(200.0, 200.0, 0.0, 0.25, 300.0, DEFAULT_CAL), (10.0, 20.0))

    def test_first_sample_jumps_when_unknown(self):
        smoother = aim.AimSmoother()
        self.assertEqual(
            smoother.step(42.0, 84.0, 0.016, 0.25, 300.0, DEFAULT_CAL),
            (42.0, 84.0),
        )


class AimStateTests(unittest.TestCase):
    def test_valid_click_and_follow_are_clamped(self):
        state = aim.AimState()
        self.assertTrue(state.set("click", 0.25, 0.75))
        self.assertEqual(state.snapshot(), {"mode": "click", "u": 0.25, "v": 0.75})
        self.assertTrue(state.set("follow", -3, 9))
        self.assertEqual(state.snapshot(), {"mode": "follow", "u": 0.0, "v": 1.0})

    def test_nan_inf_and_strings_are_rejected(self):
        state = aim.AimState()
        for bad in (float("nan"), float("inf"), float("-inf"), "0.5", None, [0.5]):
            self.assertFalse(state.set("click", bad, 0.5), bad)
            self.assertFalse(state.set("click", 0.5, bad), bad)
        self.assertEqual(state.snapshot(), {"mode": "off", "u": 0.5, "v": 0.5})

    def test_bad_mode_is_rejected(self):
        state = aim.AimState()
        self.assertFalse(state.set("sweep", 0.5, 0.5))
        self.assertFalse(state.set(None, 0.5, 0.5))
        self.assertEqual(state.snapshot()["mode"], "off")

    def test_off_does_not_need_coordinates(self):
        state = aim.AimState()
        self.assertTrue(state.set("click", 0.2, 0.4))
        self.assertTrue(state.set("off"))
        self.assertEqual(state.snapshot()["mode"], "off")
        self.assertEqual((state.u, state.v), (0.2, 0.4))

    def test_release_ramp_reaches_zero(self):
        state = aim.AimState()
        state.set("click", 0.2, 0.4)
        state.set("off")
        state.advance(0.5, 1.0)
        self.assertAlmostEqual(state.release, 0.5)
        state.advance(0.5, 1.0)
        self.assertEqual(state.release, 0.0)


class LayeringTests(unittest.TestCase):
    def setUp(self):
        self.fixture = moving_fixture()
        self.layer = aim.AimLayer()

    def _active_state(self, u=0.5, v=0.5):
        state = aim.AimState()
        state.set("click", u, v)
        return state

    def test_aim_overrides_only_pan_and_tilt(self):
        updates = [(1, 10), (2, 20), (3, 200), (4, 50)]
        result = self.layer.apply(
            updates, self._active_state(0.2, 0.8), [self.fixture], TRUSSES, DEFAULT_CFG, 0.02
        )
        self.assertEqual(len(result), 4)
        values = dict(result)
        self.assertNotEqual(values[1], 10)
        self.assertNotEqual(values[2], 20)
        self.assertEqual(values[3], 200)
        self.assertEqual(values[4], 50)

    def test_first_frame_starts_from_live_engine_values(self):
        result = self.layer.apply(
            [(1, 42), (2, 84)],
            self._active_state(0.1, 0.9),
            [self.fixture],
            TRUSSES,
            DEFAULT_CFG,
            0.0,
        )
        self.assertEqual(dict(result)[1], 42)
        self.assertEqual(dict(result)[2], 84)

    def test_manual_channel_beats_aim(self):
        result = self.layer.apply(
            [(1, 10), (2, 20)],
            self._active_state(0.2, 0.8),
            [self.fixture],
            TRUSSES,
            DEFAULT_CFG,
            0.02,
        )
        app.apply_manual_channels(result, {(1, 1): 77})
        self.assertEqual(dict(result)[1], 77)

    def test_blackout_writes_nothing(self):
        result = self.layer.apply(
            [],
            self._active_state(0.2, 0.8),
            [self.fixture],
            TRUSSES,
            DEFAULT_CFG,
            0.02,
            blackout=True,
        )
        self.assertEqual(result, [])

    def test_audio_sync_false_fixture_is_untouched(self):
        silent = moving_fixture(audio_sync=False)
        result = self.layer.apply(
            [(1, 10), (2, 20)],
            self._active_state(0.2, 0.8),
            [silent],
            TRUSSES,
            DEFAULT_CFG,
            0.02,
        )
        self.assertEqual(result, [(1, 10), (2, 20)])

    def test_non_moving_fixture_is_untouched(self):
        wash = moving_fixture(id="fx_wash", mode="DRGBW")
        result = self.layer.apply(
            [(1, 10), (2, 20)],
            self._active_state(0.2, 0.8),
            [wash],
            TRUSSES,
            DEFAULT_CFG,
            0.02,
        )
        self.assertEqual(result, [(1, 10), (2, 20)])

    def test_aim_off_writes_nothing(self):
        state = aim.AimState()
        result = self.layer.apply([], state, [self.fixture], TRUSSES, DEFAULT_CFG, 0.02)
        self.assertEqual(result, [])

    def test_release_returns_engine_values(self):
        state = self._active_state(0.1, 0.9)
        self.layer.apply([(1, 10), (2, 20)], state, [self.fixture], TRUSSES, DEFAULT_CFG, 0.02)
        state.set("off")
        result = self.layer.apply(
            [(1, 10), (2, 20)], state, [self.fixture], TRUSSES, DEFAULT_CFG, 10.0
        )
        self.assertEqual(result, [(1, 10), (2, 20)])

    def test_release_handles_partial_engine_frame(self):
        state = self._active_state(0.1, 0.9)
        self.layer.apply([(1, 10), (2, 20)], state, [self.fixture], TRUSSES, DEFAULT_CFG, 0.02)
        state.set("off")
        result = dict(
            self.layer.apply([(1, 11)], state, [self.fixture], TRUSSES, DEFAULT_CFG, 0.2)
        )
        self.assertIn(1, result)
        self.assertIn(2, result)


class ConfigRoundTripTests(unittest.TestCase):
    def test_normalize_fixtures_preserves_and_defaults_aim(self):
        fixture = moving_fixture(
            aim={
                "pan_center_byte": 140,
                "tilt_down_byte": 210,
                "invert_pan": True,
                "plan_u": 0.3,
            }
        )
        normalized = app.normalize_fixtures([fixture], TRUSSES)[0]
        saved = normalized["aim"]
        self.assertEqual(saved["pan_center_byte"], 140.0)
        self.assertEqual(saved["tilt_down_byte"], 210.0)
        self.assertTrue(saved["invert_pan"])
        self.assertEqual(saved["plan_u"], 0.3)
        self.assertEqual(saved["pan_total_deg"], 540.0)
        self.assertIsNone(saved["plan_v"])

        without = app.normalize_fixtures([moving_fixture(id="fx_plain")], TRUSSES)[0]
        self.assertNotIn("aim", without)

    def test_snapshot_exposes_aim(self):
        snapshot = app.get_full_snapshot()
        self.assertIn("aim", snapshot)
        self.assertEqual(set(snapshot["aim"]), {"mode", "u", "v"})


if __name__ == "__main__":
    unittest.main()
