"""Optional ML music analysis (audio_ml.py) and its hooks in app.py.

No ML package is needed: the pure parts are tested directly and the model
backends are replaced by fakes.
"""

from __future__ import annotations

import math
import threading
import time
import unittest
from unittest import mock

import numpy as np

import app
import audio_ml


class ConfigTests(unittest.TestCase):
    def test_defaults(self):
        cfg = audio_ml.normalize_config(None)
        self.assertEqual(cfg["beat_tracker"], "auto")
        self.assertEqual(cfg["beat_source"], "auto")
        self.assertEqual(cfg["classifier"], "auto")
        self.assertEqual(cfg["device"], "cpu")
        self.assertFalse(cfg["scenes"]["enabled"])
        self.assertEqual(len(cfg["scenes"]["rules"]), len(audio_ml.DEFAULT_SCENE_RULES))

    def test_bad_values_fall_back(self):
        cfg = audio_ml.normalize_config({
            "beat_tracker": "nope",
            "beat_source": 3,
            "classifier": "PANNS",
            "classify_interval_sec": "x",
            "madmom_window_sec": 999,
            "scenes": {"enabled": True, "min_hold_sec": -5, "rules": "bad"},
        })
        self.assertEqual(cfg["beat_tracker"], "auto")
        self.assertEqual(cfg["beat_source"], "auto")
        self.assertEqual(cfg["classifier"], "panns")
        self.assertEqual(cfg["classify_interval_sec"], 2.0)
        self.assertEqual(cfg["madmom_window_sec"], 15.0)
        self.assertTrue(cfg["scenes"]["enabled"])
        self.assertEqual(cfg["scenes"]["min_hold_sec"], 0.0)
        self.assertEqual(cfg["scenes"]["rules"], [])

    def test_rules_keep_only_look_keys_and_need_something_to_apply(self):
        cfg = audio_ml.normalize_config({"scenes": {"rules": [
            {"name": "A", "look": {"kick_boost": 9, "fixtures": [], "audio_mode": "weird", "beam_spread": 40.6}},
            {"name": "empty", "labels_any": ["Music"]},
            {"preset": "Saved look", "labels_any": "Techno", "bpm_min": "120"},
            "junk",
        ]}})
        rules = cfg["scenes"]["rules"]
        self.assertEqual([r["name"] for r in rules], ["A", "Saved look"])
        self.assertEqual(rules[0]["look"], {"kick_boost": 1.5, "beam_spread": 41})
        self.assertEqual(rules[1]["labels_any"], ["Techno"])
        self.assertEqual(rules[1]["bpm_min"], 120.0)
        self.assertIsNone(rules[1]["bpm_max"])

    def test_cpu_threads_default_and_clamp(self):
        self.assertEqual(audio_ml.normalize_config(None)["cpu_threads"], 1)
        self.assertEqual(audio_ml.normalize_config({"cpu_threads": 99})["cpu_threads"], 16)
        self.assertEqual(audio_ml.normalize_config({"cpu_threads": 0})["cpu_threads"], 1)
        self.assertEqual(audio_ml.normalize_config({"cpu_threads": "x"})["cpu_threads"], 1)

    def test_limit_torch_caps_threads(self):
        calls = []

        class FakeTorch:
            def set_num_threads(self, n):
                calls.append(("intra", n))

            def set_num_interop_threads(self, n):
                raise RuntimeError("already started")  # must not escape

        audio_ml._limit_torch(FakeTorch(), 2)
        self.assertEqual(calls, [("intra", 2)])

    def test_openmp_pools_do_not_spin(self):
        import os
        self.assertIn("OMP_WAIT_POLICY", os.environ)

    def test_public_config(self):
        pub = audio_ml.public_config(audio_ml.normalize_config({"scenes": {"enabled": True}}))
        self.assertTrue(pub["scenes_enabled"])
        self.assertIn("Club", pub["scene_names"])


class ResamplerTests(unittest.TestCase):
    def test_chunked_matches_one_shot(self):
        rng = np.random.default_rng(1)
        x = rng.standard_normal(48000)
        whole = audio_ml.resample(x, 48000, 22050)
        stream = audio_ml.StreamResampler(48000, 22050)
        parts = []
        start = 0
        for size in [1, 7, 100, 1024, 3000, 513] * 20:
            if start >= x.size:
                break
            parts.append(stream.process(x[start:start + size]))
            start += size
        parts.append(stream.process(x[start:]))
        chunked = np.concatenate(parts)
        self.assertEqual(chunked.size, whole.size)
        np.testing.assert_allclose(chunked, whole, atol=1e-5)
        self.assertAlmostEqual(whole.size, 22050, delta=2)

    def test_tone_keeps_its_frequency_and_level(self):
        rate = 48000
        t = np.arange(rate) / rate
        out = audio_ml.resample(0.5 * np.sin(2 * math.pi * 1000.0 * t), rate, 16000)
        spectrum = np.abs(np.fft.rfft(out * np.hanning(out.size)))
        freqs = np.fft.rfftfreq(out.size, 1.0 / 16000)
        self.assertAlmostEqual(freqs[int(np.argmax(spectrum))], 1000.0, delta=2.0)
        self.assertAlmostEqual(float(np.max(np.abs(out[200:-200]))), 0.5, delta=0.02)

    def test_tone_above_new_nyquist_is_filtered(self):
        rate = 48000
        t = np.arange(rate) / rate
        out = audio_ml.resample(np.sin(2 * math.pi * 12000.0 * t), rate, 16000)
        self.assertLess(float(np.max(np.abs(out[200:-200]))), 0.05)

    def test_upsampling_and_passthrough(self):
        x = np.linspace(-1, 1, 1000)
        np.testing.assert_allclose(audio_ml.resample(x, 22050, 22050), x.astype(np.float32))
        up = audio_ml.resample(x, 16000, 32000)
        self.assertAlmostEqual(up.size, 2000, delta=2)


class AudioTapTests(unittest.TestCase):
    def test_read_since_and_latest(self):
        tap = audio_ml.AudioTap(seconds=1.0)
        tap.write(np.arange(100, dtype=np.float32), 1000, 5.0)
        # A new reader starts at "now": nothing old, reset flagged.
        data, cursor, rate, reset, _t = tap.read_since(None)
        self.assertTrue(reset)
        self.assertEqual(data.size, 0)
        self.assertEqual(rate, 1000)
        tap.write(np.arange(100, 250, dtype=np.float32), 1000, 5.15)
        data, cursor, _rate, reset, t_end = tap.read_since(cursor)
        self.assertFalse(reset)
        self.assertEqual(t_end, 5.15)
        np.testing.assert_array_equal(data, np.arange(100, 250, dtype=np.float32))
        data, cursor, _rate, reset, _t = tap.read_since(cursor)
        self.assertEqual(data.size, 0)
        latest, rate, t_end = tap.latest(0.05)
        np.testing.assert_array_equal(latest, np.arange(200, 250, dtype=np.float32))
        self.assertEqual(t_end, 5.15)

    def test_wraps_and_drops_what_it_cannot_hold(self):
        tap = audio_ml.AudioTap(seconds=0.1)  # 100 samples at 1 kHz
        tap.write(np.zeros(1, dtype=np.float32), 1000, 0.0)
        _data, cursor, _rate, _reset, _t = tap.read_since(None)
        tap.write(np.arange(250, dtype=np.float32), 1000, 1.0)
        data, cursor, _rate, reset, _t = tap.read_since(cursor)
        self.assertFalse(reset)
        np.testing.assert_array_equal(data, np.arange(150, 250, dtype=np.float32))
        tap.write(np.arange(250, 290, dtype=np.float32), 1000, 1.1)
        latest, _rate, _t = tap.latest(1.0)
        np.testing.assert_array_equal(latest, np.arange(190, 290, dtype=np.float32))

    def test_rate_change_resets_readers(self):
        tap = audio_ml.AudioTap(seconds=1.0)
        tap.write(np.ones(10), 1000, 0.0)
        _data, cursor, _rate, _reset, _t = tap.read_since(None)
        tap.write(np.ones(10), 2000, 0.1)
        data, _cursor, rate, reset, _t = tap.read_since(cursor)
        self.assertTrue(reset)
        self.assertEqual(rate, 2000)
        self.assertEqual(data.size, 0)


class BeatClockTests(unittest.TestCase):
    def test_bpm_from_times(self):
        self.assertIsNone(audio_ml.bpm_from_times([0.0, 0.5]))
        self.assertAlmostEqual(audio_ml.bpm_from_times([0.0, 0.5, 1.0, 1.5]), 120.0)

    def test_predicts_beats_and_downbeats(self):
        clock = audio_ml.BeatClock()
        times = [10.0 + 0.5 * i for i in range(8)]  # 120 BPM, last beat at 13.5
        positions = [1, 2, 3, 4, 1, 2, 3, 4]
        self.assertTrue(clock.update(times, positions, now=13.6))
        self.assertAlmostEqual(clock.bpm, 120.0)
        self.assertEqual(clock.poll(13.9), [])
        events = clock.poll(14.01)
        self.assertEqual(len(events), 1)
        due, downbeat, pos = events[0]
        self.assertAlmostEqual(due, 14.0)
        self.assertTrue(downbeat)
        self.assertEqual(pos, 1)
        self.assertEqual(clock.poll(14.2), [])
        due, downbeat, pos = clock.poll(14.5)[0]
        self.assertFalse(downbeat)
        self.assertEqual(pos, 2)

    def test_reanalysis_does_not_repeat_an_emitted_beat(self):
        clock = audio_ml.BeatClock()
        clock.update([10.0 + 0.5 * i for i in range(8)], None, now=13.6)
        self.assertEqual(len(clock.poll(14.0)), 1)
        # A new window places the same beat 10 ms later.
        clock.update([10.01 + 0.5 * i for i in range(9)], None, now=14.02)
        self.assertEqual(clock.poll(14.1), [])
        self.assertEqual(len(clock.poll(14.52)), 1)

    def test_stall_emits_one_beat_and_stale_grid_stops(self):
        clock = audio_ml.BeatClock()
        clock.update([0.0, 0.5, 1.0, 1.5], None, now=1.6)
        self.assertEqual(len(clock.poll(3.1)), 1)  # 2.0, 2.5, 3.0 due: one pulse
        self.assertEqual(clock.poll(3.2), [])
        self.assertEqual(clock.poll(10.0), [])  # nothing new for > STALE_SEC

    def test_rejects_implausible_tempo(self):
        clock = audio_ml.BeatClock()
        self.assertFalse(clock.update([0.0, 0.05, 0.1, 0.15], None, now=0.2))
        self.assertIsNone(clock.bpm)


class SceneTests(unittest.TestCase):
    RULES = audio_ml.normalize_config({"scenes": {"rules": [
        {"name": "Club", "labels_any": ["Techno"], "min_score": 0.2, "bpm_min": 110, "look": {"kick_boost": 0.6}},
        {"name": "Calm", "energy_max": 0.3, "look": {"kick_boost": 0.1}},
    ]}})["scenes"]["rules"]

    def test_rule_matches(self):
        club, calm = self.RULES
        self.assertTrue(audio_ml.rule_matches(club, {"techno": 0.5}, 124.0, 0.9))
        self.assertFalse(audio_ml.rule_matches(club, {"techno": 0.1}, 124.0, 0.9))
        self.assertFalse(audio_ml.rule_matches(club, {"techno": 0.5}, None, 0.9))
        self.assertFalse(audio_ml.rule_matches(club, {"techno": 0.5}, 90.0, 0.9))
        self.assertTrue(audio_ml.rule_matches(calm, {}, None, 0.2))
        self.assertFalse(audio_ml.rule_matches(calm, {}, None, 0.5))

    def test_confirm_then_hold(self):
        sel = audio_ml.SceneSelector()
        club_labels = {"techno": 0.5}

        def run(labels, energy, now):
            return sel.evaluate(self.RULES, labels, 124.0, energy, now, min_hold_sec=20.0, confirm_sec=4.0)

        self.assertIsNone(run(club_labels, 0.9, 0.0))
        self.assertEqual(sel.candidate, "Club")
        self.assertIsNone(run(club_labels, 0.9, 3.9))
        self.assertEqual(run(club_labels, 0.9, 4.0)["name"], "Club")
        self.assertEqual(sel.active, "Club")
        self.assertIsNone(run(club_labels, 0.9, 5.0))
        # Calm wins from 6 s, confirmed at 10 s, but Club must hold until 24 s.
        self.assertIsNone(run({}, 0.1, 6.0))
        self.assertIsNone(run({}, 0.1, 10.0))
        self.assertIsNone(run({}, 0.1, 23.9))
        self.assertEqual(run({}, 0.1, 24.0)["name"], "Calm")

    def test_flicker_resets_confirmation(self):
        sel = audio_ml.SceneSelector()
        args = dict(min_hold_sec=0.0, confirm_sec=4.0)
        sel.evaluate(self.RULES, {"techno": 0.5}, 124.0, 0.9, 0.0, **args)
        sel.evaluate(self.RULES, {}, 124.0, 0.5, 2.0, **args)  # nothing matches
        self.assertIsNone(sel.evaluate(self.RULES, {"techno": 0.5}, 124.0, 0.9, 4.5, **args))
        self.assertEqual(sel.evaluate(self.RULES, {"techno": 0.5}, 124.0, 0.9, 8.5, **args)["name"], "Club")

    def test_manual_hold(self):
        sel = audio_ml.SceneSelector()
        sel.hold(100.0)
        args = dict(min_hold_sec=20.0, confirm_sec=0.0)
        self.assertIsNone(sel.evaluate(self.RULES, {"techno": 0.5}, 124.0, 0.9, 110.0, **args))
        self.assertEqual(sel.evaluate(self.RULES, {"techno": 0.5}, 124.0, 0.9, 120.0, **args)["name"], "Club")


class FakeBeatBackend:
    """Stands in for BeatNet: a beat every 25 hops (0.5 s, 120 BPM), every
    4th one a downbeat."""

    rate = audio_ml.BEATNET_RATE
    hop = 441

    def __init__(self) -> None:
        self.frames = 0

    def step(self, frame):
        assert frame.size == self.hop
        self.frames += 1
        if self.frames % 25:
            return []
        return [(self.frames // 25) % 4 == 1]


class FakeTagger:
    rate = audio_ml.PANNS_RATE
    labels = ["Music", "Techno", "Speech"]

    def scores(self, samples):
        assert samples.size > 0
        return np.array([0.9, 0.6, 0.01])


class AnalyzerTests(unittest.TestCase):
    def make(self, **cfg):
        return audio_ml.MusicAnalyzer(audio_ml.normalize_config(cfg))

    def test_inert_until_started(self):
        music = self.make()
        music.feed(np.zeros(1024), 48000, 1.0)
        self.assertFalse(music.drives_beat(1.0))
        self.assertEqual(music.take_beats(1.0), [])
        status = music.status(1.0)
        self.assertEqual(status["beat"]["state"], "off")
        self.assertEqual(status["tags"]["state"], "off")
        self.assertIsNone(music.poll_scene(1.0))

    def test_energy_tracks_level(self):
        music = self.make()
        loud = 0.5 * np.ones(4800, dtype=np.float32)
        for i in range(50):
            music.feed(loud, 48000, i * 0.1)
        self.assertGreater(music.energy, 0.9)
        for i in range(30):
            music.feed(loud * 0.05, 48000, 5.0 + i * 0.1)
        self.assertLess(music.energy, 0.5)

    def test_missing_packages_report_unavailable(self):
        def missing(*_args, **_kwargs):
            raise audio_ml.BackendUnavailable("not installed")

        with mock.patch.object(audio_ml, "BeatNetBackend", missing), \
                mock.patch.object(audio_ml, "MadmomBackend", missing), \
                mock.patch.object(audio_ml, "PannsBackend", missing), \
                mock.patch.object(audio_ml, "YamnetBackend", missing):
            music = self.make()
            music.start()
            try:
                for worker in (music._beat_worker, music._tag_worker):
                    worker.thread.join(5.0)
                status = music.status(time.monotonic())
            finally:
                music.stop()
        self.assertEqual(status["beat"]["state"], "unavailable")
        self.assertEqual(status["tags"]["state"], "unavailable")
        self.assertIn("not installed", status["beat"]["error"])
        self.assertFalse(status["beat"]["driving"])

    def test_beatnet_stream_drives_beats(self):
        fake = FakeBeatBackend()
        with mock.patch.object(audio_ml, "BeatNetBackend", lambda _device, _threads=1: fake):
            music = self.make(beat_tracker="beatnet", classifier="off")
            music.start()
            try:
                deadline = time.monotonic() + 5.0
                while music.status(time.monotonic())["beat"]["state"] != "running":
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(0.01)
                block = 0.1 * np.ones(1024, dtype=np.float32)
                # Audio timeline that ends about "now", like live capture.
                clock = [time.monotonic() - 4.2]

                def feed_block():
                    clock[0] += 1024 / 48000
                    music.feed(block, 48000, clock[0])

                # Prime until the worker is consuming the stream.
                deadline = time.monotonic() + 5.0
                while fake.frames == 0:
                    self.assertLess(time.monotonic(), deadline)
                    feed_block()
                    time.sleep(0.02)
                base = fake.frames
                # 4 s of audio at 48 kHz in capture-sized blocks, fed in
                # groups the worker can keep up with (no backlog drop).
                blocks = 188
                for i in range(blocks):
                    feed_block()
                    if i % 10 == 9 or i == blocks - 1:
                        expected = base + int((i + 1) * 1024 * 22050 / 48000 / 441) - 2
                        deadline = time.monotonic() + 5.0
                        while fake.frames < expected and time.monotonic() < deadline:
                            time.sleep(0.005)
                status = music.status(time.monotonic())
                detected = list(music._detected)
                # Detections are late; the clock pulses the predicted beats.
                next_due = music._clock.next_time()
                early = music.take_beats(next_due - 0.01)
                on_time = music.take_beats(next_due + 0.001)
                again = music.take_beats(next_due + 0.002)
            finally:
                music.stop()
        self.assertGreaterEqual(fake.frames, base + 196)
        self.assertGreaterEqual(len(detected), 7)
        self.assertEqual(status["beat"]["backend"], "beatnet")
        self.assertEqual(status["beat"]["state"], "running")
        self.assertTrue(status["beat"]["driving"])
        # Detections are stamped on the audio timeline, so tempo is exact.
        self.assertAlmostEqual(status["beat"]["bpm"], 120.0, delta=0.5)
        intervals = np.diff([t for t, _p in detected])
        np.testing.assert_allclose(intervals, 0.5, atol=0.002)
        # Bar positions count from the last downbeat (every 4th beat).
        positions = [p for _t, p in detected]
        self.assertIn(1, positions)
        self.assertLessEqual(max(p for p in positions if p is not None), 4)
        self.assertEqual(early, [])
        self.assertEqual(len(on_time), 1)
        self.assertEqual(again, [])

    def test_detections_feed_the_clock(self):
        music = self.make()
        stop = threading.Event()
        now = time.monotonic()
        # Detections already moved back by the tracker delay; the last one,
        # a downbeat, was half a beat ago.
        for i, down in enumerate([True, False, False, False, True]):
            music._note_detection(stop, now - 2.5 + 0.5 * i, down)
        self.assertAlmostEqual(music.bpm(), 120.0)
        self.assertEqual(music.take_beats(now + 0.001), [audio_ml.BEAT_STRENGTH])  # beat 2
        self.assertEqual(music.take_beats(now + 0.501), [audio_ml.BEAT_STRENGTH])  # beat 3
        self.assertEqual(music.take_beats(now + 1.001), [audio_ml.BEAT_STRENGTH])  # beat 4
        self.assertEqual(music.take_beats(now + 1.501), [audio_ml.DOWNBEAT_STRENGTH])
        self.assertEqual(music.status(now + 1.6)["beat"]["bar_pos"], 1)
        # A stopped worker's late detections are ignored.
        stop.set()
        music._note_detection(stop, now + 1.4, False)
        self.assertEqual(len(music._detected), 5)

    def test_beat_source_onset_never_drives(self):
        fake = FakeBeatBackend()
        with mock.patch.object(audio_ml, "BeatNetBackend", lambda _device, _threads=1: fake):
            music = self.make(beat_tracker="beatnet", classifier="off", beat_source="onset")
            music.start()
            try:
                music._note_detection(threading.Event(), time.monotonic(), True)
                self.assertFalse(music.drives_beat(time.monotonic()))
            finally:
                music.stop()

    def test_tagger_and_scene(self):
        with mock.patch.object(audio_ml, "PannsBackend", lambda *_args: FakeTagger()):
            music = self.make(
                beat_tracker="off",
                classifier="panns",
                classify_interval_sec=0.5,
                scenes={"enabled": True, "confirm_sec": 0, "min_hold_sec": 0, "rules": [
                    {"name": "Club", "labels_any": ["Techno"], "min_score": 0.5, "look": {"kick_boost": 0.6}},
                ]},
            )
            music.start()
            try:
                music.feed(0.2 * np.ones(48000, dtype=np.float32), 48000, time.monotonic())
                deadline = time.monotonic() + 5.0
                while not music.labels() and time.monotonic() < deadline:
                    time.sleep(0.02)
                status = music.status(time.monotonic())
                rule = music.poll_scene(time.monotonic())
            finally:
                music.stop()
        self.assertEqual(status["tags"]["labels"][0], ["Music", 0.9])
        self.assertEqual(music.labels()["techno"], 0.6)
        self.assertEqual(rule["name"], "Club")

    def test_reconfigure_restarts_only_what_changed(self):
        with mock.patch.object(audio_ml, "BeatNetBackend", lambda _device, _threads=1: FakeBeatBackend()), \
                mock.patch.object(audio_ml, "PannsBackend", lambda *_args: FakeTagger()):
            music = self.make(beat_tracker="beatnet", classifier="panns")
            music.start()
            try:
                beat_worker = music._beat_worker
                tag_worker = music._tag_worker
                music.reconfigure(audio_ml.normalize_config(
                    {"beat_tracker": "beatnet", "classifier": "off", "beat_source": "ml"}
                ))
                self.assertIs(music._beat_worker, beat_worker)
                self.assertIsNone(music._tag_worker)
                self.assertTrue(tag_worker.stop.is_set())
                self.assertEqual(music.config["beat_source"], "ml")
            finally:
                music.stop()


class DownloadTests(unittest.TestCase):
    """Resumable model download against a local server that drops the first
    transfer half-way, like a throttled model host."""

    PAYLOAD = bytes(range(256)) * 400  # 102400 bytes

    def setUp(self) -> None:
        import http.server
        import tempfile
        from pathlib import Path

        payload = self.PAYLOAD
        self.requests: list[str | None] = []
        requests = self.requests

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_GET(self):
                if self.path.endswith("/missing"):
                    self.send_error(404)
                    return
                rng = self.headers.get("Range")
                if rng and int(rng.split("=")[1].split("-")[0]) >= len(payload):
                    requests.append(rng)
                    self.send_response(416)
                    self.send_header("Content-Range", f"bytes */{len(payload)}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                requests.append(rng)
                start = int(rng.split("=")[1].split("-")[0]) if rng else 0
                body = payload[start:]
                self.send_response(206 if rng else 200)
                if rng:
                    self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                if len(requests) == 1:
                    self.wfile.write(body[: len(body) // 2])  # then drop the connection
                    self.wfile.flush()
                    self.close_connection = True
                    return
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/model.bin"
        self.tmp = tempfile.TemporaryDirectory()
        self.target = Path(self.tmp.name) / "model.bin"

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.tmp.cleanup()

    def test_resumes_after_a_dropped_transfer(self):
        progress: list[str] = []
        with mock.patch.object(audio_ml.time, "sleep"):
            audio_ml._download(self.url, self.target, min_bytes=len(self.PAYLOAD), on_progress=progress.append)
        self.assertEqual(self.target.read_bytes(), self.PAYLOAD)
        self.assertFalse(self.target.with_name("model.bin.part").exists())
        self.assertEqual(self.requests[0], None)
        self.assertEqual(self.requests[1], f"bytes={len(self.PAYLOAD) // 2}-")
        self.assertTrue(progress[-1].startswith("downloading 100% · 0/0 MB"), progress[-1])

    def test_md5_match_keeps_the_file(self):
        import hashlib

        good = hashlib.md5(self.PAYLOAD).hexdigest()
        with mock.patch.object(audio_ml.time, "sleep"):
            audio_ml._download(self.url, self.target, md5=good)
        self.assertEqual(self.target.read_bytes(), self.PAYLOAD)

    def test_md5_mismatch_deletes_the_download(self):
        with mock.patch.object(audio_ml.time, "sleep"):
            with self.assertRaises(RuntimeError):
                audio_ml._download(self.url, self.target, md5="0" * 32)
        self.assertFalse(self.target.exists())
        self.assertFalse(self.target.with_name("model.bin.part").exists())

    def test_client_error_fails_fast(self):
        with self.assertRaises(RuntimeError) as ctx:
            audio_ml._download(self.url.replace("model.bin", "missing"), self.target)
        self.assertIn("404", str(ctx.exception))

    def test_whole_part_file_is_finished_on_416(self):
        partial = self.target.with_name("model.bin.part")
        partial.write_bytes(self.PAYLOAD)
        audio_ml._download(self.url, self.target, min_bytes=len(self.PAYLOAD))
        self.assertEqual(self.target.read_bytes(), self.PAYLOAD)

    def test_fetch_panns_falls_back_to_the_next_source(self):
        import hashlib
        from pathlib import Path

        folder = Path(self.tmp.name)
        dead = self.url.replace("model.bin", "missing")
        patches = [
            mock.patch.object(audio_ml, "PANNS_LABELS_CSV", folder / "labels.csv"),
            mock.patch.object(audio_ml, "PANNS_LABELS_URL", self.url),
            mock.patch.object(audio_ml, "PANNS_CHECKPOINT", folder / "cnn14.pth"),
            mock.patch.object(audio_ml, "PANNS_CHECKPOINT_SOURCES", (dead, self.url)),
            mock.patch.object(audio_ml, "PANNS_CHECKPOINT_MD5", hashlib.md5(self.PAYLOAD).hexdigest()),
            mock.patch.object(audio_ml, "PANNS_CHECKPOINT_MIN_BYTES", len(self.PAYLOAD)),
            mock.patch.object(audio_ml.time, "sleep"),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        tried: list[str] = []
        audio_ml.fetch_panns(on_source=tried.append)
        self.assertEqual(tried, [dead, self.url])
        self.assertEqual((folder / "cnn14.pth").read_bytes(), self.PAYLOAD)
        self.assertTrue(audio_ml.panns_ready())

    def test_panns_files_live_in_models_at_the_repo_root(self):
        from pathlib import Path

        root = Path(audio_ml.__file__).resolve().parent
        self.assertEqual(audio_ml.PANNS_DATA_DIR, root / "models")
        self.assertEqual(audio_ml.PANNS_CHECKPOINT.parent, root / "models")
        self.assertEqual(audio_ml.PANNS_LABELS_CSV.parent, root / "models")

    def test_panns_config_comes_from_the_models_folder(self):
        import sys
        from pathlib import Path

        csv_path = Path(self.tmp.name) / "labels.csv"
        csv_path.write_text(
            'index,mid,display_name\n0,/m/09x0r,"Speech"\n1,/m/04rlf,"Music"\n',
            encoding="utf-8",
        )
        name = "panns_inference.config"
        saved = sys.modules.pop(name, None)
        self.addCleanup(sys.modules.pop, name, None)
        if saved is not None:
            self.addCleanup(sys.modules.__setitem__, name, saved)
        with mock.patch.object(audio_ml, "PANNS_LABELS_CSV", csv_path):
            audio_ml._provide_panns_config()
        config = sys.modules[name]
        self.assertEqual(config.labels, ["Speech", "Music"])
        self.assertEqual(config.classes_num, 2)
        self.assertEqual(config.sample_rate, 32000)
        self.assertEqual(config.lb_to_ix["Music"], 1)
        self.assertEqual(config.ix_to_id[0], "/m/09x0r")
        self.assertEqual(config.labels_csv_path, str(csv_path))

    def test_existing_file_is_not_downloaded_again(self):
        self.target.write_bytes(self.PAYLOAD)
        audio_ml._download(self.url, self.target, min_bytes=10)
        self.assertEqual(self.requests, [])

    def test_stop_aborts_and_keeps_the_partial_file(self):
        stop = threading.Event()
        stop.set()
        with self.assertRaises(RuntimeError):
            audio_ml._download(self.url, self.target, stop=stop)
        self.assertFalse(self.target.exists())


class AppIntegrationTests(unittest.TestCase):
    def setUp(self) -> None:
        s = app.state
        self.saved = {
            key: getattr(s, key)
            for key in (
                "audio_mode", "kick_boost", "decay", "beat_decay", "min_brightness",
                "max_brightness", "beam_spread", "active_scene", "beat_count", "beat",
                "ml_config", "ml_config_version", "audio_available", "audio_enabled",
                "trusses", "fixtures", "presets", "audio_device_name", "audio_error",
                "bass", "mid", "high", "presence",
            )
        }
        self.saved_cfg_ml = s.config["audio"]["ml"]

    def tearDown(self) -> None:
        for key, value in self.saved.items():
            setattr(app.state, key, value)
        app.state.config["audio"]["ml"] = self.saved_cfg_ml

    def test_snapshot_and_config_carry_ml(self):
        snap = app.get_full_snapshot()
        self.assertIn("ml", snap)
        self.assertIn("ml_cfg", snap)
        self.assertIn("beat", snap["ml"])
        self.assertIn("applied", snap["ml"]["scene"])
        self.assertIn("ml", app.DEFAULT_CONFIG["audio"])
        self.assertEqual(app.state.config["audio"]["ml"]["beat_tracker"], app.state.ml_config["beat_tracker"])

    def test_set_ml_updates_config_and_version(self):
        version = app.state.ml_config_version
        app.apply_ml_settings({"beat_source": "onset", "classifier": "bogus", "scenes_enabled": True})
        self.assertEqual(app.state.ml_config["beat_source"], "onset")
        self.assertEqual(app.state.ml_config["classifier"], "auto")
        self.assertTrue(app.state.ml_config["scenes"]["enabled"])
        self.assertEqual(app.state.config["audio"]["ml"]["beat_source"], "onset")
        self.assertEqual(app.state.ml_config_version, version + 1)

    def test_scene_applies_look_but_never_the_rig(self):
        fixtures = list(app.state.fixtures)
        app.state.presets = {"Saved": {"kick_boost": 0.11, "decay": 0.9, "fixtures": [], "trusses": []}}
        ok = app.apply_scene({"name": "From preset", "preset": "Saved", "look": {"decay": 0.93}})
        self.assertTrue(ok)
        self.assertEqual(app.state.kick_boost, 0.11)
        self.assertEqual(app.state.decay, 0.93)
        self.assertEqual(app.state.fixtures, fixtures)
        self.assertEqual(app.state.active_scene, "From preset")
        self.assertFalse(app.apply_scene({"name": "Missing", "preset": "Nope", "look": {}}))

    def test_capture_thread_uses_ml_beats_when_driving(self):
        blocks: list[int] = []
        stop = threading.Event()

        class Recorder:
            def __enter__(self):
                return self

            def __exit__(self, *_exc):
                return False

            def record(self, numframes):
                blocks.append(numframes)
                if len(blocks) >= 3:
                    stop.set()
                return 0.01 * np.ones((numframes, 2), dtype=np.float32)

        class Mic:
            def recorder(self, **_kwargs):
                return Recorder()

        class Speaker:
            name = "Speakers"

        class Card:
            def default_speaker(self):
                return Speaker()

            def get_microphone(self, **_kwargs):
                return Mic()

        class FakeMusic:
            def __init__(self):
                self.fed = 0
                self.pending = [audio_ml.DOWNBEAT_STRENGTH]

            def feed(self, mono, rate, now):
                self.fed += 1

            def drives_beat(self, now):
                return True

            def take_beats(self, now):
                out, self.pending = self.pending, []
                return out

        fake = FakeMusic()
        app.state.audio_available = True
        before = app.state.beat_count
        with mock.patch.object(app, "sc", Card()), mock.patch.object(app, "music", fake):
            app.audio_capture_thread(stop)
        self.assertEqual(fake.fed, 3)
        self.assertEqual(app.state.beat_count, before + 1)
        self.assertGreater(app.state.beat, 0.5)


if __name__ == "__main__":
    unittest.main()
