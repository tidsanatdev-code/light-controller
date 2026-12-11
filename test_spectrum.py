"""Tests for the pure EQ spectrum math and its thin app wiring."""

from __future__ import annotations

import asyncio
import math
import unittest

import numpy as np

import app
import spectrum


def tone(freq: float, rate: int = 48000, seconds: float = spectrum.WINDOW_SAMPLES / 48000) -> np.ndarray:
    t = np.arange(int(rate * seconds)) / rate
    return np.sin(2.0 * np.pi * freq * t)


def expected_bin(
    freq: float,
    rate: int = 48000,
    n_bins: int = 96,
    min_hz: float = spectrum.MIN_HZ,
    max_hz: float = spectrum.MAX_HZ,
) -> int:
    top = min(max_hz, 0.98 * rate / 2.0)
    position = math.log(freq / min_hz) / math.log(top / min_hz) * n_bins
    return min(n_bins - 1, max(0, int(math.floor(position))))


class SpectrumBinsTests(unittest.TestCase):
    def test_1khz_sine_is_loudest_near_expected_bin(self) -> None:
        bins = spectrum.compute_spectrum_bins(tone(1000.0), 48000)
        self.assertEqual(len(bins), 96)
        self.assertLessEqual(abs(int(np.argmax(bins)) - expected_bin(1000.0)), 1)

    def test_100hz_sine_lands_in_the_bass_region(self) -> None:
        bins = spectrum.compute_spectrum_bins(tone(100.0), 48000)
        loudest = int(np.argmax(bins))
        self.assertLessEqual(abs(loudest - expected_bin(100.0)), 1)
        edges = np.geomspace(spectrum.MIN_HZ, spectrum.MAX_HZ, 97)
        centre = math.sqrt(float(edges[loudest]) * float(edges[loudest + 1]))
        self.assertLess(centre, 150.0)
        # The interpolation path must not leave the bass empty.
        self.assertEqual(sum(1 for value in bins[:10] if value > 0) >= 1, True)

    def test_silence_is_all_zeros(self) -> None:
        self.assertEqual(spectrum.compute_spectrum_bins(np.zeros(4096), 48000), [0] * 96)

    def test_output_length_matches_requested_bins(self) -> None:
        for count in (32, 64, 96, 160):
            self.assertEqual(len(spectrum.compute_spectrum_bins(tone(440.0), 48000, n_bins=count)), count)

    def test_values_are_ints_in_byte_range(self) -> None:
        samples = tone(440.0) + 0.2 * np.random.default_rng(4).standard_normal(spectrum.WINDOW_SAMPLES)
        bins = spectrum.compute_spectrum_bins(samples, 48000)
        self.assertTrue(all(type(value) is int for value in bins))
        self.assertTrue(all(0 <= value <= 255 for value in bins))
        self.assertGreater(max(bins), 0)

    def test_44100hz_works_and_top_edge_respects_nyquist(self) -> None:
        bins = spectrum.compute_spectrum_bins(tone(1000.0, rate=44100), 44100)
        self.assertLessEqual(abs(int(np.argmax(bins)) - expected_bin(1000.0, rate=44100)), 1)
        # At 8 kHz the 0.98*Nyquist ceiling is 3920 Hz, so 3.8 kHz is the
        # top-most real bin instead of landing near the middle of a 20 kHz axis.
        narrow = spectrum.compute_spectrum_bins(tone(3800.0, rate=8000), 8000)
        self.assertLessEqual(abs(int(np.argmax(narrow)) - expected_bin(3800.0, rate=8000)), 1)
        self.assertGreaterEqual(int(np.argmax(narrow)), 94)

    def test_empty_and_nan_input_does_not_crash(self) -> None:
        self.assertEqual(spectrum.compute_spectrum_bins([], 48000), [0] * 96)
        self.assertEqual(spectrum.compute_spectrum_bins(None, 48000), [0] * 96)
        self.assertEqual(
            spectrum.compute_spectrum_bins([float("nan")] * 4096, 48000),
            [0] * 96,
        )
        self.assertEqual(spectrum.compute_spectrum_bins([0.0, 1.0], 0), [0] * 96)

    def test_full_scale_sine_approaches_full_byte(self) -> None:
        bins = spectrum.compute_spectrum_bins(tone(1000.0), 48000)
        self.assertGreaterEqual(max(bins), 240)


class SpectrumConfigTests(unittest.TestCase):
    def test_defaults_match_the_spec(self) -> None:
        self.assertEqual(
            spectrum.normalize_config(None),
            {"bins": 96, "tilt_db_per_oct": 3.0, "floor_db": -90.0},
        )
        self.assertEqual(spectrum.normalize_config("nope"), spectrum.DEFAULT_CONFIG)

    def test_values_are_clamped(self) -> None:
        high = spectrum.normalize_config(
            {"bins": 1000, "tilt_db_per_oct": 100, "floor_db": -500}
        )
        self.assertEqual(high, {"bins": 160, "tilt_db_per_oct": 12.0, "floor_db": -120.0})
        low = spectrum.normalize_config(
            {"bins": 1, "tilt_db_per_oct": -100, "floor_db": 10}
        )
        self.assertEqual(low, {"bins": 32, "tilt_db_per_oct": -6.0, "floor_db": -20.0})

    def test_snapshot_exposes_spectrum_config_and_bands(self) -> None:
        snapshot = app.get_full_snapshot()
        cfg = snapshot["spectrum_cfg"]
        self.assertEqual(set(cfg), {"bins", "min_hz", "max_hz", "floor_db"})
        self.assertEqual(cfg["bins"], app.state.spectrum_config["bins"])
        self.assertEqual(cfg["min_hz"], spectrum.MIN_HZ)
        self.assertEqual(cfg["max_hz"], spectrum.MAX_HZ)
        self.assertEqual(cfg["floor_db"], app.state.spectrum_config["floor_db"])
        self.assertEqual(
            snapshot["bands"],
            {
                "bass_hz": list(app.state.bass_hz),
                "mid_hz": list(app.state.mid_hz),
                "high_hz": list(app.state.high_hz),
            },
        )

    def test_old_config_merge_keeps_spectrum_defaults(self) -> None:
        merged = app.deep_merge(app.DEFAULT_CONFIG, {"audio": {"bands": {}}})
        self.assertEqual(
            merged["audio"]["spectrum"],
            {"bins": 96, "tilt_db_per_oct": 3.0, "floor_db": -90.0},
        )


class SubscriptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.original = app.state.spectrum_wanted
        app.ui_hub.spectrum_clients.clear()
        app.state.spectrum_wanted = False

    def tearDown(self) -> None:
        app.ui_hub.spectrum_clients.clear()
        app.state.spectrum_wanted = self.original

    def test_each_connection_owns_its_subscription(self) -> None:
        first = object()
        second = object()
        app.ui_hub.set_spectrum(first, True)
        app.ui_hub.set_spectrum(first, True)
        self.assertTrue(app.state.spectrum_wanted)
        self.assertEqual(len(app.ui_hub.spectrum_clients), 1)
        app.ui_hub.set_spectrum(second, True)
        app.ui_hub.set_spectrum(first, False)
        self.assertTrue(app.state.spectrum_wanted)
        app.ui_hub.disconnect(second)
        self.assertFalse(app.state.spectrum_wanted)
        self.assertEqual(app.ui_hub.spectrum_clients, set())


class TelemetrySpectrumTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, wanted: bool, audio: bool, bins: tuple[int, ...], seconds: float) -> list[dict]:
        payloads: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            payloads.append(payload)

        original = app.ui_hub.broadcast
        original_wanted = app.state.spectrum_wanted
        original_bins = app.state.spectrum_bins
        original_audio = app.state.audio_enabled
        task = None
        try:
            app.ui_hub.broadcast = fake_broadcast  # type: ignore[method-assign]
            app.state.spectrum_wanted = wanted
            app.state.audio_enabled = audio
            app.state.spectrum_bins = bins
            task = asyncio.create_task(app.telemetry_loop())
            await asyncio.sleep(seconds)
        finally:
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            app.ui_hub.broadcast = original  # type: ignore[method-assign]
            app.state.spectrum_wanted = original_wanted
            app.state.spectrum_bins = original_bins
            app.state.audio_enabled = original_audio
        return payloads

    async def test_no_spectrum_key_without_subscribers(self) -> None:
        payloads = await self._run(False, True, (1, 2, 3), 0.14)
        self.assertGreater(len(payloads), 0)
        self.assertTrue(all("spectrum" not in payload for payload in payloads))

    async def test_spectrum_key_is_skipped_when_audio_is_off(self) -> None:
        payloads = await self._run(True, False, (1, 2, 3), 0.14)
        self.assertGreater(len(payloads), 0)
        self.assertTrue(all("spectrum" not in payload for payload in payloads))

    async def test_spectrum_is_sent_once_per_change(self) -> None:
        payloads: list[dict] = []

        async def fake_broadcast(payload: dict) -> None:
            payloads.append(payload)

        original = app.ui_hub.broadcast
        original_wanted = app.state.spectrum_wanted
        original_bins = app.state.spectrum_bins
        original_audio = app.state.audio_enabled
        task = None
        try:
            app.ui_hub.broadcast = fake_broadcast  # type: ignore[method-assign]
            app.state.spectrum_wanted = True
            app.state.audio_enabled = True
            app.state.spectrum_bins = (1, 2, 3)
            task = asyncio.create_task(app.telemetry_loop())
            await asyncio.sleep(0.14)
            first = [payload for payload in payloads if "spectrum" in payload]
            self.assertEqual(len(first), 1)
            self.assertEqual(first[0]["spectrum"], [1, 2, 3])

            marker = len(payloads)
            app.state.spectrum_bins = (4, 5, 6)
            await asyncio.sleep(0.14)
            changed = [payload for payload in payloads[marker:] if "spectrum" in payload]
            self.assertEqual(len(changed), 1)
            self.assertEqual(changed[0]["spectrum"], [4, 5, 6])
            self.assertEqual(len([p for p in payloads if "spectrum" in p]), 2)
        finally:
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            app.ui_hub.broadcast = original  # type: ignore[method-assign]
            app.state.spectrum_wanted = original_wanted
            app.state.spectrum_bins = original_bins
            app.state.audio_enabled = original_audio


if __name__ == "__main__":
    unittest.main()
