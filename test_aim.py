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


def floor_point_from_bytes(head, pan_byte, tilt_byte, cfg, cal):
    """Forward kinematics used to fabricate a measured landing in tests."""
    pan_sign = -1.0 if cal["invert_pan"] else 1.0
    tilt_sign = -1.0 if cal["invert_tilt"] else 1.0
    pan_deg = pan_sign * (pan_byte - cal["pan_center_byte"]) * cal["pan_total_deg"] / 255.0
    tilt_deg = tilt_sign * (cal["tilt_down_byte"] - tilt_byte) * cal["tilt_total_deg"] / 255.0
    ground = cfg["truss_height_m"] * math.tan(math.radians(tilt_deg))
    pan_rad = math.radians(pan_deg)
    hx = (head[0] - 0.5) * cfg["stage_width_m"]
    hz = head[1] * cfg["stage_depth_m"]
    return (
        (hx + math.sin(pan_rad) * ground) / cfg["stage_width_m"] + 0.5,
        (hz + math.cos(pan_rad) * ground) / cfg["stage_depth_m"],
    )


class ScaleSolveTests(unittest.TestCase):
    CFG = aim.normalize_config({
        "stage_width_m": 10.0,
        "stage_depth_m": 8.0,
        "truss_height_m": 5.0,
    })

    def test_round_trip_recovers_true_scales_within_one_percent(self):
        head = (0.5, 0.2)
        target = (0.75, 0.7)
        current = aim.normalize_calibration({
            "pan_total_deg": 540,
            "tilt_total_deg": 270,
        })
        true_cal = aim.normalize_calibration({
            "pan_total_deg": 720,
            "tilt_total_deg": 180,
        })
        pan_byte, tilt_byte = aim.aim_bytes(head, target, current, self.CFG)
        observed = floor_point_from_bytes(head, pan_byte, tilt_byte, self.CFG, true_cal)

        result = aim.solve_scales(head, self.CFG, current, target, observed)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["warnings"], [])
        self.assertAlmostEqual(
            result["pan_total_deg"], 720.0, delta=720.0 * 0.01
        )
        self.assertAlmostEqual(
            result["tilt_total_deg"], 180.0, delta=180.0 * 0.01
        )

        corrected = aim.normalize_calibration({
            "pan_total_deg": result["pan_total_deg"],
            "tilt_total_deg": result["tilt_total_deg"],
        })
        pan_byte, tilt_byte = aim.aim_bytes(head, target, corrected, self.CFG)
        landed = floor_point_from_bytes(head, pan_byte, tilt_byte, self.CFG, true_cal)
        self.assertAlmostEqual(landed[0], target[0], delta=0.01)
        self.assertAlmostEqual(landed[1], target[1], delta=0.01)

    def test_small_byte_offsets_warn_and_keep_current_scales(self):
        head = (0.5, 0.2)
        target = (0.5, 0.2)
        current = aim.normalize_calibration({})
        result = aim.solve_scales(head, self.CFG, current, target, target)

        self.assertFalse(result["ok"])
        self.assertEqual(result["pan_total_deg"], current["pan_total_deg"])
        self.assertEqual(result["tilt_total_deg"], current["tilt_total_deg"])
        self.assertGreaterEqual(len(result["warnings"]), 2)
        self.assertIn("byte offset", " ".join(result["warnings"]))

    def test_invalid_numbers_are_rejected_without_crashing(self):
        head = (0.5, 0.2)
        current = aim.normalize_calibration({})
        bad_values = (float("nan"), float("inf"), "0.5", None, True)
        for bad in bad_values:
            result = aim.solve_scales(head, self.CFG, current, (bad, 0.5), (0.7, 0.7))
            self.assertFalse(result["ok"], bad)
            self.assertTrue(result["warnings"], bad)
            self.assertEqual(result["pan_total_deg"], current["pan_total_deg"])

    def test_reversed_pan_measurement_warns_about_inversion(self):
        head = (0.5, 0.2)
        target = (0.75, 0.7)
        mirrored = (0.25, 0.7)
        current = aim.normalize_calibration({
            "pan_total_deg": 540,
            "tilt_total_deg": 270,
        })
        result = aim.solve_scales(head, self.CFG, current, target, mirrored)

        self.assertFalse(result["ok"])
        self.assertIn("Invert pan", " ".join(result["warnings"]))
        self.assertGreaterEqual(result["pan_total_deg"], aim.PAN_SCALE_MIN)
        self.assertLessEqual(result["pan_total_deg"], aim.PAN_SCALE_MAX)
        self.assertGreaterEqual(result["tilt_total_deg"], aim.TILT_SCALE_MIN)
        self.assertLessEqual(result["tilt_total_deg"], aim.TILT_SCALE_MAX)

    def test_solved_scales_are_clamped_to_physical_limits(self):
        head = (0.5, 0.2)
        target = (0.75, 0.7)
        observed = (5.0, -35.0)
        current = aim.normalize_calibration({
            "pan_total_deg": 540,
            "tilt_total_deg": 270,
        })
        result = aim.solve_scales(head, self.CFG, current, target, observed)

        self.assertTrue(result["ok"], result)
        self.assertEqual(result["pan_total_deg"], aim.PAN_SCALE_MAX)
        self.assertEqual(result["tilt_total_deg"], aim.TILT_SCALE_MAX)
        self.assertIn("clamped", " ".join(result["warnings"]))

    def test_solve_scales_does_not_mutate_inputs(self):
        head = (0.5, 0.2)
        target = (0.75, 0.7)
        cfg = dict(self.CFG)
        cal = aim.normalize_calibration({})
        result = aim.solve_scales(head, cfg, cal, target, (0.9, 0.9))
        self.assertIsInstance(result, dict)
        self.assertEqual(cfg, self.CFG)
        self.assertEqual(cal, aim.normalize_calibration({}))


class AimCalibrateReplyTests(unittest.TestCase):
    def test_reply_shape_and_read_only_behaviour(self):
        fixture = next(fx for fx in app.state.fixtures if fx.get("mode") == "MOVING")
        cfg = app.state.aim_config
        head = aim.plan_position(fixture, app.state.trusses, cfg)
        current = aim.normalize_calibration(fixture.get("aim"))
        true_cal = aim.normalize_calibration({
            **current,
            "pan_total_deg": 360,
            "tilt_total_deg": 180,
        })
        target = (0.7, 0.65)
        pan_byte, tilt_byte = aim.aim_bytes(head, target, current, cfg)
        observed = floor_point_from_bytes(head, pan_byte, tilt_byte, cfg, true_cal)

        before = (
            repr(app.state.fixtures),
            repr(app.state.aim_config),
            repr(app.state.trusses),
        )
        reply = app.aim_calibrate_reply({
            "fixture_id": fixture["id"],
            "target_u": target[0],
            "target_v": target[1],
            "observed_u": observed[0],
            "observed_v": observed[1],
        })
        after = (
            repr(app.state.fixtures),
            repr(app.state.aim_config),
            repr(app.state.trusses),
        )

        self.assertEqual(reply["type"], "aim_calibrate_result")
        self.assertEqual(reply["fixture_id"], fixture["id"])
        self.assertTrue(reply["ok"], reply)
        self.assertEqual(
            set(reply),
            {
                "type",
                "ok",
                "fixture_id",
                "pan_total_deg",
                "tilt_total_deg",
                "warnings",
            },
        )
        self.assertAlmostEqual(reply["pan_total_deg"], 360.0, delta=3.6)
        self.assertAlmostEqual(reply["tilt_total_deg"], 180.0, delta=1.8)
        self.assertEqual(before, after)

    def test_unknown_or_non_moving_fixture_is_rejected(self):
        reply = app.aim_calibrate_reply({"fixture_id": "missing"})
        self.assertFalse(reply["ok"])
        self.assertTrue(reply["warnings"])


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
