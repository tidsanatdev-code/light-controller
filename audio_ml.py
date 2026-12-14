"""Optional ML music analysis for the audio engine.

* Beat and downbeat tracking with BeatNet (causal particle filter, streamed
  hop by hop) or madmom (RNN + DBN downbeat tracker over a sliding window,
  turned into a predictive beat clock).
* Sound tagging with PANNs (Cnn14) or YAMNet. Both output AudioSet labels
  ("Music", "Techno", "Speech", ...).
* Oculizer-style automatic scenes: ordered rules map tags, tempo and energy
  to a lighting look, with confirm and hold times so looks do not flicker.

Every backend is optional. A missing package only marks that backend
unavailable, and the app keeps its built-in onset detector. Heavy imports
(torch, tensorflow, madmom) happen in worker threads, never at import time,
so ``import audio_ml`` stays cheap and dependency-free beyond NumPy.
"""

from __future__ import annotations

import copy
import csv
import hashlib
import http.client
import math
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import deque
from pathlib import Path
from typing import Any, Callable

import numpy as np

# torch (BeatNet, PANNs) and TensorFlow default to one compute thread per
# core, and their OpenMP pools spin while idle. BeatNet runs a tiny model 50
# times a second, so that spinning alone pegs every core at 100%. Make idle
# pool threads sleep; torch's own thread count is capped in _limit_torch.
# These only take effect if set before torch is imported, which happens
# lazily in the worker threads below.
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")
os.environ.setdefault("KMP_BLOCKTIME", "0")

BEAT_TRACKERS = ("auto", "beatnet", "madmom", "off")
BEAT_SOURCES = ("auto", "ml", "onset")
CLASSIFIERS = ("auto", "panns", "yamnet", "off")
DEVICES = ("cpu", "cuda")

# Look parameters a scene may change. Rig layout (trusses, fixtures) is never
# touched by a scene, even when the scene points at a saved preset.
LOOK_NUMBER_KEYS: dict[str, tuple[float, float]] = {
    "beat_sensitivity": (1.0, 2.5),
    "attack_rate": (0.05, 1.0),
    "decay": (0.5, 0.995),
    "beat_decay": (0.5, 0.995),
    "peak_hold_ms": (0.0, 1000.0),
    "min_brightness": (0.0, 1.0),
    "max_brightness": (0.0, 1.0),
    "kick_boost": (0.0, 1.5),
    "beam_spread": (0.0, 180.0),
}
LOOK_TEXT_KEYS: dict[str, tuple[str, ...]] = {
    "audio_mode": ("full", "bass_pulse"),
    "decay_curve": ("exp", "linear", "cubic", "log"),
}
LOOK_INT_KEYS = ("peak_hold_ms", "beam_spread")

BEATNET_RATE = 22050
# BeatNet's stream framing reports beats this late (documented in its source:
# "causes 0.084 (s) delay"). Detections are moved back by it before they feed
# the predictive beat clock.
BEATNET_DELAY_SEC = 0.084
MADMOM_RATE = 44100
PANNS_RATE = 32000
YAMNET_RATE = 16000

# Downloaded model files live in models/ at the repo root (git-ignored),
# not in panns_inference's default ~/panns_data.
PANNS_DATA_DIR = Path(__file__).resolve().parent / "models"
PANNS_CHECKPOINT = PANNS_DATA_DIR / "Cnn14_mAP=0.431.pth"
PANNS_LABELS_CSV = PANNS_DATA_DIR / "class_labels_indices.csv"
PANNS_CHECKPOINT_URL = "https://zenodo.org/records/3987831/files/Cnn14_mAP=0.431.pth?download=1"
# Zenodo throttles long transfers, often to well under 1 MB/s. The same file
# is mirrored on Hugging Face's CDN, which is much faster. Both are checked
# against the MD5 that the official Zenodo record publishes, so the mirror
# can only ever deliver the identical file; Zenodo is the fallback.
PANNS_CHECKPOINT_MIRROR_URL = "https://huggingface.co/thelou1s/panns-inference/resolve/main/Cnn14_mAP%3D0.431.pth"
PANNS_CHECKPOINT_SOURCES = (PANNS_CHECKPOINT_MIRROR_URL, PANNS_CHECKPOINT_URL)
PANNS_CHECKPOINT_MD5 = "541141fa2ee191a88f24a3219fff024e"
PANNS_LABELS_URL = "http://storage.googleapis.com/us_audioset/youtube_corpus/v1/csv/class_labels_indices.csv"
PANNS_CHECKPOINT_MIN_BYTES = 300_000_000
YAMNET_URL = "https://tfhub.dev/google/yamnet/1"

# With beat_source "auto", ML beats drive the Kick envelope only while the
# tracker found a beat this recently; otherwise the onset detector takes over.
ML_BEAT_FRESH_SEC = 2.5
BEAT_STRENGTH = 0.85
DOWNBEAT_STRENGTH = 0.98
MIN_BEAT_PERIOD = 60.0 / 220.0
MAX_BEAT_PERIOD = 60.0 / 50.0
SILENCE_RMS = 1e-4

_ELECTRONIC = [
    "Electronic music", "Techno", "House music", "Dubstep", "Drum and bass",
    "Electronic dance music", "Trance music", "Electronica", "Disco",
]
DEFAULT_SCENE_RULES: list[dict[str, Any]] = [
    {
        "name": "Speech / talk",
        "labels_any": ["Speech", "Narration, monologue", "Conversation"],
        "min_score": 0.45,
        "look": {"audio_mode": "full", "kick_boost": 0.05, "min_brightness": 0.30, "max_brightness": 0.50},
    },
    {
        "name": "Club",
        "labels_any": _ELECTRONIC,
        "min_score": 0.12,
        "bpm_min": 110,
        "look": {
            "audio_mode": "bass_pulse", "kick_boost": 0.60, "beat_decay": 0.78,
            "decay": 0.84, "min_brightness": 0.20, "max_brightness": 0.92,
        },
    },
    {
        "name": "Rock",
        "labels_any": ["Rock music", "Heavy metal", "Punk rock", "Grunge", "Progressive rock", "Rock and roll"],
        "min_score": 0.12,
        "look": {"audio_mode": "full", "kick_boost": 0.50, "beat_decay": 0.82, "decay": 0.84, "max_brightness": 0.85},
    },
    {
        "name": "Hip hop",
        "labels_any": ["Hip hop music", "Rapping", "Trap music"],
        "min_score": 0.12,
        "look": {"audio_mode": "bass_pulse", "kick_boost": 0.55, "beat_decay": 0.86, "max_brightness": 0.80},
    },
    {
        "name": "Calm",
        "labels_any": [
            "Ambient music", "Classical music", "Jazz", "New-age music", "Piano",
            "Lullaby", "Orchestra", "Acoustic guitar",
        ],
        "min_score": 0.12,
        "look": {"audio_mode": "full", "kick_boost": 0.15, "decay": 0.94, "beat_decay": 0.90, "max_brightness": 0.55},
    },
    {
        "name": "High energy",
        "energy_min": 0.75,
        "bpm_min": 118,
        "look": {"audio_mode": "bass_pulse", "kick_boost": 0.55, "beat_decay": 0.80, "max_brightness": 0.90},
    },
]

DEFAULT_CONFIG: dict[str, Any] = {
    "beat_tracker": "auto",
    "beat_source": "auto",
    "classifier": "auto",
    "device": "cpu",
    "cpu_threads": 1,
    "classify_interval_sec": 2.0,
    "classify_window_sec": 3.0,
    "madmom_interval_sec": 1.5,
    "madmom_window_sec": 6.0,
    "scenes": {
        "enabled": False,
        "min_hold_sec": 20.0,
        "confirm_sec": 4.0,
        "rules": copy.deepcopy(DEFAULT_SCENE_RULES),
    },
}


# ---------------------------------------------------------------- config


def _finite(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _choice(source: dict[str, Any], key: str, options: tuple[str, ...], default: str) -> str:
    value = str(source.get(key, default)).strip().lower()
    return value if value in options else default


def _optional_number(value: Any, low: float, high: float) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    number = _finite(value, math.nan)
    if not math.isfinite(number):
        return None
    return _clamp(number, low, high)


def normalize_look(raw: Any) -> dict[str, Any]:
    """Keep only known look keys, clamped; rig keys are dropped."""
    source = raw if isinstance(raw, dict) else {}
    look: dict[str, Any] = {}
    for key, (low, high) in LOOK_NUMBER_KEYS.items():
        if key not in source:
            continue
        number = _finite(source.get(key), math.nan)
        if not math.isfinite(number):
            continue
        number = _clamp(number, low, high)
        look[key] = int(round(number)) if key in LOOK_INT_KEYS else number
    for key, options in LOOK_TEXT_KEYS.items():
        value = source.get(key)
        if isinstance(value, str) and value in options:
            look[key] = value
    return look


def normalize_rule(raw: Any, index: int) -> dict[str, Any] | None:
    """One scene rule, or None when it has nothing to apply."""
    if not isinstance(raw, dict):
        return None
    preset = raw.get("preset")
    preset = str(preset).strip() if isinstance(preset, str) and preset.strip() else None
    look = normalize_look(raw.get("look"))
    if preset is None and not look:
        return None
    labels_raw = raw.get("labels_any", [])
    if isinstance(labels_raw, str):
        labels_raw = [labels_raw]
    labels: list[str] = []
    if isinstance(labels_raw, list):
        labels = [str(item).strip() for item in labels_raw if isinstance(item, str) and item.strip()]
    name = raw.get("name")
    name = str(name).strip() if isinstance(name, str) and name.strip() else (preset or f"Scene {index + 1}")
    return {
        "name": name,
        "preset": preset,
        "look": look,
        "labels_any": labels,
        "min_score": _clamp(_finite(raw.get("min_score"), 0.1), 0.0, 1.0),
        "bpm_min": _optional_number(raw.get("bpm_min"), 0.0, 400.0),
        "bpm_max": _optional_number(raw.get("bpm_max"), 0.0, 400.0),
        "energy_min": _optional_number(raw.get("energy_min"), 0.0, 1.0),
        "energy_max": _optional_number(raw.get("energy_max"), 0.0, 1.0),
    }


def normalize_config(raw: Any) -> dict[str, Any]:
    """Return a complete, clamped ``audio.ml`` section."""
    source = raw if isinstance(raw, dict) else {}
    scenes_raw = source.get("scenes") if isinstance(source.get("scenes"), dict) else {}
    rules_raw = scenes_raw.get("rules", DEFAULT_SCENE_RULES)
    rules: list[dict[str, Any]] = []
    if isinstance(rules_raw, list):
        for index, item in enumerate(rules_raw):
            rule = normalize_rule(item, index)
            if rule is not None:
                rules.append(rule)
    return {
        "beat_tracker": _choice(source, "beat_tracker", BEAT_TRACKERS, "auto"),
        "beat_source": _choice(source, "beat_source", BEAT_SOURCES, "auto"),
        "classifier": _choice(source, "classifier", CLASSIFIERS, "auto"),
        "device": _choice(source, "device", DEVICES, "cpu"),
        "cpu_threads": int(_clamp(_finite(source.get("cpu_threads"), 1), 1, 16)),
        "classify_interval_sec": _clamp(_finite(source.get("classify_interval_sec"), 2.0), 0.5, 30.0),
        "classify_window_sec": _clamp(_finite(source.get("classify_window_sec"), 3.0), 1.0, 10.0),
        "madmom_interval_sec": _clamp(_finite(source.get("madmom_interval_sec"), 1.5), 0.5, 10.0),
        "madmom_window_sec": _clamp(_finite(source.get("madmom_window_sec"), 6.0), 3.0, 15.0),
        "scenes": {
            "enabled": bool(scenes_raw.get("enabled", False)),
            "min_hold_sec": _clamp(_finite(scenes_raw.get("min_hold_sec"), 20.0), 0.0, 600.0),
            "confirm_sec": _clamp(_finite(scenes_raw.get("confirm_sec"), 4.0), 0.0, 60.0),
            "rules": rules,
        },
    }


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    """The settings the UI shows and changes."""
    scenes = config.get("scenes", {})
    return {
        "beat_tracker": config.get("beat_tracker", "auto"),
        "beat_source": config.get("beat_source", "auto"),
        "classifier": config.get("classifier", "auto"),
        "scenes_enabled": bool(scenes.get("enabled", False)),
        "scene_names": [rule["name"] for rule in scenes.get("rules", [])],
    }


# ---------------------------------------------------------------- DSP


class StreamResampler:
    """Streaming resampler: windowed-sinc low-pass, then linear interpolation.

    Chunks can have any size; output is continuous across chunk boundaries.
    Good enough for analysis input (beat and tag models), not for playback.
    """

    TAPS = 63

    def __init__(self, src_rate: float, dst_rate: float) -> None:
        self.src_rate = float(src_rate)
        self.dst_rate = float(dst_rate)
        if self.src_rate <= 0 or self.dst_rate <= 0:
            raise ValueError("sample rates must be positive")
        self.step = self.src_rate / self.dst_rate
        self.passthrough = abs(self.step - 1.0) < 1e-9
        if self.dst_rate < self.src_rate:
            cutoff = 0.45 * self.dst_rate / self.src_rate  # cycles per input sample
            n = np.arange(self.TAPS) - (self.TAPS - 1) / 2.0
            taps = 2.0 * cutoff * np.sinc(2.0 * cutoff * n) * np.hamming(self.TAPS)
            self.taps: np.ndarray | None = taps / np.sum(taps)
            self._history = np.zeros(self.TAPS - 1, dtype=np.float64)
        else:
            self.taps = None
            self._history = np.zeros(0, dtype=np.float64)
        # Next output position, relative to the first sample of the next chunk.
        self._r = 0.0
        self._last = 0.0

    def process(self, chunk: Any) -> np.ndarray:
        x = np.asarray(chunk, dtype=np.float64).reshape(-1)
        x = np.nan_to_num(x, nan=0.0, posinf=0.0, neginf=0.0)
        if x.size == 0:
            return np.zeros(0, dtype=np.float32)
        if self.passthrough:
            return x.astype(np.float32)
        if self.taps is not None:
            extended = np.concatenate((self._history, x))
            y = np.convolve(extended, self.taps, mode="valid")
            self._history = extended[-(self.TAPS - 1):]
        else:
            y = x
        last_index = y.size - 1
        if last_index < self._r:
            # Not enough new input for the next output sample yet.
            self._r -= y.size
            self._last = float(y[-1])
            return np.zeros(0, dtype=np.float32)
        count = int(math.floor((last_index - self._r) / self.step)) + 1
        positions = self._r + self.step * np.arange(count)
        buffer = np.concatenate(([self._last], y))
        out = np.interp(positions + 1.0, np.arange(buffer.size), buffer)
        self._r = float(positions[-1] + self.step - y.size)
        self._last = float(y[-1])
        return out.astype(np.float32)


def resample(samples: Any, src_rate: float, dst_rate: float) -> np.ndarray:
    """One-shot resample of a whole block."""
    return StreamResampler(src_rate, dst_rate).process(samples)


class AudioTap:
    """Thread-safe ring of the most recent mono audio at the capture rate.

    The audio thread writes; analysis workers read either everything since
    their cursor (streaming) or the last N seconds (windowed models).
    """

    def __init__(self, seconds: float = 16.0) -> None:
        self._lock = threading.Lock()
        self._seconds = float(seconds)
        self._rate = 0
        self._buf = np.zeros(0, dtype=np.float32)
        self._written = 0
        self._t_end = 0.0
        self._generation = 0

    def write(self, mono: Any, rate: float, t_end: float) -> None:
        rate_i = int(round(_finite(rate, 0.0)))
        if rate_i <= 0:
            return
        x = np.asarray(mono, dtype=np.float32).reshape(-1)
        if x.size == 0:
            return
        with self._lock:
            if rate_i != self._rate:
                self._rate = rate_i
                self._buf = np.zeros(max(1, int(self._seconds * rate_i)), dtype=np.float32)
                self._written = 0
                self._generation += 1
            cap = self._buf.size
            total = x.size
            if x.size > cap:
                x = x[-cap:]
            start = (self._written + total - x.size) % cap
            first = min(x.size, cap - start)
            self._buf[start:start + first] = x[:first]
            if first < x.size:
                self._buf[: x.size - first] = x[first:]
            self._written += total
            self._t_end = float(t_end)

    def _range(self, start: int, end: int) -> np.ndarray:
        cap = self._buf.size
        n = end - start
        if n <= 0 or cap == 0:
            return np.zeros(0, dtype=np.float32)
        i = start % cap
        if i + n <= cap:
            return self._buf[i:i + n].copy()
        return np.concatenate((self._buf[i:], self._buf[: n - (cap - i)]))

    def read_since(
        self, cursor: tuple[int, int] | None
    ) -> tuple[np.ndarray, tuple[int, int], int, bool, float]:
        """Samples after ``cursor`` as (data, cursor, rate, reset, t_end).

        ``reset`` is True when the stream restarted (first read or a new
        capture rate); ``t_end`` is the capture time of the newest sample.
        """
        with self._lock:
            generation = self._generation
            if cursor is None or cursor[0] != generation:
                empty = np.zeros(0, dtype=np.float32)
                return empty, (generation, self._written), self._rate, True, self._t_end
            start = max(cursor[1], self._written - self._buf.size)
            data = self._range(start, self._written)
            return data, (generation, self._written), self._rate, False, self._t_end

    def latest(self, seconds: float) -> tuple[np.ndarray, int, float]:
        """The newest ``seconds`` of audio, its rate and its end time."""
        with self._lock:
            if self._rate <= 0:
                return np.zeros(0, dtype=np.float32), 0, 0.0
            n = min(self._written, self._buf.size, int(seconds * self._rate))
            return self._range(self._written - n, self._written), self._rate, self._t_end


# ---------------------------------------------------------------- beats


def bpm_from_times(times: Any) -> float | None:
    """Median-interval tempo from ascending beat times, or None."""
    t = np.asarray(list(times), dtype=np.float64)
    if t.size < 3:
        return None
    intervals = np.diff(t)
    intervals = intervals[(intervals >= MIN_BEAT_PERIOD) & (intervals <= MAX_BEAT_PERIOD)]
    if intervals.size < 2:
        return None
    return 60.0 / float(np.median(intervals))


class BeatClock:
    """Predicts beats from a recent tracked grid (madmom windows, BeatNet
    detections).

    ``update`` takes absolute beat times (and optional bar positions) from the
    latest analysis window; ``poll`` returns the predicted beats whose time has
    come, so lights land on the beat instead of after it.
    """

    STALE_SEC = 4.0

    def __init__(self) -> None:
        self.period: float | None = None
        self.bar_len: int | None = None
        self._anchor = 0.0
        self._anchor_pos: int | None = None
        self._next_k = 1
        self._last_emit = -math.inf
        self._updated = -math.inf

    def reset(self) -> None:
        self.__init__()

    @property
    def bpm(self) -> float | None:
        return None if self.period is None else 60.0 / self.period

    def update(self, beat_times: Any, positions: Any, now: float) -> bool:
        times = np.asarray(list(beat_times), dtype=np.float64)
        if times.size < 3:
            return False
        intervals = np.diff(times[-9:])
        intervals = intervals[(intervals >= MIN_BEAT_PERIOD) & (intervals <= MAX_BEAT_PERIOD)]
        if intervals.size < 2:
            return False
        self.period = float(np.median(intervals))
        self._anchor = float(times[-1])
        pos_list = [int(p) for p in positions] if positions is not None else []
        if len(pos_list) == times.size and 2 <= max(pos_list) <= 8:
            self._anchor_pos = pos_list[-1]
            self.bar_len = max(pos_list)
        else:
            self._anchor_pos = None
            self.bar_len = None
        # First beat of the grid (the anchor itself included) that is not
        # already emitted and not more than 50 ms past.
        floor_time = max(now - 0.05, self._last_emit + 0.5 * self.period)
        k = math.floor((floor_time - self._anchor) / self.period) + 1
        self._next_k = max(0, k)
        self._updated = now
        return True

    def next_time(self) -> float | None:
        if self.period is None:
            return None
        return self._anchor + self._next_k * self.period

    def poll(self, now: float) -> list[tuple[float, bool, int | None]]:
        """Due beats as (time, is_downbeat, bar position)."""
        if self.period is None or now - self._updated > self.STALE_SEC:
            return []
        due = self._anchor + self._next_k * self.period
        if due > now:
            return []
        # Skip anything older than one period (stalls); emit the latest one.
        while self._anchor + (self._next_k + 1) * self.period <= now:
            self._next_k += 1
        due = self._anchor + self._next_k * self.period
        pos = None
        if self._anchor_pos is not None and self.bar_len:
            pos = (self._anchor_pos - 1 + self._next_k) % self.bar_len + 1
        self._next_k += 1
        self._last_emit = due
        return [(due, pos == 1, pos)]


# ---------------------------------------------------------------- scenes


def rule_matches(
    rule: dict[str, Any],
    labels: dict[str, float],
    bpm: float | None,
    energy: float,
) -> bool:
    """True when every condition the rule sets holds. ``labels`` keys are lower-case."""
    wanted = rule.get("labels_any") or []
    if wanted:
        best = max((labels.get(str(name).lower(), 0.0) for name in wanted), default=0.0)
        if best < float(rule.get("min_score", 0.1)):
            return False
    bpm_min = rule.get("bpm_min")
    bpm_max = rule.get("bpm_max")
    if bpm_min is not None or bpm_max is not None:
        if bpm is None:
            return False
        if bpm_min is not None and bpm < bpm_min:
            return False
        if bpm_max is not None and bpm > bpm_max:
            return False
    energy_min = rule.get("energy_min")
    energy_max = rule.get("energy_max")
    if energy_min is not None and energy < energy_min:
        return False
    if energy_max is not None and energy > energy_max:
        return False
    return True


class SceneSelector:
    """First matching rule wins; a new winner must hold for ``confirm_sec`` and
    the current scene must have run ``min_hold_sec`` before a switch."""

    def __init__(self) -> None:
        self.active: str | None = None
        self.candidate: str | None = None
        self._candidate_since = 0.0
        self._last_switch = -math.inf

    def reset(self) -> None:
        self.__init__()

    def hold(self, now: float) -> None:
        """A manual look change: keep it for at least one hold period."""
        self._last_switch = now
        self.active = None
        self.candidate = None

    def evaluate(
        self,
        rules: list[dict[str, Any]],
        labels: dict[str, float],
        bpm: float | None,
        energy: float,
        now: float,
        min_hold_sec: float,
        confirm_sec: float,
    ) -> dict[str, Any] | None:
        winner = next((rule for rule in rules if rule_matches(rule, labels, bpm, energy)), None)
        if winner is None:
            self.candidate = None
            return None
        name = winner["name"]
        if name == self.active:
            self.candidate = None
            return None
        if name != self.candidate:
            self.candidate = name
            self._candidate_since = now
        if now - self._candidate_since < confirm_sec:
            return None
        if now - self._last_switch < min_hold_sec:
            return None
        self.active = name
        self.candidate = None
        self._last_switch = now
        return winner


# ---------------------------------------------------------------- backends


class BackendUnavailable(Exception):
    """The backend's package is missing or cannot load; try the next one."""


def _total_size(response: Any, offset: int) -> int | None:
    """Full file size from Content-Range (206) or Content-Length (200)."""
    content_range = response.headers.get("Content-Range") or ""
    if "/" in content_range:
        tail = content_range.rsplit("/", 1)[1].strip()
        if tail.isdigit():
            return int(tail)
    length = response.headers.get("Content-Length")
    if length and length.isdigit():
        return offset + int(length)
    return None


def _file_md5(path: Path) -> str:
    digest = hashlib.md5()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _progress_text(have: int, total: int, rate: float) -> str:
    """Short status for the Audio tab, e.g. "downloading 45% · 148/327 MB · 6.2 MB/s"."""
    mb = 1_000_000
    text = f"downloading {int(100 * have / total)}% · {have // mb}/{total // mb} MB"
    if rate > 0:
        text += f" · {rate / mb:.1f} MB/s"
    return text


def _download(
    url: str,
    target: Path,
    min_bytes: int = 1,
    on_progress: Callable[[str], None] | None = None,
    stop: threading.Event | None = None,
    max_stalls: int = 5,
    md5: str | None = None,
    on_bytes: Callable[[int, int | None, float], None] | None = None,
) -> None:
    """Download ``url`` to ``target``, resuming a kept ``.part`` file.

    Large model servers (Zenodo) throttle and drop long transfers, so every
    attempt continues where the last one stopped (HTTP Range), also across
    app restarts. Gives up after ``max_stalls`` attempts in a row that got
    no new bytes. With ``md5``, a finished file that does not match is
    deleted and the download fails. ``on_bytes(have, total, bytes_per_sec)``
    is called as data arrives (for a terminal progress bar).
    """
    if target.exists() and target.stat().st_size >= min_bytes:
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_name(target.name + ".part")
    print(f"[ML] Downloading {target.name} to {target.parent} ...")
    total: int | None = None
    stalls = 0
    last_shown = ""
    rate = 0.0
    while True:
        if stop is not None and stop.is_set():
            raise RuntimeError("stopped")
        have = partial.stat().st_size if partial.exists() else 0
        if total is not None and have >= total:
            break
        request = urllib.request.Request(url, headers={"Range": f"bytes={have}-"} if have else {})
        before = have
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                if have and response.status != 206:
                    have = 0  # The server ignored Range: start over.
                total = _total_size(response, have) or total
                window_start, window_have = time.monotonic(), have
                with open(partial, "ab" if have else "wb") as handle:
                    while True:
                        if stop is not None and stop.is_set():
                            raise RuntimeError("stopped")
                        block = response.read(1 << 18)
                        if not block:
                            break
                        handle.write(block)
                        have += len(block)
                        elapsed = time.monotonic() - window_start
                        if elapsed >= 1.0:
                            # Speed over the last second or so, smoothed.
                            current = (have - window_have) / elapsed
                            rate = current if rate <= 0 else 0.6 * rate + 0.4 * current
                            window_start, window_have = time.monotonic(), have
                        if on_bytes is not None:
                            on_bytes(have, total, rate)
                        if on_progress is not None and total:
                            text = _progress_text(have, total, rate)
                            if text != last_shown:
                                last_shown = text
                                on_progress(text)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and have:
                break  # Range past the end: the kept part is already whole.
            if 400 <= exc.code < 500 and exc.code not in (408, 429):
                raise RuntimeError(f"{target.name}: HTTP {exc.code} {exc.reason}") from exc
            print(f"[ML] {target.name}: HTTP {exc.code}; retrying")
        except (OSError, ValueError, http.client.HTTPException) as exc:
            # URLError, timeouts and resets are OSError; a cut transfer can
            # also surface as http.client.IncompleteRead.
            print(f"[ML] {target.name}: transfer interrupted ({exc}); resuming")
        have = partial.stat().st_size if partial.exists() else 0
        if total is not None and have >= total:
            break
        if total is None and have > before:
            break  # No size given: a clean end of stream is the end.
        stalls = stalls + 1 if have <= before else 0
        if stalls >= max_stalls:
            raise RuntimeError(f"download of {target.name} stalled at {have} bytes; it resumes on the next start")
        if stop is not None:
            stop.wait(2.0)
        else:
            time.sleep(2.0)
    size = partial.stat().st_size
    if size < min_bytes:
        raise RuntimeError(f"download of {target.name} is incomplete ({size} bytes)")
    if md5 is not None:
        if on_progress is not None:
            on_progress("verifying")
        got = _file_md5(partial)
        if got != md5.lower():
            partial.unlink()
            raise RuntimeError(f"download of {target.name} failed its checksum (md5 {got}); it was deleted")
    os.replace(partial, target)


def panns_ready() -> bool:
    """True when the PANNs weights and labels are already on disk."""
    return (
        PANNS_CHECKPOINT.exists()
        and PANNS_CHECKPOINT.stat().st_size >= PANNS_CHECKPOINT_MIN_BYTES
        and PANNS_LABELS_CSV.exists()
    )


def fetch_panns(
    on_progress: Callable[[str], None] | None = None,
    stop: threading.Event | None = None,
    on_bytes: Callable[[int, int | None, float], None] | None = None,
    on_source: Callable[[str], None] | None = None,
) -> None:
    """Put the PANNs labels and Cnn14 weights in ``models/``.

    Tries the fast mirror first and Zenodo next; every source is checked
    against the official MD5. A partial file is resumed from whichever
    source answers, since they serve the same bytes (the MD5 check catches
    it if not, and the file is then fetched again from the next source).
    Used by the app on first start and by ``setup_ml.py`` ahead of time.
    """
    _download(PANNS_LABELS_URL, PANNS_LABELS_CSV, stop=stop)
    errors: list[str] = []
    for url in PANNS_CHECKPOINT_SOURCES:
        if stop is not None and stop.is_set():
            raise RuntimeError("stopped")
        if on_source is not None:
            on_source(url)
        try:
            _download(
                url,
                PANNS_CHECKPOINT,
                PANNS_CHECKPOINT_MIN_BYTES,
                on_progress=on_progress,
                stop=stop,
                md5=PANNS_CHECKPOINT_MD5,
                on_bytes=on_bytes,
            )
            return
        except RuntimeError as exc:
            if str(exc) == "stopped":
                raise
            host = urllib.parse.urlsplit(url).hostname or url
            print(f"[ML] {host}: {exc}")
            errors.append(f"{host}: {exc}")
    raise RuntimeError("; ".join(errors))


def _import_error(name: str, exc: BaseException) -> BackendUnavailable:
    return BackendUnavailable(f"{name}: {type(exc).__name__}: {exc}")


def _provide_panns_config() -> None:
    """panns_inference.config reads its labels from ``~/panns_data`` when it is
    imported (and tries to fetch them there with `wget`). Supply that module
    from the copy in ``models/`` instead, with the same names, so the package
    never touches the home folder."""
    import sys
    import types

    name = "panns_inference.config"
    if name in sys.modules:
        return
    with open(PANNS_LABELS_CSV, newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))[1:]
    ids = [row[1] for row in rows]
    labels = [row[2] for row in rows]
    module = types.ModuleType(name)
    module.sample_rate = PANNS_RATE
    module.labels_csv_path = str(PANNS_LABELS_CSV)
    module.labels = labels
    module.ids = ids
    module.classes_num = len(labels)
    module.lb_to_ix = {label: i for i, label in enumerate(labels)}
    module.ix_to_lb = dict(enumerate(labels))
    module.id_to_ix = {item: i for i, item in enumerate(ids)}
    module.ix_to_id = dict(enumerate(ids))
    sys.modules[name] = module


def _limit_torch(torch: Any, threads: int) -> None:
    """Cap torch's CPU threads (process-wide). The models here are small or
    run seldom; extra threads mostly add spin and context switches."""
    try:
        torch.set_num_threads(max(1, int(threads)))
    except Exception:  # noqa: BLE001
        pass
    try:
        torch.set_num_interop_threads(1)
    except Exception:  # noqa: BLE001 - only allowed before the first parallel op
        pass


def _provide_pyaudio_stub() -> None:
    """BeatNet imports pyaudio at module level but only uses it in its own
    microphone "stream" mode, which this app never uses. pyaudio has no wheel
    for every Python version, so stand in an empty module when it is missing."""
    import importlib.util
    import sys
    import types

    if "pyaudio" in sys.modules or importlib.util.find_spec("pyaudio") is not None:
        return
    stub = types.ModuleType("pyaudio")
    stub.__doc__ = "Stand-in: LightController feeds BeatNet itself; no microphone needed."
    sys.modules["pyaudio"] = stub


def _provide_numpy_compat() -> None:
    """BeatNet's particle filter calls ``np.in1d``, which NumPy 2.4 removed.
    ``np.isin`` is the documented replacement (in1d returned a flat array)."""
    if hasattr(np, "in1d"):
        return

    def in1d(ar1: Any, ar2: Any, assume_unique: bool = False, invert: bool = False) -> np.ndarray:
        return np.isin(ar1, ar2, assume_unique=assume_unique, invert=invert).ravel()

    np.in1d = in1d  # type: ignore[attr-defined]


class BeatNetBackend:
    """BeatNet's own stream loop, fed from the loopback tap instead of PyAudio."""

    name = "beatnet"
    rate = BEATNET_RATE

    def __init__(self, device: str, threads: int = 1) -> None:
        try:
            import torch

            _limit_torch(torch, threads)
            _provide_pyaudio_stub()
            _provide_numpy_compat()
            from BeatNet.BeatNet import BeatNet
            from BeatNet.log_spect import LOG_SPECT
        except Exception as exc:  # noqa: BLE001 - any import failure = unavailable
            raise _import_error("BeatNet", exc) from exc
        self._torch = torch
        self.device = device
        # "online" builds the model and the causal particle filter without
        # opening a microphone (and without the filter's per-beat prints);
        # frames are then pushed one hop at a time like BeatNet's own
        # "stream" mode does.
        self.net = BeatNet(1, mode="online", inference_model="PF", plot=[], thread=False, device=device)
        self.hop = int(getattr(self.net, "log_spec_hop_length", int(0.02 * self.rate)))
        win = int(getattr(self.net, "log_spec_win_length", int(0.064 * self.rate)))
        # Stream framing (num_frames=4) differs from the online one; use it so
        # each hop's features match what BeatNet computes when streaming.
        self.proc = LOG_SPECT(sample_rate=self.rate, win_length=win, hop_size=self.hop, n_bands=[24], mode="stream")
        self.window = np.zeros(win + 2 * self.hop, dtype=np.float32)
        self.frames = 0
        self.seen = 0

    def step(self, frame: np.ndarray) -> list[bool]:
        """Process one hop; returns one entry per new beat (True = downbeat)."""
        self.window = np.concatenate((self.window[frame.size:], frame.astype(np.float32)))
        self.frames += 1
        if self.frames <= 5:
            pred = np.zeros((1, 2), dtype=np.float32)
        else:
            torch = self._torch
            with torch.no_grad():
                feats = self.proc.process_audio(self.window).T[-1]
                feats = torch.from_numpy(np.ascontiguousarray(feats)).unsqueeze(0).unsqueeze(0).to(self.device)
                out = self.net.model(feats)[0]
                out = self.net.model.final_pred(out)
                out = out.cpu().detach().numpy()
                pred = np.transpose(out[:2, :])
        estimator = self.net.estimator
        path = np.asarray(estimator.process(pred))
        events: list[bool] = []
        if path.ndim == 2 and path.shape[0] > self.seen:
            events = [int(round(row[1])) == 1 for row in path[self.seen:]]
        if path.ndim == 2:
            self.seen = path.shape[0]
        # The particle filter appends to one array forever; keep it short.
        full = getattr(estimator, "path", None)
        if isinstance(full, np.ndarray) and full.shape[0] > 256:
            estimator.path = full[-32:]
            self.seen = estimator.path.shape[0] - 1
        return events


class MadmomBackend:
    """madmom RNN downbeat activations + DBN decoding over a sliding window."""

    name = "madmom"
    rate = MADMOM_RATE

    def __init__(self) -> None:
        try:
            from madmom.audio.signal import Signal
            from madmom.features.downbeats import DBNDownBeatTrackingProcessor, RNNDownBeatProcessor
        except Exception as exc:  # noqa: BLE001
            raise _import_error("madmom", exc) from exc
        self._signal = Signal
        self.rnn = RNNDownBeatProcessor()
        self.dbn = DBNDownBeatTrackingProcessor(beats_per_bar=[3, 4], fps=100)

    def analyze(self, samples: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Beat times (s from window start) and bar positions."""
        signal = self._signal(samples.astype(np.float32), sample_rate=self.rate, num_channels=1)
        activations = self.rnn(signal)
        beats = np.asarray(self.dbn(activations), dtype=np.float64)
        if beats.ndim != 2 or beats.shape[0] == 0:
            return np.zeros(0), np.zeros(0, dtype=int)
        return beats[:, 0], beats[:, 1].astype(int)


class PannsBackend:
    name = "panns"
    rate = PANNS_RATE

    def __init__(
        self,
        device: str,
        on_status: Callable[[str], None],
        stop: threading.Event | None = None,
        threads: int = 1,
    ) -> None:
        try:
            import torch
        except Exception as exc:  # noqa: BLE001
            raise _import_error("PANNs (torch)", exc) from exc
        _limit_torch(torch, threads)
        try:
            import importlib.util
            if importlib.util.find_spec("panns_inference") is None:
                raise ImportError("No module named 'panns_inference'")
        except Exception as exc:  # noqa: BLE001
            raise _import_error("PANNs", exc) from exc
        # panns_inference fetches these with `wget`, which Windows lacks;
        # fetch them first so its import and constructor find them.
        if not panns_ready():
            on_status("downloading")
            fetch_panns(on_progress=on_status, stop=stop)
        on_status("loading")
        _provide_panns_config()
        from panns_inference import AudioTagging, labels

        self.labels = [str(item) for item in labels]
        self.model = AudioTagging(checkpoint_path=str(PANNS_CHECKPOINT), device=device)

    def scores(self, samples: np.ndarray) -> np.ndarray:
        clipwise, _embedding = self.model.inference(samples.astype(np.float32)[None, :])
        return np.asarray(clipwise, dtype=np.float64).reshape(-1)


class YamnetBackend:
    name = "yamnet"
    rate = YAMNET_RATE

    def __init__(self, on_status: Callable[[str], None], threads: int = 1) -> None:
        try:
            import tensorflow as tf
            import tensorflow_hub as hub
        except Exception as exc:  # noqa: BLE001
            raise _import_error("YAMNet (tensorflow, tensorflow_hub)", exc) from exc
        try:
            tf.config.threading.set_intra_op_parallelism_threads(max(1, int(threads)))
            tf.config.threading.set_inter_op_parallelism_threads(1)
        except Exception:  # noqa: BLE001 - only allowed before TF starts
            pass
        on_status("downloading")
        self._tf = tf
        self.model = hub.load(YAMNET_URL)
        on_status("loading")
        class_map = self.model.class_map_path().numpy()
        if isinstance(class_map, bytes):
            class_map = class_map.decode("utf-8")
        with tf.io.gfile.GFile(class_map) as handle:
            self.labels = [row["display_name"] for row in csv.DictReader(handle)]

    def scores(self, samples: np.ndarray) -> np.ndarray:
        waveform = self._tf.constant(samples.astype(np.float32))
        scores, _embeddings, _spectrogram = self.model(waveform)
        return np.asarray(scores.numpy(), dtype=np.float64).mean(axis=0)


# ---------------------------------------------------------------- analyzer


class _Status:
    def __init__(self, backend: str | None = None, state: str = "off", error: str | None = None) -> None:
        self.backend = backend
        self.state = state
        self.error = error


class _Worker:
    def __init__(self, name: str, target: Callable[..., None], *args: Any) -> None:
        self.stop = threading.Event()
        self.status = _Status(state="starting")
        self.thread = threading.Thread(
            target=target, args=(self.stop, self.status, *args), daemon=True, name=name
        )

    def start(self) -> None:
        self.thread.start()

    def halt(self) -> None:
        self.stop.set()


class MusicAnalyzer:
    """Owns the tap, the worker threads and the shared analysis results."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.config = normalize_config(config)
        self.tap = AudioTap()
        self._lock = threading.Lock()
        # Pulses due for the audio thread, and the recent emitted beat times.
        self._beats: deque[tuple[float, bool]] = deque(maxlen=64)
        self._beat_times: deque[float] = deque(maxlen=9)
        # BeatNet detections (audio time, bar position) feeding the clock.
        self._detected: deque[tuple[float, int | None]] = deque(maxlen=9)
        self._clock = BeatClock()
        self._clock_active = False
        self._bar_pos: int | None = None
        self._last_beat = -math.inf
        self._label_scores: dict[str, float] = {}
        self._top_labels: list[tuple[str, float]] = []
        self._energy_fast = 0.0
        self._energy_peak = 1e-3
        self._energy = 0.0
        self.scenes = SceneSelector()
        self._beat_worker: _Worker | None = None
        self._tag_worker: _Worker | None = None
        self._beat_key: tuple[Any, ...] | None = None
        self._tag_key: tuple[Any, ...] | None = None
        self._started = False

    # -- lifecycle

    def _beat_settings(self) -> tuple[Any, ...]:
        c = self.config
        return (c["beat_tracker"], c["device"], c["cpu_threads"], c["madmom_interval_sec"], c["madmom_window_sec"])

    def _tag_settings(self) -> tuple[Any, ...]:
        c = self.config
        return (c["classifier"], c["device"], c["cpu_threads"], c["classify_interval_sec"], c["classify_window_sec"])

    def start(self) -> None:
        self._started = True
        self._restart_beat()
        self._restart_tags()

    def stop(self) -> None:
        self._started = False
        for worker in (self._beat_worker, self._tag_worker):
            if worker is not None:
                worker.halt()
        self._beat_worker = None
        self._tag_worker = None

    def reconfigure(self, config: dict[str, Any]) -> None:
        self.config = normalize_config(config)
        if not self._started:
            return
        if self._beat_settings() != self._beat_key:
            self._restart_beat()
        if self._tag_settings() != self._tag_key:
            self._restart_tags()
        if not self.config["scenes"]["enabled"]:
            self.scenes.reset()

    def _restart_beat(self) -> None:
        if self._beat_worker is not None:
            self._beat_worker.halt()
            self._beat_worker = None
        self._beat_key = self._beat_settings()
        with self._lock:
            self._beats.clear()
            self._beat_times.clear()
            self._detected.clear()
            self._clock.reset()
            self._clock_active = False
            self._bar_pos = None
            self._last_beat = -math.inf
        if self.config["beat_tracker"] == "off":
            return
        worker = _Worker("ml-beat", self._run_beat, self.config["beat_tracker"], dict(self.config))
        self._beat_worker = worker
        worker.start()

    def _restart_tags(self) -> None:
        if self._tag_worker is not None:
            self._tag_worker.halt()
            self._tag_worker = None
        self._tag_key = self._tag_settings()
        with self._lock:
            self._label_scores = {}
            self._top_labels = []
        if self.config["classifier"] == "off":
            return
        worker = _Worker("ml-tags", self._run_tags, self.config["classifier"], dict(self.config))
        self._tag_worker = worker
        worker.start()

    # -- audio thread side

    def feed(self, mono: Any, rate: float, now: float) -> None:
        """Called by the capture thread for every block; cheap."""
        x = np.asarray(mono, dtype=np.float32).reshape(-1)
        if x.size == 0 or rate <= 0:
            return
        self.tap.write(x, rate, now)
        rms = float(np.sqrt(np.mean(np.square(x, dtype=np.float64))))
        dt = x.size / float(rate)
        self._energy_fast += (rms - self._energy_fast) * (1.0 - math.exp(-dt / 1.5))
        self._energy_peak = max(self._energy_fast, self._energy_peak * math.exp(-dt / 60.0), 1e-3)
        self._energy = _clamp(self._energy_fast / self._energy_peak, 0.0, 1.0)

    def drives_beat(self, now: float) -> bool:
        """True when ML beats, not the onset detector, own the Kick envelope."""
        source = self.config["beat_source"]
        worker = self._beat_worker
        if source == "onset" or worker is None or worker.status.state != "running":
            return False
        if source == "ml":
            return True
        with self._lock:
            return now - self._last_beat < ML_BEAT_FRESH_SEC

    def take_beats(self, now: float) -> list[float]:
        """Drain beats due by ``now`` as pulse strengths (single consumer)."""
        with self._lock:
            if self._clock_active:
                for due, downbeat, pos in self._clock.poll(now):
                    self._beats.append((due, downbeat))
                    self._beat_times.append(due)
                    self._bar_pos = pos
                    self._last_beat = due
            out = [DOWNBEAT_STRENGTH if downbeat else BEAT_STRENGTH for _t, downbeat in self._beats]
            self._beats.clear()
            return out

    # -- results

    @property
    def energy(self) -> float:
        return self._energy

    def bpm(self) -> float | None:
        with self._lock:
            if self._clock_active and self._clock.bpm is not None:
                return self._clock.bpm
            return bpm_from_times(self._beat_times)

    def labels(self) -> dict[str, float]:
        with self._lock:
            return dict(self._label_scores)

    def poll_scene(self, now: float) -> dict[str, Any] | None:
        """The scene rule to apply now, or None (asyncio side, ~2 Hz)."""
        scenes = self.config["scenes"]
        if not scenes["enabled"] or not scenes["rules"]:
            return None
        return self.scenes.evaluate(
            scenes["rules"],
            self.labels(),
            self.bpm(),
            self.energy,
            now,
            scenes["min_hold_sec"],
            scenes["confirm_sec"],
        )

    def hold_scene(self, now: float) -> None:
        self.scenes.hold(now)

    def status(self, now: float) -> dict[str, Any]:
        beat_worker = self._beat_worker
        tag_worker = self._tag_worker
        beat_status = beat_worker.status if beat_worker is not None else _Status()
        tag_status = tag_worker.status if tag_worker is not None else _Status()
        bpm = self.bpm()
        with self._lock:
            bar_pos = self._bar_pos if now - self._last_beat < ML_BEAT_FRESH_SEC else None
            top = [[name, round(score, 2)] for name, score in self._top_labels]
        return {
            "beat": {
                "backend": beat_status.backend,
                "state": beat_status.state,
                "error": beat_status.error,
                "bpm": None if bpm is None else round(bpm, 1),
                "bar_pos": bar_pos,
                "driving": self.drives_beat(now),
            },
            "tags": {
                "backend": tag_status.backend,
                "state": tag_status.state,
                "error": tag_status.error,
                "labels": top,
            },
            "scene": {
                "enabled": bool(self.config["scenes"]["enabled"]),
                "active": self.scenes.active,
                "candidate": self.scenes.candidate,
            },
            "energy": round(self._energy, 1),
        }

    # -- beat worker

    def _note_detection(self, stop: threading.Event, when: float, downbeat: bool) -> None:
        """A causal tracker (BeatNet) found a beat at audio time ``when``.

        Detections arrive late, so they are not pulsed directly: they set the
        grid of the beat clock, and take_beats pulses the predicted beats on
        time.
        """
        if stop.is_set():
            return
        with self._lock:
            if downbeat:
                pos: int | None = 1
            else:
                previous = self._detected[-1][1] if self._detected else None
                pos = previous + 1 if previous is not None else None
            self._detected.append((when, pos))
            self._last_beat = max(self._last_beat, when)
            times = [t for t, _p in self._detected]
            positions = [p for _t, p in self._detected]
            if self._clock.update(times, None if None in positions else positions, time.monotonic()):
                self._clock_active = True

    def _run_beat(self, stop: threading.Event, status: _Status, choice: str, cfg: dict[str, Any]) -> None:
        candidates = ["beatnet", "madmom"] if choice == "auto" else [choice]
        reasons: list[str] = []
        for name in candidates:
            if stop.is_set():
                return
            status.backend = name
            status.state = "loading"
            status.error = None
            try:
                backend: Any = BeatNetBackend(cfg["device"], cfg["cpu_threads"]) if name == "beatnet" else MadmomBackend()
            except BackendUnavailable as exc:
                reasons.append(str(exc))
                continue
            except Exception as exc:  # noqa: BLE001 - a broken install must not kill the app
                reasons.append(f"{name}: {type(exc).__name__}: {exc}")
                continue
            print(f"[ML] Beat tracker: {name}")
            self._serve(stop, status, name, backend, cfg)
            return
        status.backend = None
        status.state = "unavailable"
        status.error = "; ".join(reasons) or "no beat tracker"
        print(f"[ML] Beat tracking unavailable ({status.error})")

    def _serve(self, stop: threading.Event, status: _Status, name: str, backend: Any, cfg: dict[str, Any]) -> None:
        """Run a loaded backend; restart its loop after an error."""
        last_error: str | None = None
        while not stop.is_set():
            status.state = "running"
            status.error = None
            try:
                if name == "beatnet":
                    self._beatnet_loop(stop, backend)
                elif name == "madmom":
                    self._madmom_loop(stop, backend, cfg)
                else:
                    self._tags_loop(stop, status, backend, cfg)
                return
            except Exception as exc:  # noqa: BLE001
                status.state = "error"
                status.error = f"{type(exc).__name__}: {exc}"
                if status.error != last_error:
                    print(f"[ML] {name} failed ({status.error}); retrying every 3 s")
                    last_error = status.error
                stop.wait(3.0)

    def _beatnet_loop(self, stop: threading.Event, backend: BeatNetBackend) -> None:
        cursor = None
        resampler: StreamResampler | None = None
        pending = np.zeros(0, dtype=np.float32)
        hop = backend.hop
        backlog_limit = int(0.5 * backend.rate)
        while not stop.is_set():
            data, cursor, rate, reset, t_end = self.tap.read_since(cursor)
            if reset or resampler is None or (rate and resampler.src_rate != rate):
                resampler = StreamResampler(rate, backend.rate) if rate > 0 else None
                pending = np.zeros(0, dtype=np.float32)
            if resampler is None or data.size == 0:
                stop.wait(0.01)
                continue
            pending = np.concatenate((pending, resampler.process(data)))
            if pending.size > backlog_limit:
                # Fell behind real time (slow CPU): drop audio, keep the beat live.
                pending = pending[-4 * hop:]
            while pending.size >= hop and not stop.is_set():
                frame, pending = pending[:hop], pending[hop:]
                # Stamp beats with the capture time of the hop's last sample,
                # so tempo stays right even when hops are processed in bursts.
                hop_end = t_end - pending.size / float(backend.rate)
                for downbeat in backend.step(frame):
                    self._note_detection(stop, hop_end - BEATNET_DELAY_SEC, downbeat)

    def _madmom_loop(self, stop: threading.Event, backend: MadmomBackend, cfg: dict[str, Any]) -> None:
        interval = float(cfg["madmom_interval_sec"])
        window_sec = float(cfg["madmom_window_sec"])
        while not stop.wait(interval):
            samples, rate, t_end = self.tap.latest(window_sec)
            if rate <= 0 or samples.size < int(3.0 * rate):
                continue
            if float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) < SILENCE_RMS:
                with self._lock:
                    self._clock.reset()
                    self._clock_active = False
                continue
            audio = resample(samples, rate, backend.rate)
            duration = samples.size / float(rate)
            times, positions = backend.analyze(audio)
            if times.size == 0 or stop.is_set():
                continue
            absolute = t_end - duration + times
            with self._lock:
                if self._clock.update(absolute, positions, time.monotonic()):
                    self._clock_active = True

    # -- tag worker

    def _run_tags(self, stop: threading.Event, status: _Status, choice: str, cfg: dict[str, Any]) -> None:
        candidates = ["panns", "yamnet"] if choice == "auto" else [choice]
        reasons: list[str] = []

        def note(state_name: str) -> None:
            status.state = state_name

        for name in candidates:
            if stop.is_set():
                return
            status.backend = name
            status.state = "loading"
            status.error = None
            try:
                threads = cfg["cpu_threads"]
                backend: Any = (
                    PannsBackend(cfg["device"], note, stop, threads) if name == "panns" else YamnetBackend(note, threads)
                )
            except BackendUnavailable as exc:
                reasons.append(str(exc))
                continue
            except Exception as exc:  # noqa: BLE001
                reasons.append(f"{name}: {type(exc).__name__}: {exc}")
                continue
            print(f"[ML] Sound tagger: {name}")
            self._serve(stop, status, name, backend, cfg)
            return
        status.backend = None
        status.state = "unavailable"
        status.error = "; ".join(reasons) or "no sound tagger"
        print(f"[ML] Sound tagging unavailable ({status.error})")

    def _tags_loop(self, stop: threading.Event, status: _Status, backend: Any, cfg: dict[str, Any]) -> None:
        interval = float(cfg["classify_interval_sec"])
        window_sec = float(cfg["classify_window_sec"])
        smoothed: np.ndarray | None = None
        while not stop.wait(interval):
            samples, rate, _t_end = self.tap.latest(window_sec)
            if rate <= 0 or samples.size < int(0.5 * rate):
                continue
            if float(np.sqrt(np.mean(np.square(samples, dtype=np.float64)))) < SILENCE_RMS:
                smoothed = None
                self._set_labels(stop, {}, [])
                continue
            scores = backend.scores(resample(samples, rate, backend.rate))
            if scores.size != len(backend.labels):
                raise RuntimeError(f"{scores.size} scores for {len(backend.labels)} labels")
            smoothed = scores if smoothed is None else 0.5 * smoothed + 0.5 * scores
            order = np.argsort(smoothed)[::-1]
            table = {backend.labels[i].lower(): float(smoothed[i]) for i in order[:40]}
            top = [(backend.labels[i], float(smoothed[i])) for i in order[:5] if smoothed[i] >= 0.05]
            self._set_labels(stop, table, top)

    def _set_labels(self, stop: threading.Event, table: dict[str, float], top: list[tuple[str, float]]) -> None:
        if stop.is_set():
            return
        with self._lock:
            self._label_scores = table
            self._top_labels = top
