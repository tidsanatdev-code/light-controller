"""Pure-logic tests for QLC+ Simple Desk read-back and edit adoption."""

from __future__ import annotations

import asyncio
import io
import math
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

import app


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
