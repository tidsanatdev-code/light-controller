"""Pure-logic tests for QLC+ Simple Desk read-back and edit adoption."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import math
import random
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import app
import nodegraph

# The legacy golden reference below was copied verbatim from the old
# app.compute_fixture_channels; it referenced the module global `state`.
state = app.state


class VerboseLoggingTests(unittest.TestCase):
    def setUp(self) -> None:
        self._old_verbose = app.VERBOSE
        self._old_env_verbose = app.os.environ.get("APP_VERBOSE")
        app._vlog_last.clear()

    def tearDown(self) -> None:
        app.VERBOSE = self._old_verbose
        if self._old_env_verbose is None:
            app.os.environ.pop("APP_VERBOSE", None)
        else:
            app.os.environ["APP_VERBOSE"] = self._old_env_verbose
        app._vlog_last.clear()

    def _capture(self, level: int, message: str, key: str | None = None) -> str:
        buf = io.StringIO()
        with redirect_stdout(buf):
            app.vlog(level, message, key=key)
        return buf.getvalue()

    def test_level_zero_is_silent(self) -> None:
        app.VERBOSE = 0
        self.assertEqual(self._capture(1, "hidden"), "")

    def test_level_one_prints_timestamped_line(self) -> None:
        app.VERBOSE = 1
        self.assertRegex(
            self._capture(1, "poll failed", key="poll"),
            r"^\d{2}:\d{2}:\d{2} poll failed\n$",
        )

    def test_same_key_is_rate_limited_within_one_second(self) -> None:
        app.VERBOSE = 1
        self.assertIn("poll failed", self._capture(1, "poll failed", key="poll"))
        self.assertEqual(self._capture(1, "poll failed", key="poll"), "")

    def test_rate_limit_expires_after_one_second(self) -> None:
        app.VERBOSE = 1
        clock = [100.0]
        with mock.patch.object(
            app.time, "monotonic", side_effect=lambda: clock[0]
        ):
            self.assertIn("tick", self._capture(1, "tick", key="tick"))
            clock[0] += 0.5
            self.assertEqual(self._capture(1, "tick", key="tick"), "")
            clock[0] += 0.6
            self.assertIn("tick", self._capture(1, "tick", key="tick"))

    def test_different_keys_both_print(self) -> None:
        app.VERBOSE = 1
        self.assertIn("one", self._capture(1, "one", key="a"))
        self.assertIn("two", self._capture(1, "two", key="b"))

    def test_level_two_requires_verbose_two(self) -> None:
        app.VERBOSE = 1
        self.assertEqual(self._capture(2, "detail", key="detail"), "")
        app.VERBOSE = 2
        self.assertIn("detail", self._capture(2, "detail", key="detail"))

    def test_verbose_argv_forms(self) -> None:
        for argv, expected in (
            (["-v"], 1),
            (["--verbose"], 1),
            (["--verbose", "2"], 2),
        ):
            with mock.patch.object(sys, "argv", ["app.py", *argv]):
                app.configure_verbose_from_argv()
            self.assertEqual(app.VERBOSE, expected)
            self.assertEqual(app.os.environ.get("APP_VERBOSE"), str(expected))

    def test_env_verbose_used_without_argument(self) -> None:
        with mock.patch.dict(app.os.environ, {"APP_VERBOSE": "2"}):
            with mock.patch.object(sys, "argv", ["app.py"]):
                app.configure_verbose_from_argv()
            self.assertEqual(app.VERBOSE, 2)


class Phase0StatsTests(unittest.TestCase):
    def test_line_reports_s_p_t_and_resets_window(self) -> None:
        stats = app.Phase0Stats()
        stats.window_start = 10.0
        stats.note_dmx_frame(10.0)
        stats.note_dmx_frame(10.02)
        stats.note_send(0.001)
        stats.note_poll_request()
        stats.note_poll_request()
        stats.note_poll_reply(0.004, 2048)
        stats.note_poll_timeout()
        stats.note_telemetry(10.0, {"1": 10})
        stats.note_telemetry(10.03, {"1": 11, "2": 5})
        line = stats.take_line(11.0)
        self.assertIn("S 2.0 frames/s", line)
        self.assertIn("max_gap 20.0 ms", line)
        self.assertIn("sent 1.0/s", line)
        self.assertIn("P 2.0 req/s", line)
        self.assertIn("reply 2048 B", line)
        self.assertIn("rtt 4.0/4.0 ms", line)
        self.assertIn("timeouts 1", line)
        self.assertIn("T 2.0 frames/s", line)
        self.assertIn("chg 2.0/s", line)
        self.assertEqual(stats.dmx_frames, 0)
        self.assertEqual(stats.poll_requests, 0)
        self.assertEqual(stats.channel_changes, 0)

    def test_send_delta_histogram_reports_and_resets(self) -> None:
        stats = app.Phase0Stats()
        stats.window_start = 0.0
        for delta in (1, 1, 2, 3):
            stats.note_send_delta(delta)
        line = stats.take_line(1.0)
        self.assertIn("d1 50% d2 25% d3+ 25%", line)
        self.assertEqual(
            (stats.send_delta_1, stats.send_delta_2, stats.send_delta_3p),
            (0, 0, 0),
        )
        # Seeded channel state survives the window reset.
        stats.note_telemetry(11.1, {"1": 11, "2": 5})
        self.assertEqual(stats.channel_changes, 0)


class ChannelReplyParsingTests(unittest.TestCase):
    def test_parses_four_field_v5_reply(self) -> None:
        message = "QLC+API|getChannelsValues|1|121||1|2|103||1|3|0||0"
        rows = app.parse_channels_values_reply(message, 3)
        self.assertEqual(
            rows,
            [(1, 121, True), (2, 103, True), (3, 0, False)],
        )

    def test_parses_three_field_legacy_reply(self) -> None:
        message = "QLC+API|getChannelsValues|1|121|255|2|103|0"
        rows = app.parse_channels_values_reply(message, 2)
        self.assertEqual(rows, [(1, 121, None), (2, 103, None)])

    def test_tolerates_one_trailing_separator(self) -> None:
        message = "QLC+API|getChannelsValues|5|7||0|6|8||0|"
        rows = app.parse_channels_values_reply(message, 2)
        self.assertEqual(rows, [(5, 7, False), (6, 8, False)])

    def test_rejects_foreign_or_malformed_replies(self) -> None:
        with self.assertRaises(ValueError):
            app.parse_channels_values_reply("QLC+API|getFunctionsList|1|x", 1)
        with self.assertRaises(ValueError):
            app.parse_channels_values_reply("QLC+API|getChannelsValues|1|x||0", 1)
        with self.assertRaises(ValueError):
            app.parse_channels_values_reply("QLC+API|getChannelsValues|1|2|3", 2)


class MergedViewTests(unittest.TestCase):
    def test_fresh_readback_overrides_sent_values(self) -> None:
        sent = {1: 10, 2: 20, 3: 30}
        readback = {1: bytearray([11, 20, 0])}
        merged = app.merge_readback_channels(
            sent, readback, {1: 100.0}, 100.1, fresh_sec=0.6
        )
        self.assertEqual(merged, {1: 11, 2: 20, 3: 0})

    def test_recent_send_wins_over_older_poll_reply(self) -> None:
        sent = {1: 10, 2: 20}
        readback = {1: bytearray([11, 22])}
        merged = app.merge_readback_channels(
            sent,
            readback,
            {1: 100.0},
            100.1,
            fresh_sec=0.6,
            sent_recent={1: [(100.05, 10)], 2: [(99.0, 20)]},
        )
        self.assertEqual(merged, {1: 10, 2: 22})

    def test_old_send_lets_fresh_readback_override(self) -> None:
        sent = {1: 10}
        readback = {1: bytearray([11])}
        merged = app.merge_readback_channels(
            sent,
            readback,
            {1: 100.0},
            100.4,
            fresh_sec=0.6,
            sent_recent={1: [(100.0, 10)]},
        )
        self.assertEqual(merged, {1: 11})

    def test_stale_readback_falls_back_to_sent_values(self) -> None:
        sent = {1: 10, 2: 20}
        readback = {1: bytearray([11, 22])}
        merged = app.merge_readback_channels(
            sent, readback, {1: 100.0}, 101.0, fresh_sec=0.6
        )
        self.assertEqual(merged, sent)

    def test_readback_without_timestamp_is_ignored(self) -> None:
        sent = {1: 10}
        merged = app.merge_readback_channels(
            sent, {1: bytearray([99])}, {}, 100.0
        )
        self.assertEqual(merged, sent)

    def test_universe_offset_and_untouched_zero_channels(self) -> None:
        sent = {513: 7}
        readback = {1: bytearray([5]), 2: bytearray([9, 0, 4])}
        merged = app.merge_readback_channels(
            sent, readback, {1: 10.0, 2: 10.0}, 10.1
        )
        self.assertEqual(merged, {1: 5, 513: 9, 515: 4})

    def test_payload_keeps_string_keys_and_drops_zero(self) -> None:
        payload = app.active_channel_payload({1: 10, 2: 0, 513: 4})
        self.assertEqual(payload, {"1": 10, "513": 4})
        self.assertTrue(all(isinstance(k, str) for k in payload))


def observe(
    detector: app.QlcEditDetector,
    *,
    universe: int,
    values: bytearray,
    now: float,
    recent_sent: dict[int, list[tuple[float, int]]] | None = None,
    tracked: set[int] | None = None,
    allowed: bool = True,
    last_sent: dict[int, int] | None = None,
    overrides: bytearray | None = None,
    poll_started_at: float = 0.0,
) -> list[tuple[int, int]]:
    return detector.observe(
        universe=universe,
        values=values,
        overrides=overrides,
        now=now,
        recent_sent=recent_sent or {},
        tracked=tracked or set(),
        allowed=allowed,
        last_sent=last_sent or {},
        poll_started_at=poll_started_at,
    )


class EditDetectorTests(unittest.TestCase):
    def test_single_changed_poll_is_not_adopted(self) -> None:
        detector = app.QlcEditDetector()
        adopted = observe(
            detector,
            universe=1,
            values=bytearray([100, 0, 0]),
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(adopted, [])

    def test_two_consecutive_polls_adopt(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.0,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        adopted = observe(
            detector,
            universe=1,
            values=values,
            now=10.06,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(adopted, [(1, 100)])

    def test_second_poll_too_soon_keeps_candidate(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        observe(
            detector,
            universe=1,
            values=values,
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.01,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.06,
                last_sent={1: 10},
                tracked={1},
            ),
            [(1, 100)],
        )

    def test_value_close_to_recent_sent_is_not_adopted(self) -> None:
        detector = app.QlcEditDetector(delta=2)
        values = bytearray([12, 0, 0])
        recent = {1: [(10.0, 10)]}
        for offset in (0.0, 0.06, 0.12):
            self.assertEqual(
                observe(
                    detector,
                    universe=1,
                    values=values,
                    now=10.0 + offset,
                    recent_sent=recent,
                    tracked={1},
                ),
                [],
            )

    def test_value_close_to_last_sent_is_not_adopted_after_history_expiry(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.0,
                last_sent={1: 100},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.06,
                last_sent={1: 100},
                tracked={1},
            ),
            [],
        )

    def test_zero_value_for_tracked_channel_can_be_adopted(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([0, 0, 0])
        observe(
            detector,
            universe=1,
            values=values,
            now=10.0,
            last_sent={1: 100},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.06,
                last_sent={1: 100},
                tracked={1},
            ),
            [(1, 0)],
        )

    def test_untouched_zero_channels_are_ignored(self) -> None:
        detector = app.QlcEditDetector()
        empty = bytearray(512)
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=empty,
                now=10.0,
            ),
            [],
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=empty,
                now=10.06,
            ),
            [],
        )

    def test_output_value_without_simple_desk_override_is_ignored(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        overrides = bytearray([0, 0, 0])
        for offset in (0.0, 0.06):
            self.assertEqual(
                observe(
                    detector,
                    universe=1,
                    values=values,
                    overrides=overrides,
                    now=10.0 + offset,
                    tracked={1},
                ),
                [],
            )

    def test_first_poll_after_reconnect_only_seeds(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.0,
                tracked={1},
            ),
            [],
        )
        detector.reset()
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=20.0,
                tracked={1},
            ),
            [],
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=20.06,
                tracked={1},
            ),
            [(1, 100)],
        )

    def test_not_allowed_clears_candidates(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([100, 0, 0])
        observe(
            detector,
            universe=1,
            values=values,
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.5,
                last_sent={1: 10},
                tracked={1},
                allowed=False,
            ),
            [],
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.56,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )


class StaleReplyGuardTests(unittest.TestCase):
    def test_late_reply_after_a_newer_write_is_not_a_candidate(self) -> None:
        detector = app.QlcEditDetector()
        observe(
            detector,
            universe=1,
            values=bytearray([100]),
            now=9.0,
            recent_sent={1: [(9.0, 100)]},
            last_sent={1: 100},
            tracked={1},
            poll_started_at=8.99,
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=bytearray([100]),
                now=10.1,
                recent_sent={1: [(9.0, 100), (10.05, 130)]},
                last_sent={1: 130},
                tracked={1},
                poll_started_at=10.02,
            ),
            [],
        )
        self.assertEqual(detector.held(10.11, 0.5), set())

    def test_write_before_request_does_not_hide_a_real_edit(self) -> None:
        detector = app.QlcEditDetector()
        observe(
            detector,
            universe=1,
            values=bytearray([100]),
            now=10.0,
            recent_sent={1: [(10.0, 100)]},
            last_sent={1: 100},
            tracked={1},
            poll_started_at=9.99,
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=bytearray([130]),
                now=10.3,
                recent_sent={1: [(10.0, 100)]},
                last_sent={1: 100},
                tracked={1},
                poll_started_at=10.25,
            ),
            [],
        )
        self.assertEqual(detector.held(10.31, 0.5), {1})
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=bytearray([130]),
                now=10.4,
                recent_sent={1: [(10.0, 100)]},
                last_sent={1: 100},
                tracked={1},
                poll_started_at=10.35,
            ),
            [(1, 130)],
        )
        self.assertEqual(detector.held(10.41, 0.5), set())


class HeldCandidateTests(unittest.TestCase):
    def test_first_poll_seeds_without_hold(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([200, 0, 0])
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.0,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(detector.held(10.01, 0.5), set())
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.02,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(detector.held(10.03, 0.5), {1})
        self.assertEqual(detector.held(10.6, 0.5), set())

    def test_confirmation_releases_hold(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([200, 0, 0])
        observe(
            detector,
            universe=1,
            values=values,
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.1,
                last_sent={1: 10},
                tracked={1},
            ),
            [(1, 200)],
        )
        self.assertEqual(detector.held(10.11, 0.5), set())

    def test_second_poll_too_soon_keeps_hold(self) -> None:
        detector = app.QlcEditDetector()
        values = bytearray([200, 0, 0])
        observe(
            detector,
            universe=1,
            values=values,
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=values,
                now=10.01,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(detector.held(10.02, 0.5), {1})

    def test_dropped_candidate_releases_hold(self) -> None:
        detector = app.QlcEditDetector()
        observe(
            detector,
            universe=1,
            values=bytearray([200, 0, 0]),
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertEqual(
            observe(
                detector,
                universe=1,
                values=bytearray([10, 0, 0]),
                now=10.1,
                last_sent={1: 10},
                tracked={1},
            ),
            [],
        )
        self.assertEqual(detector.held(10.11, 0.5), set())

    def test_not_allowed_clears_hold(self) -> None:
        detector = app.QlcEditDetector()
        observe(
            detector,
            universe=1,
            values=bytearray([200, 0, 0]),
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        observe(
            detector,
            universe=1,
            values=bytearray([200, 0, 0]),
            now=10.1,
            last_sent={1: 10},
            tracked={1},
            allowed=False,
        )
        self.assertEqual(detector.held(10.11, 0.5), set())

    def test_is_held_matches_only_the_pending_channel(self) -> None:
        detector = app.QlcEditDetector()
        observe(
            detector,
            universe=1,
            values=bytearray([200, 0]),
            now=10.0,
            last_sent={1: 10},
            tracked={1},
        )
        observe(
            detector,
            universe=1,
            values=bytearray([200, 0]),
            now=10.01,
            last_sent={1: 10},
            tracked={1},
        )
        self.assertTrue(detector.is_held(1, 10.02, 0.5))
        self.assertFalse(detector.is_held(2, 10.02, 0.5))
        self.assertFalse(detector.is_held(1, 10.6, 0.5))

    def test_drop_held_channels_filters_engine_updates(self) -> None:
        updates = [(1, 100), (2, 50), (513, 7)]
        self.assertEqual(
            app.drop_held_channels(updates, {1, 513}),
            [(2, 50)],
        )
        self.assertEqual(app.drop_held_channels(updates, set()), updates)


class ForceGraceTests(unittest.IsolatedAsyncioTestCase):
    async def test_grace_is_set_before_force_sends_and_holds_clear(self) -> None:
        class ProbeBridge(app.QlcBridge):
            def __init__(self) -> None:
                super().__init__()
                self.seen_ignore_until: list[float] = []
                self.seen_holds: list[set[int]] = []
                self.seen_reported: list[set[int]] = []

            async def send_raw(self, message: str) -> bool:
                self.seen_ignore_until.append(self._adopt_ignore_until)
                self.seen_holds.append(self.held_channels())
                self.seen_reported.append(set(self._reported_holds))
                return True

        bridge = ProbeBridge()
        seed_at = time.monotonic()
        for offset in (0.0, 0.01):
            bridge._detector.observe(
                universe=1,
                values=bytearray([200, 0, 0]),
                overrides=None,
                now=seed_at + offset,
                recent_sent={},
                tracked={1},
                allowed=True,
                last_sent={1: 10},
            )
        self.assertEqual(bridge.held_channels(), {1})

        started = time.monotonic()
        await bridge.set_channels([(1, 0), (2, 0)], force=True)

        self.assertEqual(len(bridge.seen_ignore_until), 2)
        self.assertTrue(
            all(
                value >= started + app.ADOPT_IGNORE_SEC - 0.01
                for value in bridge.seen_ignore_until
            )
        )
        self.assertTrue(all(not held for held in bridge.seen_holds))
        self.assertTrue(all(not reported for reported in bridge.seen_reported))
        self.assertEqual(bridge.held_channels(), set())
        self.assertEqual(bridge._reported_holds, set())

    async def test_global_gate_clears_holds_in_every_universe(self) -> None:
        bridge = app.QlcBridge()
        bridge._function_status_ready = True
        now = time.monotonic()
        for offset in (0.0, 0.01):
            for universe in (1, 2):
                bridge._detector.observe(
                    universe=universe,
                    values=bytearray([200, 0, 0]),
                    overrides=None,
                    now=now + offset,
                    recent_sent={},
                    tracked={1},
                    allowed=True,
                    last_sent={1: 10},
                )
        self.assertEqual(bridge.held_channels(), {1, 513})

        saved_functions = app.state.functions
        app.state.functions = [{"id": 1, "name": "running", "active": True}]
        try:
            bridge._maybe_adopt(1, now)
        finally:
            app.state.functions = saved_functions

        self.assertEqual(bridge.held_channels(), set())
        self.assertEqual(bridge._reported_holds, set())


class MidFrameHoldTests(unittest.IsolatedAsyncioTestCase):
    async def test_set_channels_skips_a_channel_held_mid_frame(self) -> None:
        class ProbeBridge(app.QlcBridge):
            def __init__(self) -> None:
                super().__init__()
                self.sent: list[str] = []

            async def send_raw(self, message: str) -> bool:
                self.sent.append(message)
                return True

        bridge = ProbeBridge()
        started = time.monotonic()
        for offset in (0.0, 0.01):
            bridge._detector.observe(
                universe=1,
                values=bytearray([200, 0]),
                overrides=None,
                now=started + offset,
                recent_sent={},
                tracked={1},
                allowed=True,
                last_sent={1: 10},
            )
        self.assertTrue(bridge.is_held(1))
        self.assertFalse(bridge.is_held(2))

        await bridge.set_channels([(1, 50), (2, 60)])

        self.assertEqual(bridge.sent, ["CH|2|60"])
        self.assertNotIn(1, bridge.last_sent)
        self.assertEqual(bridge.last_sent.get(2), 60)


class ManualOverrideTests(unittest.TestCase):
    def test_manual_value_replaces_engine_value_in_the_same_frame(self) -> None:
        frame = [(1, 10), (2, 151)]
        merged = app.apply_manual_channels(frame, {(1, 2): 33})
        self.assertEqual(merged, [(1, 10), (2, 33)])

    def test_manual_value_is_appended_when_engine_frame_omits_it(self) -> None:
        merged = app.apply_manual_channels([(1, 10)], {(1, 2): 33})
        self.assertEqual(merged, [(1, 10), (2, 33)])


class ManualStickinessTests(unittest.IsolatedAsyncioTestCase):
    class ProbeBridge(app.QlcBridge):
        def __init__(self) -> None:
            super().__init__()
            self.sent: list[str] = []

        async def send_raw(self, message: str) -> bool:
            self.sent.append(message)
            return True

    async def test_manual_override_survives_a_moving_engine_channel(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels[(1, 100)] = 24
        try:
            for engine_value in (151, 99, 200):
                frame = app.apply_manual_channels(
                    [(100, engine_value)],
                    app.state.manual_channels,
                )
                await bridge.set_channels(frame)
        finally:
            app.state.manual_channels.pop((1, 100), None)
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|24"])
        self.assertEqual(bridge.last_sent[100], 24)


class SendDeltaTests(unittest.IsolatedAsyncioTestCase):
    class ProbeBridge(app.QlcBridge):
        def __init__(self) -> None:
            super().__init__()
            self.sent: list[str] = []

        async def send_raw(self, message: str) -> bool:
            self.sent.append(message)
            return True

    async def test_audio_channel_skips_sub_delta_updates(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        try:
            await bridge.set_channels([(100, 10)])
            await bridge.set_channels([(100, 11)])
            await bridge.set_channels([(100, 12)])
            bridge._last_send_at[100] = time.monotonic() - 0.1
            await bridge.set_channels([(100, 13)])
        finally:
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|10", "CH|100|13"])
        self.assertEqual(bridge.last_sent[100], 13)

    async def test_pacing_skips_early_change_until_due(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        try:
            await bridge.set_channels([(100, 10)])
            await bridge.set_channels([(100, 20)])
            self.assertEqual(bridge.sent, ["CH|100|10"])
            bridge._last_send_at[100] = time.monotonic() - 0.1
            await bridge.set_channels([(100, 20)])
        finally:
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|10", "CH|100|20"])

    async def test_zero_and_full_are_always_sent(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        try:
            await bridge.set_channels([(100, 254)])
            await bridge.set_channels([(100, 255)])
            await bridge.set_channels([(100, 0)])
        finally:
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|254", "CH|100|255", "CH|100|0"])

    async def test_settled_value_is_sent_exactly(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        try:
            await bridge.set_channels([(100, 10)])
            await bridge.set_channels([(100, 11)])
            self.assertEqual(bridge.sent, ["CH|100|10"])
            # Pretend the value has been stable for longer than the settle time.
            bridge._observed_at[100] = (11, time.monotonic() - 0.2)
            await bridge.set_channels([(100, 11)])
        finally:
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|10", "CH|100|11"])

    async def test_in_flight_send_skips_a_frame(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        await bridge.send_lock.acquire()
        try:
            await bridge.set_channels([(100, 10)])
        finally:
            bridge.send_lock.release()
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, [])

    async def test_manual_channel_sends_every_level(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels[(1, 100)] = 10
        try:
            await bridge.set_channels([(100, 10)])
            await bridge.set_channels([(100, 11)])
        finally:
            app.state.manual_channels.pop((1, 100), None)
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|10", "CH|100|11"])

    async def test_force_sends_one_level_update(self) -> None:
        bridge = self.ProbeBridge()
        app.state.manual_channels.pop((1, 100), None)
        try:
            await bridge.set_channels([(100, 10)])
            await bridge.set_channels([(100, 11)], force=True)
        finally:
            app.state.channels.pop(100, None)
        self.assertEqual(bridge.sent, ["CH|100|10", "CH|100|11"])


class FunctionStatusRefreshTests(unittest.IsolatedAsyncioTestCase):
    async def test_timeout_blocks_adoption_and_schedules_retry(self) -> None:
        class SilentBridge(app.QlcBridge):
            async def send_raw(self, message: str) -> bool:
                return True

        bridge = SilentBridge()
        bridge.ws = object()
        original = app.state.functions
        app.state.functions = [{"id": 7, "name": "silent", "active": False}]
        try:
            await bridge.refresh_function_statuses()
        finally:
            app.state.functions = original
        self.assertFalse(bridge._function_status_ready)
        self.assertGreater(bridge._function_status_retry_at, 0.0)

    async def test_running_function_is_noted_before_adoption(self) -> None:
        class RunningBridge(app.QlcBridge):
            async def send_raw(self, message: str) -> bool:
                asyncio.get_running_loop().call_soon(
                    self._resolve_function_status, "Running"
                )
                return True

        bridge = RunningBridge()
        bridge.ws = object()
        original = app.state.functions
        app.state.functions = [{"id": 8, "name": "running", "active": False}]
        try:
            await bridge.refresh_function_statuses()
            self.assertTrue(bridge._function_status_ready)
            self.assertTrue(app.state.functions[0]["active"])
            self.assertEqual(bridge._function_status_retry_at, 0.0)
        finally:
            app.state.functions = original


class AudioResumeDetectorResetTests(unittest.TestCase):
    def test_audio_resume_clears_stale_holds_and_only_seeds(self) -> None:
        bridge = app.QlcBridge()
        original_audio = app.state.audio_enabled
        try:
            app.state.audio_enabled = False
            bridge._audio_was_enabled = False
            started = time.monotonic()
            # Seed and then start a candidate while audio is off; the read-back
            # can be stale because nothing is refreshing those channels.
            for offset in (0.0, 0.01):
                bridge._detector.observe(
                    universe=1,
                    values=bytearray([200, 0]),
                    overrides=None,
                    now=started + offset,
                    recent_sent={},
                    tracked={1},
                    allowed=True,
                    last_sent={1: 10},
                )
            self.assertEqual(bridge.held_channels(), {1})

            app.state.audio_enabled = True
            bridge.note_audio_state()

            self.assertEqual(bridge.held_channels(), set())
            # The next poll after resume must seed, not adopt the stale value.
            self.assertEqual(
                bridge._detector.observe(
                    universe=1,
                    values=bytearray([200, 0]),
                    overrides=None,
                    now=started + 0.02,
                    recent_sent={},
                    tracked={1},
                    allowed=True,
                    last_sent={1: 10},
                ),
                [],
            )
            self.assertEqual(bridge.held_channels(), set())
            self.assertEqual(
                bridge._detector.observe(
                    universe=1,
                    values=bytearray([200, 0]),
                    overrides=None,
                    now=started + 0.03,
                    recent_sent={},
                    tracked={1},
                    allowed=True,
                    last_sent={1: 10},
                ),
                [],
            )
            self.assertEqual(bridge.held_channels(), {1})
        finally:
            app.state.audio_enabled = original_audio


class AdoptionGateTests(unittest.TestCase):
    def test_edits_are_adopted_by_default(self) -> None:
        self.assertTrue(app.ADOPT_QLC_EDITS)
        self.assertTrue(app.adoption_allowed([], 255, 10.0, 0.0))

    def test_active_function_blocks_adoption(self) -> None:
        self.assertFalse(
            app.adoption_allowed([{"id": 1, "active": True}], 255, 10.0, 0.0)
        )

    def test_grand_master_below_full_blocks_adoption(self) -> None:
        self.assertFalse(app.adoption_allowed([], 254, 10.0, 0.0))
        self.assertFalse(app.adoption_allowed([], 0, 10.0, 0.0))

    def test_blackout_grace_blocks_adoption(self) -> None:
        self.assertFalse(app.adoption_allowed([], 255, 10.0, 10.5))
        self.assertTrue(app.adoption_allowed([], 255, 10.5, 10.5))
        self.assertTrue(app.adoption_allowed([], 255, 10.51, 10.5))


class AudioBlackoutFlagTests(unittest.TestCase):
    def test_blackout_pause_flag_is_cleared_by_any_other_off_or_on(self) -> None:
        original_enabled = app.state.audio_enabled
        original_flag = app.state.audio_paused_by_blackout
        try:
            app.state.set_audio_enabled(False, blackout=True)
            self.assertTrue(app.state.audio_paused_by_blackout)
            app.state.set_audio_enabled(False)
            self.assertFalse(app.state.audio_paused_by_blackout)

            app.state.set_audio_enabled(False, blackout=True)
            app.state.set_audio_enabled(True)
            self.assertFalse(app.state.audio_paused_by_blackout)
            self.assertTrue(app.state.audio_enabled)
        finally:
            app.state.audio_enabled = original_enabled
            app.state.audio_paused_by_blackout = original_flag


class StaticFileLookupTests(unittest.TestCase):
    def test_static_dir_wins_and_build_id_uses_it(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            static = root / "static"
            static.mkdir()
            (static / "index.html").write_text("static-index", encoding="utf-8")
            (root / "index.html").write_text("root-index", encoding="utf-8")
            (static / "sw.js").write_text("static-sw", encoding="utf-8")
            (root / "sw.js").write_text("root-sw", encoding="utf-8")
            with mock.patch.object(app, "BASE_DIR", root), mock.patch.object(
                app, "STATIC_DIR", static
            ):
                self.assertEqual(app.dashboard_index_path(), static / "index.html")
                self.assertEqual(app.static_file_path("sw.js"), static / "sw.js")
                index_st = (static / "index.html").stat()
                sw_st = (static / "sw.js").stat()
                self.assertEqual(
                    app.service_worker_build_id(),
                    f"{index_st.st_mtime_ns}-{index_st.st_size}"
                    f"_{sw_st.st_mtime_ns}-{sw_st.st_size}",
                )

    def test_build_id_changes_when_worker_changes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            static = root / "static"
            static.mkdir()
            (static / "index.html").write_text("index", encoding="utf-8")
            (static / "sw.js").write_text("worker-one", encoding="utf-8")
            with mock.patch.object(app, "BASE_DIR", root), mock.patch.object(
                app, "STATIC_DIR", static
            ):
                first = app.service_worker_build_id()
                (static / "sw.js").write_text("worker-two-longer", encoding="utf-8")
                second = app.service_worker_build_id()
                self.assertNotEqual(first, second)

    def test_root_fallback_for_index_and_worker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            static = root / "static"
            static.mkdir()
            (root / "index.html").write_text("root-index", encoding="utf-8")
            (root / "sw.js").write_text("/* root __BUILD_ID__ */", encoding="utf-8")
            with mock.patch.object(app, "BASE_DIR", root), mock.patch.object(
                app, "STATIC_DIR", static
            ):
                self.assertEqual(app.dashboard_index_path(), root / "index.html")
                self.assertEqual(app.static_file_path("sw.js"), root / "sw.js")
                response = asyncio.run(app.serve_service_worker())
                body = response.body.decode("utf-8")
                self.assertEqual(response.media_type, "application/javascript")
                self.assertEqual(response.headers["cache-control"], "no-cache")
                self.assertEqual(response.headers["service-worker-allowed"], "/")
                self.assertNotIn("__BUILD_ID__", body)
                self.assertIn(app.service_worker_build_id(), body)

    def test_missing_files_return_none(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            static = root / "static"
            static.mkdir()
            with mock.patch.object(app, "BASE_DIR", root), mock.patch.object(
                app, "STATIC_DIR", static
            ):
                self.assertIsNone(app.dashboard_index_path())
                self.assertIsNone(app.static_file_path("sw.js"))
                self.assertEqual(app.service_worker_build_id(), "dev")


class BlackoutRangeTests(unittest.TestCase):
    def test_wash_above_64_extends_the_range(self) -> None:
        fixtures = [{"universe": 1, "start_addr": 63, "mode": "DRGBW"}]
        self.assertEqual(app.blackout_channel_count(1, fixtures, 64), 67)

    def test_config_value_is_a_floor(self) -> None:
        fixtures = [{"universe": 1, "start_addr": 1, "mode": "RGB"}]
        self.assertEqual(app.blackout_channel_count(1, fixtures, 96), 96)

    def test_universes_are_independent(self) -> None:
        fixtures = [
            {"universe": 1, "start_addr": 60, "mode": "RGB"},
            {"universe": 2, "start_addr": 70, "mode": "MOVING"},
        ]
        self.assertEqual(app.blackout_channel_count(1, fixtures, 64), 64)
        self.assertEqual(app.blackout_channel_count(2, fixtures, 64), 76)

    def test_range_is_clamped_to_one_universe(self) -> None:
        fixtures = [{"universe": 1, "start_addr": 510, "mode": "MOVING"}]
        self.assertEqual(app.blackout_channel_count(1, fixtures, 64), 512)

    def test_every_configured_fixture_channel_is_covered(self) -> None:
        for mode, width in app.FIXTURE_CHANNEL_WIDTHS.items():
            fixtures = [{"universe": 1, "start_addr": 63, "mode": mode}]
            count = app.blackout_channel_count(1, fixtures, 64)
            for channel in range(63, 63 + width):
                self.assertLessEqual(channel, count)

    def test_checked_in_config_is_covered(self) -> None:
        fixtures = app.state.fixtures
        for universe in (1, 2):
            count = app.blackout_channel_count(universe, fixtures, 64)
            self.assertGreaterEqual(count, 64)
            for fx in fixtures:
                if int(fx["universe"]) != universe:
                    continue
                highest = int(fx["start_addr"]) + app.fixture_channel_width(fx["mode"]) - 1
                self.assertLessEqual(highest, count)


class PollSpanAndRateTests(unittest.TestCase):
    def test_span_is_64_plus_fixture_channels(self) -> None:
        self.assertEqual(app.poll_channel_count(1, []), 64)
        fixtures = [
            {"universe": 1, "start_addr": 63, "mode": "DRGBW"},
            {"universe": 2, "start_addr": 70, "mode": "MOVING"},
        ]
        self.assertEqual(app.poll_channel_count(1, fixtures), 67)
        self.assertEqual(app.poll_channel_count(2, fixtures), 76)

    def test_rate_follows_audio_state_and_env_override(self) -> None:
        original_audio = app.state.audio_enabled
        original_env = app.os.environ.pop("QLC_POLL_HZ", None)
        try:
            app.state.audio_enabled = True
            self.assertEqual(app.qlc_poll_hz(), app.QLC_POLL_AUDIO_ON_HZ)
            app.state.audio_enabled = False
            self.assertEqual(app.qlc_poll_hz(), app.QLC_POLL_AUDIO_OFF_HZ)
            app.os.environ["QLC_POLL_HZ"] = "7"
            self.assertEqual(app.qlc_poll_hz(), 7.0)
            app.os.environ["QLC_POLL_HZ"] = "0"
            self.assertEqual(app.qlc_poll_hz(), 0.0)
        finally:
            app.state.audio_enabled = original_audio
            if original_env is None:
                app.os.environ.pop("QLC_POLL_HZ", None)
            else:
                app.os.environ["QLC_POLL_HZ"] = original_env


class UnchangedReplyDetectorSkipTests(unittest.IsolatedAsyncioTestCase):
    async def test_unchanged_reply_skips_detector_unless_pending(self) -> None:
        bridge = app.QlcBridge()
        calls: list[tuple[int, float, float]] = []

        def fake_adopt(universe: int, now: float, started: float = 0.0) -> None:
            calls.append((universe, now, started))

        bridge._maybe_adopt = fake_adopt  # type: ignore[method-assign]
        message = "QLC+API|getChannelsValues|1|10||1|2|20||1"
        try:
            for _ in range(2):
                bridge._poll_request = (1, 1, 2)
                bridge._poll_future = asyncio.get_running_loop().create_future()
                bridge._handle_channels_reply(message)
            self.assertEqual(len(calls), 1, "unchanged reply rescanned the detector")
            bridge._detector._candidates[1] = {1: (10, time.monotonic())}
            bridge._poll_request = (1, 1, 2)
            bridge._poll_future = asyncio.get_running_loop().create_future()
            bridge._handle_channels_reply(message)
            self.assertEqual(len(calls), 2, "pending candidate was skipped")
        finally:
            bridge._detector.reset()


class TelemetryFunctionsTests(unittest.IsolatedAsyncioTestCase):
    async def test_functions_are_sent_only_after_the_version_changes(self) -> None:
        payloads: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            payloads.append(payload)

        original_broadcast = app.ui_hub.broadcast
        original_functions = app.state.functions
        original_version = app.state.functions_version
        try:
            app.ui_hub.broadcast = fake_broadcast  # type: ignore[method-assign]
            app.state.functions = [{"id": 1, "name": "one", "active": False}]
            app.state.functions_version = 0
            task = asyncio.create_task(app.telemetry_loop())
            await asyncio.sleep(0.2)
            before = len(payloads)
            app.state.functions = [{"id": 1, "name": "one", "active": True}]
            app.state.mark_functions_changed()
            await asyncio.sleep(0.2)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        finally:
            app.ui_hub.broadcast = original_broadcast  # type: ignore[method-assign]
            app.state.functions = original_functions
            app.state.functions_version = original_version

        self.assertGreater(before, 0)
        self.assertTrue(all("functions" not in p for p in payloads[:before]))
        self.assertTrue(all(p["functions_version"] == 0 for p in payloads[:before]))
        self.assertTrue(
            any(p.get("functions") == [{"id": 1, "name": "one", "active": True}]
                for p in payloads[before:])
        )
        self.assertTrue(all("functions_version" in p for p in payloads))


class FunctionsVersionTests(unittest.TestCase):
    def test_snapshot_carries_functions_version(self) -> None:
        snapshot = app.get_full_snapshot()
        self.assertEqual(snapshot["functions_version"], app.state.functions_version)

    def test_status_change_bumps_version_once(self) -> None:
        original = app.state.functions
        original_version = app.state.functions_version
        try:
            app.state.functions = [{"id": 7, "name": "test", "active": False}]
            app.qlc._handle_function_status(["FUNCTION", "7", "Running"])
            self.assertTrue(app.state.functions[0]["active"])
            bumped = app.state.functions_version
            self.assertEqual(bumped, original_version + 1)
            app.qlc._handle_function_status(["FUNCTION", "7", "Running"])
            self.assertEqual(app.state.functions_version, bumped)
        finally:
            app.state.functions = original
            app.state.functions_version = original_version


class ReadbackSpanTests(unittest.TestCase):
    def test_channels_beyond_the_poll_span_are_not_merged(self) -> None:
        merged = app.merge_readback_channels(
            {1: 10},
            {1: bytearray([11, 22, 33])},
            {1: 100.0},
            100.1,
            readback_count={1: 2},
        )
        self.assertEqual(merged, {1: 11, 2: 22})

    def test_missing_span_means_no_fresh_channels(self) -> None:
        merged = app.merge_readback_channels(
            {1: 10},
            {1: bytearray([11])},
            {1: 100.0},
            100.1,
            readback_count={},
        )
        self.assertEqual(merged, {1: 10})


class FixtureNormalizationTests(unittest.TestCase):
    def test_start_address_never_spills_into_the_next_universe(self) -> None:
        fixtures = app.normalize_fixtures(
            [{"universe": 0, "start_addr": 512, "mode": "MOVING"}],
            None,
        )
        self.assertEqual(len(fixtures), 1)
        self.assertEqual(fixtures[0]["universe"], 1)
        self.assertEqual(fixtures[0]["start_addr"], 512 - 7 + 1)

    def test_non_finite_coordinates_fall_back_to_defaults(self) -> None:
        fixtures = app.normalize_fixtures(
            [{
                "start_addr": 1,
                "mode": "RGB",
                "x": float("nan"),
                "y": float("inf"),
            }],
            None,
        )
        self.assertTrue(math.isfinite(fixtures[0]["x"]))
        self.assertTrue(math.isfinite(fixtures[0]["y"]))

    def test_non_finite_truss_height_falls_back(self) -> None:
        trusses = app.normalize_trusses([{"y": float("nan")}])
        self.assertTrue(math.isfinite(trusses[0]["y"]))

    def test_invalid_bands_fall_back_to_defaults(self) -> None:
        self.assertEqual(
            app.normalize_band([float("nan"), 100], (25.0, 150.0)),
            (25.0, 100.0),
        )
        self.assertEqual(
            app.normalize_band([200, 100], (25.0, 150.0)),
            (25.0, 150.0),
        )


class FixtureReplacementTests(unittest.TestCase):
    def test_removed_fixture_channels_are_pruned(self) -> None:
        rig = object.__new__(app.RigState)
        rig.fixtures = [{"universe": 1, "start_addr": 1, "mode": "RGB"}]
        rig.manual_channels = {(1, 1): 99, (1, 2): 88}
        rig.channels = {1: 10, 2: 20, 3: 30, 9: 90}
        rig.replace_fixtures([{"universe": 1, "start_addr": 2, "mode": "RGB"}])
        self.assertNotIn((1, 1), rig.manual_channels)
        self.assertEqual(rig.manual_channels[(1, 2)], 88)
        self.assertNotIn(1, rig.channels)
        self.assertEqual(rig.channels[2], 20)
        self.assertEqual(rig.channels[3], 30)
        self.assertEqual(rig.channels[9], 90)

    def test_channels_still_used_by_a_fixture_are_kept(self) -> None:
        rig = object.__new__(app.RigState)
        rig.fixtures = [{"universe": 1, "start_addr": 1, "mode": "RGB"}]
        rig.manual_channels = {(1, 1): 99}
        rig.channels = {1: 10}
        rig.replace_fixtures([{"universe": 1, "start_addr": 1, "mode": "DRGBW"}])
        self.assertEqual(rig.manual_channels[(1, 1)], 99)
        self.assertEqual(rig.channels[1], 10)


class VendorRouteTests(unittest.IsolatedAsyncioTestCase):
    async def test_serves_only_the_two_vendor_names(self) -> None:
        for name, media_type in (
            ("litegraph.min.js", "text/javascript"),
            ("litegraph.css", "text/css"),
        ):
            with self.subTest(name=name):
                response = await app.serve_vendor(name)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.media_type, media_type)
        for bad in (
            "../app.py",
            "..\\app.py",
            "%2e%2e%2fapp.py",
            "",
            "LICENSE-litegraph.txt",
            "litegraph.js",
        ):
            with self.subTest(name=bad):
                response = await app.serve_vendor(bad)
                self.assertEqual(response.status_code, 404)


class BlackoutUniverseClampTests(unittest.TestCase):
    def test_universe_is_clamped_to_the_supported_range(self) -> None:
        self.assertEqual(app.clamp_universe(0), 1)
        self.assertEqual(app.clamp_universe(1), 1)
        self.assertEqual(app.clamp_universe(4), 4)
        self.assertEqual(app.clamp_universe(99), 4)


class ConfigExportSideEffectTests(unittest.TestCase):
    def test_export_does_not_write_or_clear_the_error(self) -> None:
        rig = app.RigState()
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            with mock.patch.object(app, "CONFIG_FILE", path):
                rig.config_error = "previous failure"
                rig.persist_runtime_to_config(write_to_disk=False)
                self.assertFalse(path.exists())
                self.assertEqual(rig.config_error, "previous failure")

                rig.persist_runtime_to_config()
                self.assertTrue(path.exists())
                self.assertIsNone(rig.config_error)


class SendFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_failed_send_closes_socket_and_clears_link(self) -> None:
        class FakeWs:
            def __init__(self) -> None:
                self.closed = asyncio.Event()

            async def send(self, message: str) -> None:
                raise RuntimeError("boom")

            async def close(self) -> None:
                self.closed.set()

        bridge = app.QlcBridge()
        fake = FakeWs()
        bridge.ws = fake
        original = app.state.qlc_connected
        try:
            app.state.qlc_connected = True
            ok = await bridge.send_raw("test")
            self.assertFalse(ok)
            self.assertIsNone(bridge.ws)
            self.assertFalse(app.state.qlc_connected)
            await asyncio.sleep(0.01)
            self.assertTrue(fake.closed.is_set())
        finally:
            app.state.qlc_connected = original

    async def test_send_timeout_closes_socket(self) -> None:
        class SlowWs:
            def __init__(self) -> None:
                self.closed = asyncio.Event()

            async def send(self, message: str) -> None:
                await asyncio.sleep(5)

            async def close(self) -> None:
                self.closed.set()

        bridge = app.QlcBridge()
        fake = SlowWs()
        bridge.ws = fake
        original = app.state.qlc_connected
        try:
            app.state.qlc_connected = True
            with mock.patch.object(app, "QLC_SEND_TIMEOUT_SEC", 0.01):
                ok = await bridge.send_raw("test")
            self.assertFalse(ok)
            await asyncio.sleep(0.01)
            self.assertTrue(fake.closed.is_set())
        finally:
            app.state.qlc_connected = original


class ApiBlackoutClampTests(unittest.IsolatedAsyncioTestCase):
    async def test_blackout_targets_a_clamped_universe(self) -> None:
        captured: list[list[tuple[int, int]]] = []

        async def fake_set_channels(updates, force: bool = False) -> None:
            captured.append(list(updates))

        original_enabled = app.state.audio_enabled
        original_flag = app.state.audio_paused_by_blackout
        original_manual = dict(app.state.manual_channels)
        try:
            with mock.patch.object(app.qlc, "set_channels", fake_set_channels), \
                    mock.patch.object(app.ui_hub, "broadcast", mock.AsyncMock()):
                first = await app.api_blackout(0)
                second = await app.api_blackout(99)
            self.assertEqual(first["universe"], 1)
            self.assertEqual(second["universe"], 4)
            self.assertEqual(captured[0][0][0], 1)
            self.assertEqual(captured[1][0][0], (4 - 1) * 512 + 1)
            self.assertTrue(all(1 <= ch <= 2048 for batch in captured for ch, _ in batch))
        finally:
            app.state.audio_enabled = original_enabled
            app.state.audio_paused_by_blackout = original_flag
            app.state.manual_channels = original_manual

    async def test_blackout_zeroes_raw_dmx_channels(self) -> None:
        captured: list[list[tuple[int, int]]] = []

        async def fake_set_channels(updates, force: bool = False) -> None:
            captured.append(list(updates))

        original_enabled = app.state.audio_enabled
        original_flag = app.state.audio_paused_by_blackout
        original_manual = dict(app.state.manual_channels)
        original_raw = set(app.state.nodes.raw_written)
        try:
            app.state.nodes.raw_written = {812}
            with mock.patch.object(app.qlc, "set_channels", fake_set_channels), \
                    mock.patch.object(app.ui_hub, "broadcast", mock.AsyncMock()):
                result = await app.api_blackout(2)
            self.assertEqual(result["universe"], 2)
            self.assertIn((812, 0), captured[0])
            self.assertEqual(app.state.nodes.raw_written, set())
        finally:
            app.state.audio_enabled = original_enabled
            app.state.audio_paused_by_blackout = original_flag
            app.state.manual_channels = original_manual
            app.state.nodes.raw_written = original_raw


class NodeGoldenTests(unittest.TestCase):
    """Golden reference: the refactor must not change any DMX byte."""

    _ATTRS = (
        "min_brightness", "max_brightness", "kick_boost", "audio_mode",
        "color_floor_r", "color_floor_g", "color_floor_b", "white_channel_max",
        "mh_pan_range", "mh_tilt_range", "bass", "mid", "high", "beat", "presence",
    )

    def setUp(self) -> None:
        self._saved = {name: getattr(app.state, name) for name in self._ATTRS}
        app.state.min_brightness = 0.30
        app.state.max_brightness = 0.72
        app.state.kick_boost = 0.35
        app.state.color_floor_r = 0.45
        app.state.color_floor_g = 0.35
        app.state.color_floor_b = 0.45
        app.state.white_channel_max = 0

        def fx(mode, universe, addr):
            return {
                "id": f"{mode}_{universe}_{addr}",
                "label": "test",
                "universe": universe,
                "start_addr": addr,
                "mode": mode,
                "truss_id": "t",
                "x": 0.5,
                "y": 0.2,
                "audio_sync": True,
            }

        self.fixtures = [
            fx("RGB", 1, 1),
            fx("DRGBW", 1, 10),
            fx("MOVING", 2, 1),
        ]
        self.appendix = fx("DRGBW", 2, 20)
        self.grid = [
            (audio_mode, bass, mid, high, beat, presence)
            for audio_mode in ("full", "bass_pulse")
            for bass in (0.0, 0.6)
            for mid in (0.1, 0.8)
            for high in (0.2, 0.9)
            for beat in (0.0, 0.7)
            for presence in (0.5, 1.0)
        ]
        self.phases = (0.0, 0.7, 2.1)

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            setattr(app.state, name, value)

    @staticmethod
    def _clamp(channels):
        return [(ch, max(0, min(255, int(val)))) for ch, val in channels]

    def _set_state(self, audio_mode, bass, mid, high, beat, presence) -> None:
        app.state.audio_mode = audio_mode
        app.state.bass = bass
        app.state.mid = mid
        app.state.high = high
        app.state.beat = beat
        app.state.presence = presence

    def test_refactored_compute_fixture_channels_matches_legacy(self) -> None:
        checked = 0
        for combo in self.grid:
            self._set_state(*combo)
            for index, fx in enumerate(self.fixtures + [self.appendix]):
                for phase in self.phases:
                    expected = self._clamp(_legacy_compute_fixture_channels(fx, index, phase))
                    actual = self._clamp(app.compute_fixture_channels(fx, index, phase))
                    self.assertEqual(actual, expected, msg=(combo, index, phase))
                    checked += 1
        self.assertEqual(checked, 2 * 2 * 2 * 2 * 2 * 2 * 4 * 3)

    def test_current_look_node_graph_matches_legacy(self) -> None:
        compiled = nodegraph.compile_graph(nodegraph.STARTER_GRAPH)
        for combo in self.grid:
            self._set_state(*combo)
            for index, fx in enumerate(self.fixtures + [self.appendix]):
                for phase in self.phases:
                    ctx = SimpleNamespace(
                        now=0.0, dt=0.0, resumed=False,
                        bass=app.state.bass, mid=app.state.mid, high=app.state.high,
                        beat=app.state.beat, presence=app.state.presence,
                        beat_count=0, fixtures=[(index, fx)], buttons={},
                        look=lambda f, i: app.current_look_values(f, i, phase),
                        max_flash_hz=3.0, rng=random.Random(1),
                    )
                    expected = self._clamp(_legacy_compute_fixture_channels(fx, index, phase))
                    actual = self._clamp(compiled.frame(ctx))
                    self.assertEqual(actual, expected, msg=(combo, index, phase))


class NodeGlueTests(unittest.TestCase):
    _ATTRS = (
        "min_brightness", "max_brightness", "kick_boost", "audio_mode",
        "color_floor_r", "color_floor_g", "color_floor_b", "white_channel_max",
        "mh_pan_range", "mh_tilt_range", "bass", "mid", "high", "beat", "presence",
        "audio_enabled",
    )
    _RUNTIME_ATTRS = (
        "enabled", "fault", "graph", "graph_rev", "compiled", "guard", "path",
        "raw_written",
    )

    def setUp(self) -> None:
        self._saved = {name: getattr(app.state, name) for name in self._ATTRS}
        self._runtime_saved = {
            name: getattr(app.state.nodes, name) for name in self._RUNTIME_ATTRS
        }
        app.state.min_brightness = 0.30
        app.state.max_brightness = 0.72
        app.state.kick_boost = 0.35
        app.state.color_floor_r = 0.45
        app.state.color_floor_g = 0.35
        app.state.color_floor_b = 0.45
        app.state.white_channel_max = 0
        app.state.mh_pan_range = 75
        app.state.mh_tilt_range = 52
        app.state.audio_mode = "full"
        app.state.bass = 0.4
        app.state.mid = 0.3
        app.state.high = 0.2
        app.state.beat = 0.1
        app.state.presence = 0.9
        app.state.audio_enabled = True
        app.state.nodes.enabled = False
        app.state.nodes.fault = None
        app.state.nodes.compiled = self._runtime_saved["compiled"]
        app.state.nodes.graph = self._runtime_saved["graph"]

    def tearDown(self) -> None:
        for name, value in self._saved.items():
            setattr(app.state, name, value)
        for name, value in self._runtime_saved.items():
            setattr(app.state.nodes, name, value)

    def _legacy_all(self, phase=0.0):
        updates = []
        for idx, fx in enumerate(app.state.fixtures):
            if fx.get("audio_sync", True):
                updates.extend(_legacy_compute_fixture_channels(fx, idx, phase))
        return updates

    def test_nodes_off_by_default(self) -> None:
        self.assertFalse(app.state.nodes.enabled)

    def test_default_config_has_nodes_section(self) -> None:
        self.assertEqual(
            app.DEFAULT_CONFIG["nodes"],
            {
                "enable_on_start": False,
                "max_flash_hz": 3.0,
                "guard_raw_dmx": True,
            },
        )

    def test_nodes_off_matches_legacy_engine(self) -> None:
        updates = app.build_engine_updates(100.0, 0.0)
        self.assertEqual(updates, self._legacy_all())

    def test_nodes_on_starter_graph_matches_legacy_engine(self) -> None:
        app.state.nodes.enabled = True
        app.state.nodes.fault = None
        app.state.nodes.compiled = nodegraph.compile_graph(nodegraph.STARTER_GRAPH)
        app.state.nodes.graph = app.state.nodes.compiled.graph
        updates = app.build_engine_updates(100.0, 0.0)
        self.assertEqual(updates, self._legacy_all())

    def test_blackout_returns_empty_even_with_nodes_on(self) -> None:
        app.state.nodes.enabled = True
        app.state.nodes.fault = None
        app.state.nodes.compiled = nodegraph.compile_graph(nodegraph.STARTER_GRAPH)
        app.state.audio_enabled = False
        self.assertEqual(app.build_engine_updates(100.0, 0.0), [])

    def test_fault_falls_back_in_the_same_call_and_latches(self) -> None:
        app.state.nodes.enabled = True
        app.state.nodes.fault = None
        app.state.nodes.compiled = nodegraph.compile_graph(nodegraph.STARTER_GRAPH)
        buf = io.StringIO()
        with mock.patch.object(app.state.nodes, "frame", side_effect=RuntimeError("boom")):
            with redirect_stdout(buf):
                first = app.build_engine_updates(100.0, 0.0)
        self.assertEqual(first, self._legacy_all())
        self.assertEqual(app.state.nodes.fault, "boom")
        self.assertIn("[Nodes] Fault: boom", buf.getvalue())
        buf = io.StringIO()
        with redirect_stdout(buf):
            second = app.build_engine_updates(100.02, 0.0)
        self.assertEqual(second, self._legacy_all())
        self.assertEqual(buf.getvalue(), "")  # already latched: print once

        app.state.nodes.set_enabled(False)
        app.state.nodes.set_enabled(True)
        self.assertIsNone(app.state.nodes.fault)
        with mock.patch.object(app.state.nodes, "frame", return_value=[(1, 77)]):
            self.assertEqual(app.build_engine_updates(101.0, 0.0), [(1, 77)])

    def test_returned_list_is_fresh_each_call(self) -> None:
        first = app.build_engine_updates(100.0, 0.0)
        second = app.build_engine_updates(100.02, 0.0)
        self.assertEqual(first, second)
        self.assertIsNot(first, second)

    def _dmx_graph(self):
        return {
            "version": 1,
            "nodes": [
                {"id": 1, "type": "input.value", "params": {"value": 1.0}},
                {"id": 2, "type": "dmx.select", "params": {
                    "universe": "4", "channel": "500",
                    "limit_from": 1, "limit_to": 512,
                }},
                {"id": 3, "type": "output.dmx"},
            ],
            "links": [
                {"from": [1, 0], "to": [3, 0]},
                {"from": [2, 0], "to": [3, 1]},
            ],
        }

    def _install_dmx(self):
        compiled = nodegraph.compile_graph(self._dmx_graph())
        app.state.nodes.compiled = compiled
        app.state.nodes.graph = compiled.graph
        app.state.nodes.enabled = True
        app.state.nodes.fault = None
        app.state.nodes.raw_written = set()
        app.state.nodes._fixtures_obj = None

    def test_nodes_off_releases_raw_dmx_once(self) -> None:
        self._install_dmx()
        first = dict(app.build_engine_updates(100.0, 0.0))
        self.assertEqual(first[2036], 255)
        app.state.nodes.enabled = False
        second = dict(app.build_engine_updates(100.02, 0.0))
        self.assertEqual(second[2036], 0)
        third = dict(app.build_engine_updates(100.04, 0.0))
        self.assertNotIn(2036, third)

    def test_fault_releases_raw_dmx_once(self) -> None:
        self._install_dmx()
        self.assertEqual(dict(app.build_engine_updates(100.0, 0.0))[2036], 255)
        app.state.nodes.fault = "boom"
        second = dict(app.build_engine_updates(100.02, 0.0))
        self.assertEqual(second[2036], 0)
        third = dict(app.build_engine_updates(100.04, 0.0))
        self.assertNotIn(2036, third)

    def test_engine_keys_include_raw_dmx_channels(self) -> None:
        self._install_dmx()
        self.assertIn((4, 500), app.state.engine_channel_keys())
        app.build_engine_updates(100.0, 0.0)
        self.assertIn((4, 500), app.state.engine_channel_keys())

    def test_uploaded_config_keeps_the_running_nodes_section(self) -> None:
        config = copy.deepcopy(app.DEFAULT_CONFIG)
        config["nodes"] = {"enable_on_start": True, "max_flash_hz": 7.5}
        with tempfile.TemporaryDirectory() as tmp:
            nodes_path = Path(tmp) / "nodes.json"
            with mock.patch.object(app, "ensure_config_file", return_value=copy.deepcopy(config)), \
                    mock.patch.object(app, "CONFIG_FILE", Path(tmp) / "config.json"), \
                    mock.patch.object(app, "PRESETS_FILE", Path(tmp) / "presets.json"), \
                    mock.patch.object(app, "NODES_FILE", nodes_path):
                with redirect_stdout(io.StringIO()):
                    fresh = app.RigState()
                self.assertTrue(fresh.nodes.enabled)
                self.assertEqual(fresh.nodes.max_flash_hz, 7.5)
                for uploaded in (
                    {"nodes": {"enable_on_start": False, "max_flash_hz": 1.0}},
                    {"lighting": {"min_brightness": 0.31}},
                ):
                    ok, err = fresh.apply_uploaded_config(uploaded, persist_to_disk=False)
                    self.assertTrue(ok, err)
                    self.assertTrue(fresh.nodes.enabled)
                    self.assertEqual(fresh.nodes.max_flash_hz, 7.5)
                    self.assertEqual(
                        fresh.config["nodes"],
                        {"enable_on_start": True, "max_flash_hz": 7.5},
                    )
                self.assertFalse(nodes_path.exists())


class NodeSnapshotAndTelemetryTests(unittest.IsolatedAsyncioTestCase):
    def test_snapshot_carries_nodes_blob(self) -> None:
        nodes = app.get_full_snapshot()["nodes"]
        self.assertEqual(
            set(nodes),
            {"enabled", "fault", "guard_active", "graph", "graph_rev", "catalog", "max_flash_hz"},
        )
        self.assertIsInstance(nodes["catalog"], list)
        self.assertIn("input.current_look", {entry["type"] for entry in nodes["catalog"]})
        self.assertEqual(nodes["graph_rev"], app.state.nodes.graph_rev)
        self.assertEqual(nodes["graph"], app.state.nodes.graph)
        self.assertEqual(nodes["max_flash_hz"], app.state.nodes.max_flash_hz)

    async def test_telemetry_carries_small_node_fields(self) -> None:
        payloads: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            payloads.append(payload)

        original = app.ui_hub.broadcast
        try:
            app.ui_hub.broadcast = fake_broadcast  # type: ignore[method-assign]
            task = asyncio.create_task(app.telemetry_loop())
            await asyncio.sleep(0.12)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        finally:
            app.ui_hub.broadcast = original  # type: ignore[method-assign]
        self.assertTrue(payloads)
        for payload in payloads:
            self.assertIn("nodes_enabled", payload)
            self.assertIn("nodes_fault", payload)
            self.assertIn("nodes_guard", payload)
            self.assertNotIn("nodes", payload)


class NodeWsMessageTests(unittest.IsolatedAsyncioTestCase):
    class FakeWs:
        def __init__(self, messages: list[str]) -> None:
            self.inbox = list(messages)
            self.sent: list[dict] = []

        async def accept(self) -> None:
            pass

        async def send_text(self, text: str) -> None:
            self.sent.append(json.loads(text))

        async def receive_text(self) -> str:
            if self.inbox:
                return self.inbox.pop(0)
            raise app.WebSocketDisconnect()

    def setUp(self) -> None:
        self.rt = app.state.nodes
        self.saved = {name: getattr(self.rt, name) for name in
                      ("enabled", "fault", "graph", "graph_rev", "compiled", "guard", "path")}
        self.rt.path = None
        self.rt.enabled = False
        self.rt.fault = None
        self.rt.graph = nodegraph.STARTER_GRAPH
        self.rt.compiled = nodegraph.compile_graph(nodegraph.STARTER_GRAPH)

    def tearDown(self) -> None:
        for name, value in self.saved.items():
            setattr(self.rt, name, value)

    async def _run(self, *messages: dict) -> "NodeWsMessageTests.FakeWs":
        ws = self.FakeWs([json.dumps(m) for m in messages])
        await app.dashboard_ws(ws)
        return ws

    @staticmethod
    def _of_type(ws, mtype):
        return [msg for msg in ws.sent if msg.get("type") == mtype]

    async def test_invalid_graph_replies_false_and_does_not_raise(self) -> None:
        bad = {"version": 1, "nodes": [{"id": 1, "type": "no.such.type"}], "links": []}
        ws = await self._run({"type": "set_node_graph", "graph": bad})
        results = self._of_type(ws, "node_graph_result")
        self.assertEqual(len(results), 1)
        self.assertFalse(results[0]["ok"])
        self.assertIn("unknown", results[0]["error"])
        self.assertEqual(results[0]["graph_rev"], self.rt.graph_rev)

    async def test_bad_graph_field_does_not_escape_the_handler(self) -> None:
        ws = await self._run({"type": "set_node_graph", "graph": "not-a-graph"})
        self.assertFalse(self._of_type(ws, "node_graph_result")[0]["ok"])

    async def test_set_graph_rev_rules_and_broadcast(self) -> None:
        other = self.FakeWs([])
        await app.ui_hub.connect(other)
        rev = self.rt.graph_rev
        good = {"version": 1, "nodes": [
            {"id": 1, "type": "input.value", "params": {"value": 0.5}},
            {"id": 2, "type": "output.light", "params": {"target": "all"}},
        ], "links": [{"from": [1, 0], "to": [2, 0]}]}
        try:
            ws = await self._run(
                {"type": "set_node_graph", "graph": good},
                {"type": "get_node_graph"},
            )
        finally:
            app.ui_hub.disconnect(other)
        results = self._of_type(ws, "node_graph_result")
        self.assertTrue(results[0]["ok"])
        self.assertIsNone(results[0]["error"])
        self.assertEqual(results[0]["graph_rev"], rev + 1)
        self.assertEqual(self.rt.graph_rev, rev + 1)
        changed = self._of_type(other, "node_graph_changed")
        self.assertEqual(changed, [{"type": "node_graph_changed", "graph_rev": rev + 1}])
        graph_reply = self._of_type(ws, "node_graph")
        self.assertEqual(graph_reply[0]["graph"], self.rt.graph)
        self.assertEqual(graph_reply[0]["graph_rev"], rev + 1)

    async def test_set_param_updates_graph_and_broadcasts_without_rev(self) -> None:
        self.rt.set_graph(
            {"version": 1, "nodes": [
                {"id": 1, "type": "input.value", "params": {"value": 0.5}},
                {"id": 2, "type": "output.light", "params": {"target": "all"}},
            ], "links": [{"from": [1, 0], "to": [2, 0]}]}
        )
        rev = self.rt.graph_rev
        other = self.FakeWs([])
        await app.ui_hub.connect(other)
        try:
            ws = await self._run(
                {"type": "set_node_param", "id": 1, "key": "value", "value": 0.25},
                {"type": "get_node_graph"},
            )
        finally:
            app.ui_hub.disconnect(other)
        self.assertEqual(self._of_type(ws, "node_graph_result"), [])
        self.assertEqual(self._of_type(other, "node_param"),
                         [{"type": "node_param", "id": 1, "key": "value", "value": 0.25}])
        self.assertEqual(self.rt.graph_rev, rev)
        self.assertEqual(self.rt.graph["nodes"][0]["params"]["value"], 0.25)

    async def test_invalid_param_replies_false(self) -> None:
        ws = await self._run(
            {"type": "set_node_param", "id": 1, "key": "value", "value": "hot"},
            {"type": "set_node_param", "id": 99, "key": "value", "value": 1.0},
        )
        results = self._of_type(ws, "node_graph_result")
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r["ok"] for r in results))
        self.assertTrue(all("error" in r for r in results))

    async def test_set_nodes_enabled_toggles(self) -> None:
        ws = await self._run({"type": "set_nodes_enabled", "enabled": True})
        self.assertTrue(self.rt.enabled)
        self.assertEqual(self._of_type(ws, "node_graph_result"), [])

    async def test_node_button_down_and_up(self) -> None:
        other = self.FakeWs([])
        await app.ui_hub.connect(other)
        try:
            ws = await self._run(
                {"type": "node_button", "id": 7, "down": True},
                {"type": "node_button", "id": 7, "down": False},
                {"type": "get_node_graph"},
            )
        finally:
            app.ui_hub.disconnect(other)
        self.assertEqual(self.rt.buttons, {7: False})
        self.assertEqual(len(self._of_type(ws, "node_graph")), 1)

    async def test_node_button_bad_fields_reply_false(self) -> None:
        ws = await self._run(
            {"type": "node_button", "id": "7", "down": True},
            {"type": "node_button", "id": 7, "down": "yes"},
        )
        results = self._of_type(ws, "node_graph_result")
        self.assertEqual(len(results), 2)
        self.assertTrue(all(not r["ok"] for r in results))

    async def test_set_graph_releases_held_buttons(self) -> None:
        self.rt.buttons[7] = True
        good = {"version": 1, "nodes": [
            {"id": 1, "type": "input.value", "params": {"value": 0.5}},
            {"id": 2, "type": "output.light", "params": {"target": "all"}},
        ], "links": [{"from": [1, 0], "to": [2, 0]}]}
        ws = await self._run({"type": "set_node_graph", "graph": good})
        self.assertTrue(self._of_type(ws, "node_graph_result")[0]["ok"])
        self.assertEqual(self.rt.buttons, {})

    async def test_last_client_disconnect_releases_held_buttons(self) -> None:
        self.rt.buttons[7] = True
        await self._run()
        self.assertEqual(self.rt.buttons, {})
        self.assertFalse(app.ui_hub.clients)


def _legacy_compute_fixture_channels(fx: dict, index: int, phase: float) -> list[tuple[int, int]]:
    """Verbatim copy of the pre-refactor app.compute_fixture_channels."""
    offset = (int(fx["universe"]) - 1) * 512
    base = offset + int(fx["start_addr"])
    mode = fx.get("mode", "DRGBW")

    low = max(0.0, min(0.90, state.min_brightness))
    high = max(low + 0.05, min(1.0, state.max_brightness))
    span = high - low

    if state.audio_mode == "bass_pulse":
        lift = min(1.0, state.beat * state.kick_boost * 1.6 + state.bass * 0.25)
    else:
        lift = min(1.0, state.bass * 0.45 + state.beat * state.kick_boost)

    brightness = (low + lift * span) * state.presence
    dim = int(max(0, min(255, round(brightness * 255))))

    spatial_shift = 0.88 + 0.12 * ((index % 2) * 2 - 1)
    r_mix = state.color_floor_r + (1.0 - state.color_floor_r) * (state.bass * (1.0 if index % 2 == 0 else 0.85))
    g_mix = state.color_floor_g + (1.0 - state.color_floor_g) * (state.mid * spatial_shift)
    b_mix = state.color_floor_b + (1.0 - state.color_floor_b) * (state.high * (0.85 if index % 2 == 0 else 1.0))

    if mode == "RGB":
        return [
            (base, int(round(r_mix * dim))),
            (base + 1, int(round(g_mix * dim))),
            (base + 2, int(round(b_mix * dim))),
        ]

    r = int(min(255, round(r_mix * 255)))
    g = int(min(255, round(g_mix * 255)))
    b = int(min(255, round(b_mix * 255)))
    w = int(max(0, min(state.white_channel_max, round(state.beat * state.white_channel_max))))

    if mode == "MOVING":
        energy = max(0.10, state.mid * 0.55 + state.bass * 0.25)
        direction = 1 if index % 2 == 0 else -1
        pan = int(128 + direction * state.mh_pan_range * energy * math.sin(phase + index * 1.1))
        tilt = int(140 + state.mh_tilt_range * math.cos(phase * 0.7 + index * 0.85) - state.bass * 20)
        return [
            (base, max(0, min(255, pan))),
            (base + 1, max(0, min(255, tilt))),
            (base + 2, dim),
            (base + 3, r),
            (base + 4, g),
            (base + 5, b),
            (base + 6, w),
        ]

    return [
        (base, dim),
        (base + 1, r),
        (base + 2, g),
        (base + 3, b),
        (base + 4, w),
    ]


class DashboardWsCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_bad_json_disconnects_the_client(self) -> None:
        class FakeWs:
            async def accept(self) -> None:
                pass

            async def send_text(self, text: str) -> None:
                pass

            async def receive_text(self) -> str:
                return "not-json"

        ws = FakeWs()
        await app.dashboard_ws(ws)
        self.assertNotIn(ws, app.ui_hub.clients)


if __name__ == "__main__":
    unittest.main()
