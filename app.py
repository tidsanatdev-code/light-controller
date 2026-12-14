import argparse
import asyncio
import copy
import ctypes
import json
import math
import os
import threading
import time
import warnings
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import numpy as np
import uvicorn
import websockets
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel

import aim
import audio_ml
import dmx_output
import nodegraph
import spectrum

# `soundcard` is optional. It is missing on some installs and can raise more
# than ImportError at import time (e.g. no audio server on Linux). Without it
# the app still runs; audio-reactive output stays off and the UI says why.
try:
    import soundcard as sc
    SOUNDCARD_IMPORT_ERROR: str | None = None
except Exception as _soundcard_exc:  # noqa: BLE001 - any failure means "no audio"
    sc = None
    SOUNDCARD_IMPORT_ERROR = f"{type(_soundcard_exc).__name__}: {_soundcard_exc}"

# Compatibility shim for `soundcard` on NumPy 2.x
_orig_fromstring = np.fromstring
def _safe_fromstring(string, dtype=float, count=-1, *, sep="", like=None):
    if sep == "":
        return np.frombuffer(string, dtype=dtype, count=count)
    return _orig_fromstring(string, dtype=dtype, count=count, sep=sep, like=like)
np.fromstring = _safe_fromstring

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"
CONFIG_DIR = BASE_DIR / "config"
CONFIG_FILE = CONFIG_DIR / "config.json"
PRESETS_FILE = CONFIG_DIR / "presets.json"
NODES_FILE = CONFIG_DIR / "nodes.json"

# Off by default; set LIGHTCONTROLLER_DEBUG=1 to print once-per-second kick stats.
DEBUG_KICK = os.environ.get("LIGHTCONTROLLER_DEBUG") == "1"
# Off by default; set APP_PERF=1 to print once-per-second telemetry send stats.
APP_PERF = os.environ.get("APP_PERF") == "1"


def _read_verbose_env() -> int:
    try:
        return max(0, int(os.environ.get("APP_VERBOSE", "0")))
    except (TypeError, ValueError):
        return 0


# Opt-in diagnostics: `python app.py --verbose [LEVEL]`, `-v`, or APP_VERBOSE.
# Level 1 adds read-back summaries, adoption/holds and the S/P/T counters;
# level 2 adds per-poll details. Connect/disconnect, audio device, config
# applied and real errors stay unconditional.
VERBOSE = _read_verbose_env()
_vlog_last: dict[str, float] = {}


def vlog(level: int, message: str, key: str | None = None) -> None:
    """Print a timestamped verbose line, at most once per second per key."""
    if VERBOSE < level:
        return
    now = time.monotonic()
    rate_key = key if key is not None else message
    last = _vlog_last.get(rate_key)
    if last is not None and now - last < 1.0:
        return
    _vlog_last[rate_key] = now
    print(f"{time.strftime('%H:%M:%S')} {message}")


def configure_verbose_from_argv() -> None:
    """Parse `--verbose [LEVEL]` / `-v` before uvicorn starts."""
    global VERBOSE
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument(
        "-v",
        "--verbose",
        nargs="?",
        const=1,
        type=int,
        default=None,
        metavar="LEVEL",
    )
    args, _unknown = parser.parse_known_args()
    if args.verbose is not None:
        VERBOSE = max(0, int(args.verbose))
    else:
        VERBOSE = _read_verbose_env()
    os.environ["APP_VERBOSE"] = str(VERBOSE)

# QLC+ Simple Desk read-back. The bridge polls channels 1..64 plus any fixture
# span per active universe so the UI can show values edited directly in QLC+
# without giving the audio engine a second source of truth.
QLC_POLL_DEFAULT_HZ = 10.0
QLC_POLL_AUDIO_ON_HZ = 5.0
QLC_POLL_AUDIO_OFF_HZ = 10.0
QLC_POLL_MAX_HZ = 15.0
READBACK_FRESH_SEC = 0.6
READBACK_POLL_TIMEOUT_SEC = 0.25
POLL_FAIL_BACKOFF_SEC = 0.5
SENT_HISTORY_SEC = 0.25
ADOPT_VALUE_DELTA = 2
ADOPT_MIN_GAP_SEC = 0.05
ADOPT_IGNORE_SEC = 0.5
ADOPT_QLC_EDITS = True
# A first-poll candidate suspends engine writes for its channel so the second
# poll can still see the QLC+ value instead of the next 45 Hz engine frame.
QLC_HOLD_MIN_SEC = 0.5
QLC_HOLD_POLLS = 3.0
# Audio-driven channels skip small updates: edit detection already treats
# +/-2 as the same value, and fewer CH messages keeps QLC+ Simple Desk
# responsive. A value that stops moving is sent exactly after a short settle,
# so the final output still matches the engine. Manual fader channels always
# send exactly what the user set.
AUDIO_SEND_MIN_DELTA = max(1, int(os.environ.get("AUDIO_SEND_DELTA", "3")))
AUDIO_SETTLE_SEC = 0.15
# Absolute per-channel pacing: at most one CH write per 50 ms (20 Hz).
# The DMX frame rate stays ~45 Hz and the latest value always wins.
CH_SEND_MIN_INTERVAL_SEC = 0.05

# All White overlay level (runtime-only feature; see state.white_universes).
ALL_WHITE_LEVEL = 255
QLC_SEND_TIMEOUT_SEC = 0.5
DMX_FRAME_SEC = 0.022

DEFAULT_CONFIG: dict[str, Any] = {
    "server": {"host": "127.0.0.1", "port": 8000, "open_browser": True},
    "qlc": {
        "ws_url": "ws://127.0.0.1:9999/qlcplusWS",
        "reconnect_interval_sec": 2.0,
        "blackout_channels": 64,
    },
    # DMX output backend: "qlc" (default, QLC+ WebSocket), "artnet" or "sacn".
    "output": copy.deepcopy(dmx_output.DEFAULT_OUTPUT_CONFIG),
    "audio": {
        "sample_rate": 48000,
        "block_size": 1024,
        "noise_gate": 0.004,
        "attack_rate": 0.32,
        "silence_hold_sec": 1.5,
        "bands": {
            "bass_hz": [25, 150],
            "mid_hz": [150, 2000],
            "high_hz": [2000, 12000],
        },
        "spectrum": {
            "bins": 96,
            "tilt_db_per_oct": 3.0,
            "floor_db": -90.0,
        },
        # Optional ML analysis (BeatNet / madmom beats, PANNs / YAMNet tags,
        # automatic scenes). Missing packages leave the onset detector in charge.
        "ml": copy.deepcopy(audio_ml.DEFAULT_CONFIG),
    },
    "lighting": {
        "audio_enabled": True,
        "audio_mode": "full",
        "min_brightness": 0.30,
        "max_brightness": 0.72,
        "kick_boost": 0.35,
        "beat_sensitivity": 1.55,
        "attack_rate": 0.32,
        "decay": 0.88,
        "beat_decay": 0.84,
        "peak_hold_ms": 90,
        "decay_curve": "exp",
        "white_channel_max": 0,
        "color_floor": {"r": 0.45, "g": 0.35, "b": 0.45},
        "moving_head": {"pan_range": 75, "tilt_range": 52, "sweep_speed": 1.2},
        "beam_spread": 68,
    },
    "trusses": [
        {"id": "truss_1", "label": "Back Truss", "y": 0.12},
        {"id": "truss_2", "label": "Front Truss", "y": 0.29},
    ],
    "nodes": {"enable_on_start": False, "max_flash_hz": 3.0, "guard_raw_dmx": True},
    "aim": {
        "stage_width_m": 8.0,
        "stage_depth_m": 6.0,
        "truss_height_m": 4.5,
        "glide_sec": 0.10,
        "max_speed_deg_s": 300,
        "release_sec": 1.0,
        "follow_hold": True,
    },
    "fixtures": [
        {
            "id": "fx_1",
            "label": "Beam L",
            "universe": 1,
            "start_addr": 1,
            "mode": "MOVING",
            "truss_id": "truss_1",
            "x": 0.18,
            "y": 0.12,
            "audio_sync": True,
        },
        {
            "id": "fx_2",
            "label": "Wash L",
            "universe": 1,
            "start_addr": 8,
            "mode": "DRGBW",
            "truss_id": "truss_2",
            "x": 0.36,
            "y": 0.29,
            "audio_sync": True,
        },
        {
            "id": "fx_3",
            "label": "Wash R",
            "universe": 2,
            "start_addr": 1,
            "mode": "DRGBW",
            "truss_id": "truss_2",
            "x": 0.64,
            "y": 0.29,
            "audio_sync": True,
        },
        {
            "id": "fx_4",
            "label": "Beam R",
            "universe": 2,
            "start_addr": 6,
            "mode": "MOVING",
            "truss_id": "truss_1",
            "x": 0.82,
            "y": 0.12,
            "audio_sync": True,
        },
    ],
}


def deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(result.get(k), dict):
            result[k] = deep_merge(result[k], v)
        else:
            result[k] = copy.deepcopy(v)
    return result


def normalize_trusses(raw_trusses: list[Any] | None) -> list[dict[str, Any]]:
    if not raw_trusses or not isinstance(raw_trusses, list):
        return copy.deepcopy(DEFAULT_CONFIG["trusses"])
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_trusses):
        if not isinstance(item, dict):
            continue
        default_y = round(min(0.62, 0.12 + idx * 0.15), 3)
        y = finite_float(item.get("y", default_y), default_y)
        truss = {
            "id": str(item.get("id") or f"truss_{idx + 1}"),
            "label": str(item.get("label") or f"Row {idx + 1}"),
            "y": max(0.08, min(0.64, y)),
        }
        raw_height = item.get("height_m")
        if raw_height is not None:
            try:
                height_m = float(raw_height)
            except (TypeError, ValueError):
                height_m = None
            if height_m is not None and math.isfinite(height_m):
                truss["height_m"] = max(0.3, min(30.0, height_m))
        normalized.append(truss)
        if len(normalized) >= 5:
            break
    return normalized or copy.deepcopy(DEFAULT_CONFIG["trusses"])


def normalize_fixtures(raw_fixtures: list[Any], trusses: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    active_trusses = trusses or copy.deepcopy(DEFAULT_CONFIG["trusses"])
    truss_map = {t["id"]: t["y"] for t in active_trusses}
    fallback_truss = active_trusses[0]

    normalized: list[dict[str, Any]] = []
    total = max(1, len(raw_fixtures))
    for idx, item in enumerate(raw_fixtures):
        if not isinstance(item, dict):
            continue
        default_x = round(0.15 + (0.70 * idx / max(1, total - 1)), 3) if total > 1 else 0.50
        tid = str(item.get("truss_id") or fallback_truss["id"])
        valid_tid = tid if tid in truss_map else fallback_truss["id"]
        default_y = truss_map.get(
            valid_tid,
            finite_float(item.get("y", fallback_truss["y"]), 0.12),
        )
        try:
            universe = clamp_universe(int(item.get("universe", 1)))
            mode = str(item.get("mode", "DRGBW")).upper()
            width = fixture_channel_width(mode)
            start_addr = max(1, min(512 - width + 1, int(item.get("start_addr", 1))))
        except (TypeError, ValueError):
            continue
        x = max(0.06, min(0.94, finite_float(item.get("x", default_x), default_x)))
        y = max(0.08, min(0.66, finite_float(item.get("y", default_y), default_y)))
        fixture = {
            "id": str(item.get("id") or f"fx_{idx + 1}"),
            "label": str(item.get("label") or f"Light {idx + 1}"),
            "universe": universe,
            "start_addr": start_addr,
            "mode": mode,
            "truss_id": valid_tid,
            "x": x,
            "y": y,
            "audio_sync": bool(item.get("audio_sync", True)),
        }
        if isinstance(item.get("aim"), dict):
            fixture["aim"] = aim.normalize_calibration(item["aim"])
        normalized.append(fixture)
    return normalized


def ensure_config_file() -> dict[str, Any]:
    if not CONFIG_FILE.exists():
        CONFIG_FILE.write_text(json.dumps(DEFAULT_CONFIG, indent=2), encoding="utf-8")
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        raw = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
        return deep_merge(DEFAULT_CONFIG, raw)
    except Exception:
        return copy.deepcopy(DEFAULT_CONFIG)


def load_presets_from_disk(
    fallback_trusses: list[dict[str, Any]],
    fallback_fixtures: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    if PRESETS_FILE.exists():
        try:
            data = json.loads(PRESETS_FILE.read_text(encoding="utf-8"))
            if isinstance(data, dict) and data:
                return data
        except Exception as exc:
            print(f"[Presets] Failed to read {PRESETS_FILE}: {exc}")

    default_presets = {
        "2-Row Stage (Default)": {
            "audio_mode": "full",
            "beat_sensitivity": 1.55,
            "attack_rate": 0.32,
            "decay": 0.88,
            "beat_decay": 0.84,
            "peak_hold_ms": 90,
            "decay_curve": "exp",
            "min_brightness": 0.30,
            "max_brightness": 0.72,
            "kick_boost": 0.35,
            "beam_spread": 68,
            "trusses": copy.deepcopy(fallback_trusses),
            "fixtures": copy.deepcopy(fallback_fixtures),
        },
        "4-Wash Single Row": {
            "audio_mode": "full",
            "beat_sensitivity": 1.55,
            "attack_rate": 0.32,
            "decay": 0.88,
            "beat_decay": 0.84,
            "peak_hold_ms": 90,
            "decay_curve": "exp",
            "min_brightness": 0.30,
            "max_brightness": 0.72,
            "kick_boost": 0.35,
            "beam_spread": 74,
            "trusses": [{"id": "truss_main", "label": "Main Truss", "y": 0.16}],
            "fixtures": [
                {"id": "fx_w1", "label": "Wash L1", "universe": 1, "start_addr": 1, "mode": "DRGBW", "truss_id": "truss_main", "x": 0.20, "y": 0.16, "audio_sync": True},
                {"id": "fx_w2", "label": "Wash L2", "universe": 1, "start_addr": 6, "mode": "DRGBW", "truss_id": "truss_main", "x": 0.40, "y": 0.16, "audio_sync": True},
                {"id": "fx_w3", "label": "Wash R1", "universe": 2, "start_addr": 1, "mode": "DRGBW", "truss_id": "truss_main", "x": 0.60, "y": 0.16, "audio_sync": True},
                {"id": "fx_w4", "label": "Wash R2", "universe": 2, "start_addr": 6, "mode": "DRGBW", "truss_id": "truss_main", "x": 0.80, "y": 0.16, "audio_sync": True},
            ],
        },
    }
    PRESETS_FILE.write_text(json.dumps(default_presets, indent=2), encoding="utf-8")
    return default_presets


def kick_onset_ratio(sensitivity: float) -> float:
    """Onset threshold above the rolling baseline; higher Beat Sensitivity = lower."""
    s = max(1.15, min(2.30, float(sensitivity)))
    return max(0.06, 0.36 - (s - 1.15) * 0.27)


def kick_release_tau(beat_decay: float) -> float:
    """Map Kick Release (0.55..0.99) to an exponential time constant (40..240 ms)."""
    d = max(0.55, min(0.99, float(beat_decay)))
    return 0.04 + (d - 0.55) / (0.99 - 0.55) * (0.24 - 0.04)


def shape_envelope_curve(value: float, curve: str) -> float:
    v = max(0.0, min(1.0, value))
    if curve == "cubic":
        return v ** 1.85
    if curve == "log":
        return 1.0 - ((1.0 - v) ** 2.2)
    return v


def channel_key(global_ch: int) -> tuple[int, int]:
    """Map a 1-based global DMX channel to its (universe, channel) pair."""
    ch = max(1, min(2048, int(global_ch)))
    return (ch - 1) // 512 + 1, (ch - 1) % 512 + 1


def clamp_universe(universe: int) -> int:
    """Clamp a universe number to the four universes the bridge supports."""
    return max(1, min(4, int(universe)))


FIXTURE_CHANNEL_WIDTHS = {"RGB": 3, "DRGBW": 5, "MOVING": 7}


def fixture_channel_width(mode: str) -> int:
    return FIXTURE_CHANNEL_WIDTHS.get(str(mode).upper(), 5)


def fixture_channel_keys(fixtures: list[dict[str, Any]]) -> set[tuple[int, int]]:
    """Every (universe, channel) a fixture list occupies."""
    keys: set[tuple[int, int]] = set()
    for fx in fixtures:
        try:
            universe = clamp_universe(int(fx.get("universe", 1)))
            start = int(fx.get("start_addr", 1))
        except (TypeError, ValueError):
            continue
        width = fixture_channel_width(fx.get("mode", "DRGBW"))
        for channel in range(start, min(512, start + width - 1) + 1):
            keys.add((universe, channel))
    return keys


def finite_float(value: Any, default: float) -> float:
    """Coerce a config value to a finite float, falling back to the default."""
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def normalize_band(raw: Any, default: tuple[float, float]) -> tuple[float, float]:
    """Accept only a finite, ordered two-value frequency band."""
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return default
    low = finite_float(raw[0], default[0])
    high = finite_float(raw[1], default[1])
    if low < 0.0 or high <= low:
        return default
    return low, high


def qlc_poll_hz() -> float:
    """Poll rate: 5 Hz while audio drives 45 Hz writes, 10 Hz when it is off.

    QLC_POLL_HZ still overrides both (0 disables polling); 15 Hz is the cap.
    """
    raw = os.environ.get("QLC_POLL_HZ")
    if raw is None or raw.strip() == "":
        hz = QLC_POLL_AUDIO_ON_HZ if state.audio_enabled else QLC_POLL_AUDIO_OFF_HZ
    else:
        try:
            hz = float(raw)
        except (TypeError, ValueError):
            hz = QLC_POLL_DEFAULT_HZ
    if hz <= 0.0:
        return 0.0
    return min(hz, QLC_POLL_MAX_HZ)


class Phase0Stats:
    """Cheap S/P/T counters for the Phase 0 verbose baseline.

    S: DMX frames, websocket messages and send wait.
    P: poll requests, reply size, RTT and timeouts.
    T: telemetry frames, gap and channel-change frequency.
    """

    def __init__(self) -> None:
        self.window_start = time.monotonic()
        self.dmx_frames = 0
        self.dmx_last = 0.0
        self.dmx_gap_max = 0.0
        self.messages_sent = 0
        self.send_wait_max = 0.0
        self.send_delta_1 = 0
        self.send_delta_2 = 0
        self.send_delta_3p = 0
        self.poll_requests = 0
        self.poll_timeouts = 0
        self.poll_rtt_sum = 0.0
        self.poll_rtt_max = 0.0
        self.poll_rtt_n = 0
        self.poll_reply_bytes = 0
        self.poll_reply_n = 0
        self.telemetry_frames = 0
        self.telemetry_last = 0.0
        self.telemetry_gap_max = 0.0
        self.channel_changes = 0
        self.last_channels: dict[str, int] = {}

    def note_dmx_frame(self, now: float) -> None:
        self.dmx_frames += 1
        if self.dmx_last:
            self.dmx_gap_max = max(
                self.dmx_gap_max, (now - self.dmx_last) * 1000.0
            )
        self.dmx_last = now

    def note_send(self, wait_sec: float) -> None:
        self.messages_sent += 1
        self.send_wait_max = max(self.send_wait_max, wait_sec * 1000.0)

    def note_send_delta(self, delta: int) -> None:
        if delta <= 1:
            self.send_delta_1 += 1
        elif delta == 2:
            self.send_delta_2 += 1
        else:
            self.send_delta_3p += 1

    def note_poll_request(self) -> None:
        self.poll_requests += 1

    def note_poll_timeout(self) -> None:
        self.poll_timeouts += 1

    def note_poll_reply(self, rtt_sec: float, size_bytes: int) -> None:
        rtt_ms = rtt_sec * 1000.0
        self.poll_rtt_sum += rtt_ms
        self.poll_rtt_max = max(self.poll_rtt_max, rtt_ms)
        self.poll_rtt_n += 1
        self.poll_reply_bytes += size_bytes
        self.poll_reply_n += 1

    def note_telemetry(self, now: float, channels: dict[str, int]) -> None:
        self.telemetry_frames += 1
        if self.telemetry_last:
            self.telemetry_gap_max = max(
                self.telemetry_gap_max, (now - self.telemetry_last) * 1000.0
            )
        self.telemetry_last = now
        if self.last_channels:
            keys = set(channels) | set(self.last_channels)
            self.channel_changes += sum(
                1 for key in keys if channels.get(key) != self.last_channels.get(key)
            )
        self.last_channels = dict(channels)

    def take_line(self, now: float) -> str:
        elapsed = max(0.001, now - self.window_start)
        rtt_avg = self.poll_rtt_sum / self.poll_rtt_n if self.poll_rtt_n else 0.0
        reply_avg = (
            self.poll_reply_bytes / self.poll_reply_n if self.poll_reply_n else 0.0
        )
        deltas = self.send_delta_1 + self.send_delta_2 + self.send_delta_3p
        delta_text = ""
        if deltas:
            delta_text = (
                f" d1 {self.send_delta_1 * 100 / deltas:.0f}%"
                f" d2 {self.send_delta_2 * 100 / deltas:.0f}%"
                f" d3+ {self.send_delta_3p * 100 / deltas:.0f}%"
            )
        line = (
            f"S {self.dmx_frames / elapsed:.1f} frames/s "
            f"max_gap {self.dmx_gap_max:.1f} ms "
            f"sent {self.messages_sent / elapsed:.1f}/s "
            f"max_send {self.send_wait_max:.2f} ms{delta_text} | "
            f"P {self.poll_requests / elapsed:.1f} req/s "
            f"reply {reply_avg:.0f} B "
            f"rtt {rtt_avg:.1f}/{self.poll_rtt_max:.1f} ms "
            f"timeouts {self.poll_timeouts} | "
            f"T {self.telemetry_frames / elapsed:.1f} frames/s "
            f"max_gap {self.telemetry_gap_max:.1f} ms "
            f"chg {self.channel_changes / elapsed:.1f}/s"
        )
        self.window_start = now
        self.dmx_frames = 0
        self.dmx_gap_max = 0.0
        self.messages_sent = 0
        self.send_wait_max = 0.0
        self.send_delta_1 = 0
        self.send_delta_2 = 0
        self.send_delta_3p = 0
        self.poll_requests = 0
        self.poll_timeouts = 0
        self.poll_rtt_sum = 0.0
        self.poll_rtt_max = 0.0
        self.poll_rtt_n = 0
        self.poll_reply_bytes = 0
        self.poll_reply_n = 0
        self.telemetry_frames = 0
        self.telemetry_gap_max = 0.0
        self.channel_changes = 0
        return line


phase0_stats = Phase0Stats()


async def phase0_stats_loop() -> None:
    """Print the S/P/T baseline once per second when verbose level 1+."""
    if VERBOSE < 1:
        return
    phase0_stats.window_start = time.monotonic()
    while True:
        await asyncio.sleep(1.0)
        now = time.monotonic()
        line = phase0_stats.take_line(now)
        print(f"{time.strftime('%H:%M:%S')} [P0] {line}")


def parse_channels_values_reply(
    message: str,
    expected_count: int,
) -> list[tuple[int, int, bool | None]]:
    """Parse a QLC+ getChannelsValues reply.

    QLC+ 5 replies with four fields per channel (channel|value|type|override),
    while older/documented builds use three (channel|value|type). The universe
    is not echoed, so the caller has to match the reply to its request.
    """
    parts = message.split("|")
    if len(parts) < 3 or parts[0] != "QLC+API" or parts[1] != "getChannelsValues":
        raise ValueError("not a getChannelsValues reply")
    body = list(parts[2:])
    while body and body[-1] == "":
        body.pop()

    if expected_count > 0 and len(body) == expected_count * 4:
        stride = 4
    elif expected_count > 0 and len(body) == expected_count * 3:
        stride = 3
    elif len(body) % 4 == 0:
        stride = 4
    elif len(body) % 3 == 0:
        stride = 3
    else:
        raise ValueError("reply payload has an unsupported size")

    if len(body) % stride != 0:
        raise ValueError("reply payload is not a whole number of rows")

    rows: list[tuple[int, int, bool | None]] = []
    for i in range(0, len(body), stride):
        try:
            channel = int(body[i])
            value = int(body[i + 1])
        except (TypeError, ValueError) as exc:
            raise ValueError("reply contains a non-numeric channel/value") from exc
        overridden: bool | None = None
        if stride == 4:
            flag = body[i + 3].strip().lower()
            overridden = flag in ("1", "true")
        rows.append((channel, value, overridden))
    if expected_count > 0 and len(rows) != expected_count:
        raise ValueError("reply row count does not match the request")
    return rows


def merge_readback_channels(
    sent: dict[int, int],
    readback: dict[int, bytearray],
    readback_at: dict[int, float],
    now: float,
    fresh_sec: float = READBACK_FRESH_SEC,
    sent_recent: dict[int, list[tuple[float, int]]] | None = None,
    readback_count: dict[int, int] | None = None,
) -> dict[int, int]:
    """Overlay fresh QLC+ read-back values on the values last sent.

    Channels written within SENT_HISTORY_SEC keep the value the engine just
    sent. A poll reply describes QLC+ before those writes, so overlaying it
    would quantise the UI to the poll rate and make faders look stuttery.
    """
    merged = dict(sent)
    cutoff = now - SENT_HISTORY_SEC
    for universe, values in readback.items():
        timestamp = readback_at.get(universe)
        if timestamp is None or (now - timestamp) > fresh_sec:
            continue
        offset = (int(universe) - 1) * 512
        limit = 512
        if readback_count is not None:
            # Only channels covered by the last poll are fresh. Values above the
            # poll span may be years old, so merging them would freeze the UI.
            limit = max(0, min(512, int(readback_count.get(universe, 0))))
        for index, value in enumerate(values[:limit]):
            global_ch = offset + index + 1
            if value > 0 or global_ch in merged:
                if sent_recent is not None:
                    history = sent_recent.get(global_ch)
                    if history and history[-1][0] >= cutoff:
                        continue
                merged[global_ch] = int(value)
    return merged


def active_channel_payload(channels: dict[int, int]) -> dict[str, int]:
    """Keep the existing telemetry/snapshot channel payload shape."""
    return {str(ch): val for ch, val in channels.items() if val > 0}


def drop_held_channels(
    updates: list[tuple[int, int]],
    held: set[int],
) -> list[tuple[int, int]]:
    """Remove channels whose QLC+ edit is awaiting a second-poll confirmation."""
    if not held:
        return updates
    return [(ch, val) for ch, val in updates if int(ch) not in held]


def adoption_allowed(
    functions: list[dict[str, Any]],
    grand_master: int,
    now: float,
    ignore_until: float,
) -> bool:
    """Phase 2 adoption gates shared by the bridge and its tests."""
    if not ADOPT_QLC_EDITS:
        return False
    if any(bool(fn.get("active")) for fn in functions):
        return False
    if int(grand_master) != 255:
        return False
    if now < ignore_until:
        return False
    return True


PROTECTED_MAX_ENTRIES = 64
PROTECTED_ACTIONS = ("hold", "skip")
_PROTECTED_MISSING = object()


def coerce_protected_entry(raw: Any) -> tuple[dict[str, Any] | None, str | None]:
    """Coerce one raw entry into canonical form; (None, reason) when invalid."""
    if not isinstance(raw, dict):
        return None, "entry must be an object"
    try:
        universe = clamp_universe(int(raw.get("universe", 1)))
    except (TypeError, ValueError):
        return None, "universe must be a number 1-4"
    channels = raw.get("channels")
    if not isinstance(channels, str) or not channels.strip():
        return None, "channels must be text"
    action = str(raw.get("action", "hold"))
    if action not in PROTECTED_ACTIONS:
        return None, f"action must be one of {', '.join(PROTECTED_ACTIONS)}"
    try:
        value = int(finite_float(raw.get("value", 0), 0))
    except (TypeError, ValueError):
        return None, "value must be a number 0-255"
    value = max(0, min(255, 0 if action == "skip" else value))
    try:
        expression = nodegraph.channel_list_to_expression(channels)
        nodegraph.select_channels(str(universe), expression, 1, 512)
    except nodegraph.ExprError as exc:
        return None, f"channels: {exc}"
    return {
        "universe": universe,
        "channels": channels.strip(),
        "action": action,
        "value": value,
    }, None


def normalize_protected_channels(raw: Any) -> list[dict[str, Any]]:
    """Normalize a stored list; invalid entries are dropped with a log line."""
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for raw_entry in raw[:PROTECTED_MAX_ENTRIES]:
        entry, reason = coerce_protected_entry(raw_entry)
        if entry is None:
            print(f"[Output] Dropping invalid protected channel entry: {reason}")
            continue
        result.append(entry)
    if isinstance(raw, list) and len(raw) > PROTECTED_MAX_ENTRIES:
        print(f"[Output] Protected channels: keeping only the first {PROTECTED_MAX_ENTRIES} entries")
    return result


def validate_protected_entries(raw: Any) -> tuple[list[dict[str, Any]] | None, str | None]:
    """Strict validation for a client apply; keeps the old setting on error."""
    if not isinstance(raw, list):
        return None, "entries must be a list"
    if len(raw) > PROTECTED_MAX_ENTRIES:
        return None, f"at most {PROTECTED_MAX_ENTRIES} entries are allowed"
    result: list[dict[str, Any]] = []
    for raw_entry in raw:
        entry, reason = coerce_protected_entry(raw_entry)
        if entry is None:
            return None, reason
        result.append(entry)
    return result, None


def protected_channel_map(entries: list[dict[str, Any]]) -> dict[int, int | None]:
    """Precomputed {global_channel: hold_value | None(skip)}; O(1) lookups.

    Built only when the list changes; later entries win on overlap.
    """
    result: dict[int, int | None] = {}
    for entry in entries:
        try:
            expression = nodegraph.channel_list_to_expression(entry["channels"])
            channels = nodegraph.select_channels(str(int(entry["universe"])), expression, 1, 512)
        except (nodegraph.ExprError, KeyError, TypeError, ValueError):
            continue
        value: int | None = None if entry["action"] == "skip" else int(entry["value"])
        for channel in channels:
            result[channel] = value
    return result


def apply_protected_holds(
    updates: list[tuple[int, int]],
    protected: dict[int, int | None],
) -> list[tuple[int, int]]:
    """Append hold channels so they are enforced even with no writer.

    set_channels de-duplicates unchanged values, so re-offering the hold every
    frame adds no traffic — and after a reconnect (last_sent cleared) it makes
    the hold values the first thing that is sent again.  Skip channels are the
    choke point's job and are not appended here.
    """
    if not protected:
        return updates
    present = {channel for channel, _value in updates}
    extra = [
        (channel, value)
        for channel, value in protected.items()
        if value is not None and channel not in present
    ]
    return updates + extra if extra else updates


class QlcEditDetector:
    """Two-poll detector for Simple Desk edits that we did not send.

    A value is only a candidate when it is more than ADOPT_VALUE_DELTA levels
    away from every value sent in the recent history. A candidate must survive
    the next poll of the same universe (at least ADOPT_MIN_GAP_SEC later) before
    it is reported for adoption.
    """

    def __init__(
        self,
        delta: int = ADOPT_VALUE_DELTA,
        min_gap: float = ADOPT_MIN_GAP_SEC,
        history_sec: float = SENT_HISTORY_SEC,
    ) -> None:
        self.delta = int(delta)
        self.min_gap = float(min_gap)
        self.history_sec = float(history_sec)
        self._candidates: dict[int, dict[int, tuple[int, float]]] = {}
        # Only candidates seen after a previous poll may suspend engine writes.
        # A seed poll can be full of stale read-back values (for example right
        # after a reconnect) and must never freeze the engine on them.
        self._holds: dict[int, dict[int, tuple[int, float]]] = {}

    def reset(self) -> None:
        self._candidates.clear()
        self._holds.clear()

    def clear(self, universe: int | None = None) -> None:
        if universe is None:
            self._candidates.clear()
            self._holds.clear()
        else:
            self._candidates.pop(int(universe), None)
            self._holds.pop(int(universe), None)

    def held(self, now: float, max_age: float) -> set[int]:
        """Channels tentatively seen as edits and still awaiting confirmation."""
        fresh: set[int] = set()
        for candidates in self._holds.values():
            for global_ch, (_value, timestamp) in candidates.items():
                if (now - timestamp) <= max_age:
                    fresh.add(global_ch)
        return fresh

    def has_holds(self) -> bool:
        """True while any universe has a tentative edit awaiting confirmation."""
        return any(self._holds.values())

    def is_held(self, global_ch: int, now: float, max_age: float) -> bool:
        """Per-channel check for a send that is already in flight."""
        for candidates in self._holds.values():
            entry = candidates.get(int(global_ch))
            if entry is not None and (now - entry[1]) <= max_age:
                return True
        return False

    def has_pending(self, universe: int | None = None) -> bool:
        """True while an unchanged reply still needs a detector pass."""
        if universe is None:
            return any(self._candidates.values()) or any(self._holds.values())
        return bool(self._candidates.get(int(universe))) or bool(
            self._holds.get(int(universe))
        )

    def observe(
        self,
        *,
        universe: int,
        values: bytearray,
        overrides: bytearray | None,
        now: float,
        recent_sent: dict[int, list[tuple[float, int]]],
        tracked: set[int],
        allowed: bool,
        last_sent: dict[int, int] | None = None,
        poll_started_at: float = 0.0,
        protected: set[int] | frozenset[int] | None = None,
    ) -> list[tuple[int, int]]:
        universe = int(universe)
        if not allowed:
            self.clear(universe)
            return []

        offset = (universe - 1) * 512
        cutoff = now - self.history_sec
        current: dict[int, tuple[int, float]] = {}
        for index in range(min(512, len(values))):
            value = int(values[index])
            global_ch = offset + index + 1
            if protected and global_ch in protected:
                # A protected channel is never adopted as a manual override and
                # never suspends engine writes, whatever QLC+ reports on it.
                continue
            if value <= 0 and global_ch not in tracked and global_ch not in recent_sent:
                # Do not turn hundreds of untouched zero channels into edits.
                continue
            if overrides is not None and index < len(overrides) and overrides[index] == 0:
                # A function/output value, not a Simple Desk override.
                continue
            # A steady value that matches the last frame we sent (for example a
            # fader set from our own UI, or a blackout zero) is not an edit even
            # once it ages out of the short history window.
            if last_sent is not None and global_ch in last_sent:
                if abs(value - int(last_sent[global_ch])) <= self.delta:
                    continue
            history = recent_sent.get(global_ch, ())
            recent_values = [sent for ts, sent in history if ts >= cutoff]
            if recent_values and any(abs(value - sent) <= self.delta for sent in recent_values):
                continue
            # A reply that arrived after we wrote the same channel may describe
            # the state before that write. That is our own previous output, not
            # a QLC+ edit, so never let a late reply start a hold or adoption.
            if poll_started_at > 0.0:
                last_write = max((ts for ts, _sent in history), default=0.0)
                if last_write > poll_started_at:
                    continue
            current[global_ch] = (value, now)

        previous = self._candidates.get(universe)
        if previous is None:
            # First poll after connect/reconnect: seed only, never adopt and
            # never suspend the engine for values that may already be stale.
            self._candidates[universe] = dict(current)
            self._holds[universe] = {}
            return []

        adopted: list[tuple[int, int]] = []
        updated: dict[int, tuple[int, float]] = {}
        for global_ch, (value, _ts) in current.items():
            prev = previous.get(global_ch)
            if prev is not None and (now - prev[1]) >= self.min_gap:
                adopted.append((global_ch, value))
            elif prev is not None:
                # Too soon for the two-poll rule; keep the original timestamp.
                updated[global_ch] = (value, prev[1])
            else:
                updated[global_ch] = (value, now)
        self._candidates[universe] = updated
        self._holds[universe] = dict(updated)
        return adopted


class RigState:
    def __init__(self) -> None:
        self.config: dict[str, Any] = ensure_config_file()
        self.config_mtime: float = CONFIG_FILE.stat().st_mtime if CONFIG_FILE.exists() else 0.0
        self.config_version: int = 1
        self.config_source: str = "config.json"
        self.config_error: str | None = None

        self.qlc_connected: bool = False
        self.audio_device_name: str = "Initializing..."
        self.audio_error: str | None = None
        # False once audio capture is known not to work (soundcard missing or
        # no usable device). While False, audio-reactive output is held off.
        self.audio_available: bool = True
        # Set when audio was ON (or asked to turn ON) while unavailable, so it
        # comes back by itself once a device works again.
        self.audio_resume_pending: bool = False
        # True only when the last audio OFF transition came from a blackout.
        self.audio_paused_by_blackout: bool = False

        # Channels and manual overrides must exist before fixtures are applied:
        # replace_fixtures() drops overrides for channels a removed fixture used.
        self.channels: dict[int, int] = {}
        # Fader/tester overrides keyed by (universe, channel); the audio frame
        # is generated first and these values are layered on top each tick.
        self.manual_channels: dict[tuple[int, int], int] = {}

        # Universes forced to full white by the All White button. Runtime-only:
        # never saved to config or presets, a server restart means off.
        self.white_universes: set[int] = set()

        # Channels the app must never drive (Settings > Protected channels).
        # Bumped on every change so QlcBridge can rebuild its lookup map.
        self.protected_channels: list[dict[str, Any]] = []
        self.protected_channels_version: int = 0

        # Spectrum subscription and the latest immutable bins. The audio
        # thread replaces the tuple in one assignment; nothing mutates it.
        self.spectrum_wanted: bool = False
        self.spectrum_bins: tuple[int, ...] = ()

        # Bumped whenever audio.ml changes; ml_scene_loop hands the new
        # settings to the analyzer. active_scene names the automatic look.
        self.ml_config_version: int = 0
        self.active_scene: str | None = None

        self.apply_config_dict(self.config, initial=True)

        # Aim is runtime-only: a server restart always starts Off.
        self.aim = aim.AimState()
        self.aim_layer = aim.AimLayer()

        self.presets: dict[str, dict[str, Any]] = load_presets_from_disk(self.trusses, self.fixtures)
        self.active_preset: str = next(iter(self.presets.keys()))

        self.nodes = nodegraph.NodeRuntime(
            NODES_FILE,
            self.config.get("nodes", DEFAULT_CONFIG["nodes"]),
        )

        self.bass: float = 0.0
        self.mid: float = 0.0
        self.high: float = 0.0
        self.beat: float = 0.0
        self.beat_count: int = 0
        self.presence: float = 0.0

        self.functions: list[dict[str, Any]] = []
        # Bumped whenever the functions list or a running flag changes. The
        # telemetry loop sends the list only when this changes.
        self.functions_version: int = 0

    def mark_functions_changed(self) -> None:
        self.functions_version += 1

    def set_manual_channel(self, global_ch: int, value: int) -> None:
        self.manual_channels[channel_key(global_ch)] = max(0, min(255, int(value)))

    def clear_white_universe(self, universe: int) -> None:
        """Blackout for one universe also releases that universe's white."""
        self.white_universes.discard(int(universe))

    def set_protected_channels(self, entries: list[dict[str, Any]]) -> None:
        """Replace the protected-channel list (callers pass validated entries)."""
        self.protected_channels = list(entries)
        self.config.setdefault("output", {})["protected_channels"] = copy.deepcopy(
            self.protected_channels
        )
        self.protected_channels_version += 1

    def replace_fixtures(self, fixtures: list[dict[str, Any]]) -> None:
        """Swap the fixture list and drop state for channels it no longer uses.

        A removed or re-addressed fixture must not keep receiving a stale manual
        override from dmx_loop, and its old values must not remain in telemetry.
        """
        old_keys = fixture_channel_keys(getattr(self, "fixtures", []))
        new_keys = fixture_channel_keys(fixtures)
        self.fixtures = fixtures
        manual = getattr(self, "manual_channels", {})
        channels = getattr(self, "channels", {})
        for universe, channel in old_keys - new_keys:
            manual.pop((universe, channel), None)
            channels.pop((universe - 1) * 512 + channel, None)

    def engine_channel_keys(self) -> set[tuple[int, int]]:
        """Channels the audio-reactive engine currently writes."""
        keys: set[tuple[int, int]] = set()
        for idx, fx in enumerate(self.fixtures):
            if not fx.get("audio_sync", True):
                continue
            for ch, _value in compute_fixture_channels(fx, idx, 0.0):
                keys.add(channel_key(ch))
        nodes = getattr(self, "nodes", None)
        if nodes is not None:
            for ch in nodes.raw_channel_keys():
                keys.add(channel_key(ch))
        return keys

    def take_raw_dmx_release(self) -> list[tuple[int, int]]:
        """Zeroes for every raw DMX channel the nodes wrote, once."""
        return self.nodes.take_raw_release()

    def release_engine_manual_channels(self) -> None:
        """Drop manual overrides that the engine is about to drive again."""
        driven = self.engine_channel_keys()
        if not driven:
            return
        for key in list(self.manual_channels):
            if key in driven:
                del self.manual_channels[key]

    def set_audio_enabled(self, enabled: bool, blackout: bool = False) -> None:
        """Single OFF->ON transition point: release only engine-driven channels."""
        enabled = bool(enabled)
        if not self.audio_available:
            # No capture: remember the wish and stay off.
            self.audio_resume_pending = enabled
            enabled = False
        else:
            self.audio_resume_pending = False
        if enabled or not blackout:
            self.audio_paused_by_blackout = False
        else:
            self.audio_paused_by_blackout = True
        if enabled and not self.audio_enabled:
            self.release_engine_manual_channels()
        self.audio_enabled = enabled

    def mark_audio_unavailable(self, reason: str) -> None:
        """Hold audio-reactive output off until capture works again."""
        self.audio_device_name = "Unavailable"
        self.audio_error = reason
        if not self.audio_available:
            return
        resume = self.audio_enabled
        self.audio_available = False
        if resume:
            self.set_audio_enabled(False)
            self.audio_resume_pending = True

    def mark_audio_available(self, device_name: str) -> None:
        """Capture works: restore audio-reactive output if it was wanted."""
        self.audio_device_name = device_name
        self.audio_error = None
        if self.audio_available:
            return
        self.audio_available = True
        if self.audio_resume_pending and not self.audio_paused_by_blackout:
            self.set_audio_enabled(True)
        self.audio_resume_pending = False

    def apply_config_dict(self, cfg: dict[str, Any], initial: bool = False) -> None:
        self.config = cfg
        audio = cfg["audio"]
        lighting = cfg["lighting"]

        self.aim_config: dict[str, Any] = aim.normalize_config(cfg.get("aim"))
        self.config["aim"] = copy.deepcopy(self.aim_config)

        output_cfg = cfg.get("output")
        if not isinstance(output_cfg, dict):
            output_cfg = {}
        self.protected_channels = normalize_protected_channels(
            output_cfg.get("protected_channels")
        )
        cfg["output"] = output_cfg
        output_cfg["protected_channels"] = copy.deepcopy(self.protected_channels)
        self.protected_channels_version += 1

        self.sample_rate: int = int(finite_float(audio.get("sample_rate", 48000), 48000))
        self.block_size: int = int(finite_float(audio.get("block_size", 1024), 1024))
        self.noise_gate: float = finite_float(audio.get("noise_gate", 0.004), 0.004)
        self.silence_hold_sec: float = finite_float(audio.get("silence_hold_sec", 1.5), 1.5)

        bands = audio.get("bands", {})
        self.bass_hz: tuple[float, float] = normalize_band(bands.get("bass_hz"), (25.0, 150.0))
        self.mid_hz: tuple[float, float] = normalize_band(bands.get("mid_hz"), (150.0, 2000.0))
        self.high_hz: tuple[float, float] = normalize_band(bands.get("high_hz"), (2000.0, 12000.0))

        self.spectrum_config: dict[str, Any] = spectrum.normalize_config(audio.get("spectrum"))
        self.config["audio"]["spectrum"] = copy.deepcopy(self.spectrum_config)
        self.spectrum_bins = tuple([0] * self.spectrum_config["bins"])

        self.ml_config: dict[str, Any] = audio_ml.normalize_config(audio.get("ml"))
        self.config["audio"]["ml"] = copy.deepcopy(self.ml_config)
        self.ml_config_version += 1

        audio_enabled = bool(lighting.get("audio_enabled", True))
        self.audio_mode: str = str(lighting.get("audio_mode", "full"))
        self.min_brightness: float = finite_float(lighting.get("min_brightness", 0.30), 0.30)
        self.max_brightness: float = finite_float(lighting.get("max_brightness", 0.72), 0.72)
        self.kick_boost: float = finite_float(lighting.get("kick_boost", 0.35), 0.35)
        self.beat_sensitivity: float = finite_float(lighting.get("beat_sensitivity", 1.55), 1.55)

        # Flexible Smoothness & Decay parameters
        self.attack_rate: float = finite_float(
            lighting.get("attack_rate", audio.get("attack_rate", 0.32)), 0.32
        )
        self.decay: float = finite_float(lighting.get("decay", 0.88), 0.88)
        self.beat_decay: float = finite_float(lighting.get("beat_decay", 0.84), 0.84)
        self.peak_hold_ms: int = int(finite_float(lighting.get("peak_hold_ms", 90), 90))
        self.decay_curve: str = str(lighting.get("decay_curve", "exp"))

        self.white_channel_max: int = int(finite_float(lighting.get("white_channel_max", 0), 0))
        self.beam_spread: int = int(finite_float(lighting.get("beam_spread", 68), 68))

        cfloor = lighting.get("color_floor", {})
        self.color_floor_r: float = finite_float(cfloor.get("r", 0.45), 0.45)
        self.color_floor_g: float = finite_float(cfloor.get("g", 0.35), 0.35)
        self.color_floor_b: float = finite_float(cfloor.get("b", 0.45), 0.45)

        mh = lighting.get("moving_head", {})
        self.mh_pan_range: float = finite_float(mh.get("pan_range", 75), 75.0)
        self.mh_tilt_range: float = finite_float(mh.get("tilt_range", 52), 52.0)
        self.mh_sweep_speed: float = finite_float(mh.get("sweep_speed", 1.2), 1.2)

        self.trusses: list[dict[str, Any]] = normalize_trusses(cfg.get("trusses"))
        self.config["trusses"] = copy.deepcopy(self.trusses)

        if "fixtures" in cfg and isinstance(cfg["fixtures"], list):
            self.replace_fixtures(normalize_fixtures(cfg["fixtures"], self.trusses))
            self.config["fixtures"] = copy.deepcopy(self.fixtures)
        else:
            self.replace_fixtures(normalize_fixtures(DEFAULT_CONFIG["fixtures"], self.trusses))

        if initial:
            self.audio_enabled = audio_enabled
        else:
            self.set_audio_enabled(audio_enabled)

        if not initial:
            self.config_version += 1

    def apply_uploaded_config(
        self,
        raw_payload: str | dict[str, Any],
        filename: str = "uploaded.json",
        persist_to_disk: bool = True,
    ) -> tuple[bool, str | None]:
        try:
            parsed = json.loads(raw_payload) if isinstance(raw_payload, str) else raw_payload
            if not isinstance(parsed, dict):
                return False, "Root JSON value must be an object { ... }"

            merged = deep_merge(DEFAULT_CONFIG, parsed)
            # The running nodes section survives uploads: enable_on_start and
            # max_flash_hz are startup-only, and the switch is never persisted.
            merged["nodes"] = copy.deepcopy(self.config.get("nodes", DEFAULT_CONFIG["nodes"]))
            self.config_error = None
            self.config_source = filename
            self.apply_config_dict(merged, initial=False)

            if persist_to_disk:
                CONFIG_FILE.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
                self.config_mtime = CONFIG_FILE.stat().st_mtime

            print(f"[Config] Applied uploaded file '{filename}' (v{self.config_version})")
            return True, None
        except Exception as exc:
            err = f"Invalid config JSON: {exc}"
            self.config_error = err
            print(f"[Config] {err}")
            return False, err

    def persist_runtime_to_config(self, write_to_disk: bool = True) -> None:
        self.config["audio"]["noise_gate"] = round(self.noise_gate, 4)
        self.config["audio"]["attack_rate"] = round(self.attack_rate, 3)
        # Keep the user's choice on disk even while audio is held off.
        self.config["lighting"]["audio_enabled"] = self.audio_enabled or self.audio_resume_pending
        self.config["lighting"]["audio_mode"] = self.audio_mode
        self.config["lighting"]["min_brightness"] = round(self.min_brightness, 3)
        self.config["lighting"]["max_brightness"] = round(self.max_brightness, 3)
        self.config["lighting"]["kick_boost"] = round(self.kick_boost, 3)
        self.config["lighting"]["beat_sensitivity"] = round(self.beat_sensitivity, 3)
        self.config["lighting"]["attack_rate"] = round(self.attack_rate, 3)
        self.config["lighting"]["decay"] = round(self.decay, 3)
        self.config["lighting"]["beat_decay"] = round(self.beat_decay, 3)
        self.config["lighting"]["peak_hold_ms"] = int(self.peak_hold_ms)
        self.config["lighting"]["decay_curve"] = self.decay_curve
        self.config["lighting"]["beam_spread"] = int(self.beam_spread)
        self.config["trusses"] = copy.deepcopy(self.trusses)
        self.config["fixtures"] = copy.deepcopy(self.fixtures)
        self.config["aim"] = copy.deepcopy(self.aim_config)
        self.config["audio"]["ml"] = copy.deepcopy(self.ml_config)
        self.config.setdefault("output", {})["protected_channels"] = copy.deepcopy(
            self.protected_channels
        )
        if not write_to_disk:
            return
        CONFIG_FILE.write_text(json.dumps(self.config, indent=2), encoding="utf-8")
        self.config_mtime = CONFIG_FILE.stat().st_mtime
        self.config_error = None


state = RigState()
# Worker threads start in lifespan; until then (and in tests) it is inert.
music = audio_ml.MusicAnalyzer(state.ml_config)


class QlcBridge:
    """Manages a single auto-reconnecting WebSocket connection to QLC+ 5."""

    def __init__(self) -> None:
        self.ws: Any = None
        self.send_lock = asyncio.Lock()
        # One whole DMX frame at a time, so blackout cannot be interleaved
        # with a partially sent audio/manual frame.
        self.frame_lock = asyncio.Lock()
        self.last_sent: dict[int, int] = {}
        # Last observed value per channel and when it last changed. Used to send
        # the exact value once a slow ramp settles.
        self._observed_at: dict[int, tuple[int, float]] = {}
        self._last_send_at: dict[int, float] = {}
        # Recent writes, used to tell a QLC+ read-back from our own output.
        self.sent_recent: dict[int, list[tuple[float, int]]] = {}
        # Protected channels: {global_channel: hold_value | None(skip)}. Rebuilt
        # from state.protected_channels when its version changes; the hot path
        # is one dict lookup per channel.
        self._protected: dict[int, int | None] = {}
        self._protected_version: int = -1
        # Latest Simple Desk snapshot per universe.
        self.readback: dict[int, bytearray] = {}
        self.readback_overrides: dict[int, bytearray] = {}
        self.readback_at: dict[int, float] = {}
        # Channels 1..count were refreshed by the last reply; values beyond the
        # span may be stale and must not be merged into telemetry.
        self.readback_count: dict[int, int] = {}
        # QLC+ does not report the current Grand Master when a websocket
        # connects; it only pushes GM_VALUE on changes. Projects load at 100%,
        # and every later change is tracked from that push.
        self.grand_master: int = 255
        self._poll_future: Any = None
        self._poll_request: tuple[int, int, int] | None = None
        self._poll_started_at: float = 0.0
        # getFunctionStatus replies do not echo a function id, so they are
        # queried one at a time. Adoption stays blocked until the initial set
        # has been read, otherwise a function already running in QLC+ could be
        # missed and an edit would be adopted incorrectly.
        self._function_status_future: Any = None
        self._function_status_ready: bool = False
        self._function_status_task: Any = None
        self._function_status_retry_at: float = 0.0
        self._detector = QlcEditDetector()
        self._adopt_ignore_until: float = 0.0
        self._reported_holds: set[int] = set()
        # Audio resume can leave a stale Simple Desk snapshot mid-poll. Reset
        # the detector on OFF->ON so those values are only seeded, never held
        # or adopted, and the engine can overwrite them.
        self._audio_was_enabled: bool = bool(state.audio_enabled)
        # Console-only status dedup; error text may differ between retries.
        self._last_logged_status: str | None = None

    def protected_map(self) -> dict[int, int | None]:
        """The protected-channel lookup, rebuilt when the setting changes."""
        if state.protected_channels_version != self._protected_version:
            self._protected_version = state.protected_channels_version
            self._protected = protected_channel_map(state.protected_channels)
        return self._protected

    def note_audio_state(self) -> None:
        """Reset edit detection when audio-driven output resumes."""
        enabled = bool(state.audio_enabled)
        if enabled and not self._audio_was_enabled:
            self._detector.reset()
            self._reported_holds.clear()
        self._audio_was_enabled = enabled

    def _remember_sent(self, channel: int, value: int, now: float) -> None:
        history = self.sent_recent.setdefault(int(channel), [])
        history.append((now, int(value)))
        cutoff = now - SENT_HISTORY_SEC
        while history and history[0][0] < cutoff:
            history.pop(0)
        if len(history) > 64:
            del history[:-64]

    def _fail_poll(self) -> None:
        future = self._poll_future
        self._poll_future = None
        self._poll_request = None
        self._poll_started_at = 0.0
        if future is not None and not future.done():
            future.set_result(False)

    def _cancel_function_status_task(self) -> None:
        task = self._function_status_task
        self._function_status_task = None
        self._function_status_retry_at = 0.0
        if task is not None and not task.done():
            task.cancel()
        self._fail_function_status()

    def _fail_function_status(self) -> None:
        future = self._function_status_future
        self._function_status_future = None
        if future is not None and not future.done():
            future.set_result(None)

    def _resolve_function_status(self, status: str | None) -> None:
        future = self._function_status_future
        if future is not None and not future.done():
            future.set_result(status)

    def reset_stream_state(self) -> None:
        """Clear per-connection state so a reconnect never adopts stale data."""
        self.last_sent.clear()
        self._observed_at.clear()
        self._last_send_at.clear()
        self.sent_recent.clear()
        self.readback.clear()
        self.readback_overrides.clear()
        self.readback_at.clear()
        self.readback_count.clear()
        self._detector.reset()
        self._adopt_ignore_until = 0.0
        self._reported_holds.clear()
        self._function_status_ready = False
        self._cancel_function_status_task()
        self._fail_poll()

    def _mark_disconnected(self) -> None:
        self.ws = None
        state.qlc_connected = False
        self._fail_poll()
        self._function_status_ready = False
        self._cancel_function_status_task()
        # Do not keep showing QLC+ values while the link is down.
        self.readback.clear()
        self.readback_overrides.clear()
        self.readback_at.clear()
        self.readback_count.clear()
        self._detector.reset()
        self._reported_holds.clear()

    def _log_status(self, status: str, message: str) -> None:
        """Print a link status only when it differs from the last one logged."""
        if status == self._last_logged_status:
            return
        self._last_logged_status = status
        print(message)

    async def _close_ws_quietly(self, ws: Any) -> None:
        """Close a failed socket without letting its teardown block DMX."""
        try:
            await asyncio.wait_for(ws.close(), timeout=1.0)
        except Exception:
            pass

    async def send_raw(self, message: str) -> bool:
        if self.ws is None:
            return False
        async with self.send_lock:
            send_started = time.monotonic() if VERBOSE >= 1 else 0.0
            try:
                # A half-dead QLC+ socket must not wedge the DMX or poll loop.
                await asyncio.wait_for(
                    self.ws.send(message),
                    timeout=QLC_SEND_TIMEOUT_SEC,
                )
                if VERBOSE >= 1:
                    phase0_stats.note_send(time.monotonic() - send_started)
                return True
            except Exception:
                failed_ws = self.ws
                self.ws = None
                state.qlc_connected = False
                # Clearing self.ws alone leaves run_forever awaiting the old
                # socket forever, so it never reconnects. Closing the socket
                # ends that receive loop; do it in the background to keep the
                # DMX deadline intact.
                if failed_ws is not None and hasattr(failed_ws, "close"):
                    try:
                        asyncio.create_task(self._close_ws_quietly(failed_ws))
                    except RuntimeError:
                        pass
                return False

    async def set_channels(
        self,
        updates: list[tuple[int, int]],
        force: bool = False,
        aim_channels: set[int] | None = None,
    ) -> None:
        now = time.monotonic()
        if not force and self.send_lock.locked():
            # A poll/status send is already in flight; skip this frame instead
            # of queueing a burst behind it. The next 22 ms frame has the
            # latest values anyway.
            return
        if force:
            # A blackout (or any forced frame) must not look like an external
            # edit while QLC+ is still catching up. Set the grace before the
            # first awaited send so a poll reply arriving mid-blackout is
            # already gated.
            self._adopt_ignore_until = max(
                self._adopt_ignore_until,
                now + ADOPT_IGNORE_SEC,
            )
            self._detector.reset()
            self._reported_holds.clear()
        protected = self.protected_map()
        for ch, val in updates:
            clamped_ch = max(1, min(2048, int(ch)))
            clamped_val = max(0, min(255, int(val)))
            # Protected channels win over every writer, including forced
            # frames: skip never reaches QLC+ (or state), hold replaces the
            # value that would have been sent.
            if protected:
                hold = protected.get(clamped_ch, _PROTECTED_MISSING)
                if hold is not _PROTECTED_MISSING:
                    if hold is None:
                        continue
                    clamped_val = int(hold)
            if not force and self.is_held(clamped_ch):
                # A poll reply can create the hold while this frame is already
                # being sent; re-check each channel so the rest of the frame
                # cannot overwrite the pending edit.
                continue
            state.channels[clamped_ch] = clamped_val
            # Direct Art-Net/sACN output takes every value exactly; the
            # dead-band below only thins QLC+ WebSocket traffic.
            direct_output.set_channel(clamped_ch, clamped_val)
            observed = self._observed_at.get(clamped_ch)
            if observed is None or observed[0] != clamped_val:
                observed = (clamped_val, now)
                self._observed_at[clamped_ch] = observed
            settled = (now - observed[1]) >= AUDIO_SETTLE_SEC
            previous = self.last_sent.get(clamped_ch)
            if force or previous != clamped_val:
                delta = 255 if previous is None else abs(clamped_val - previous)
                manual = channel_key(clamped_ch) in state.manual_channels
                # Aim-driven pan/tilt bypass the sub-delta dead-band: a moving
                # head needs every level. The 0.05 s pacing still applies (the
                # value is re-offered on the next 22 ms frame, so nothing is
                # lost), which keeps Aim at about 20 Hz or better.
                aim_driven = bool(aim_channels) and clamped_ch in aim_channels
                due = (
                    force
                    or previous is None
                    or (now - self._last_send_at.get(clamped_ch, 0.0))
                    >= CH_SEND_MIN_INTERVAL_SEC
                )
                # Small engine changes are imperceptible, and a channel is
                # written at most once per pacing interval. A settled value
                # and the 0/255 endpoints are always delivered exactly.
                if (
                    not force
                    and not manual
                    and previous is not None
                    and clamped_val not in (0, 255)
                    and not settled
                    and (not due or (delta < AUDIO_SEND_MIN_DELTA and not aim_driven))
                ):
                    continue
                self.last_sent[clamped_ch] = clamped_val
                self._last_send_at[clamped_ch] = now
                self._remember_sent(clamped_ch, clamped_val, now)
                if await self.send_raw(f"CH|{clamped_ch}|{clamped_val}") and VERBOSE >= 1:
                    phase0_stats.note_send_delta(delta)

    async def request_channels(
        self,
        universe: int,
        start: int,
        count: int,
        timeout: float = READBACK_POLL_TIMEOUT_SEC,
    ) -> bool:
        """Send one getChannelsValues request and wait for its reply."""
        if self.ws is None or self._poll_future is not None:
            return False
        if VERBOSE >= 1:
            phase0_stats.note_poll_request()
        loop = asyncio.get_running_loop()
        future: Any = loop.create_future()
        self._poll_future = future
        self._poll_request = (int(universe), int(start), int(count))
        self._poll_started_at = time.monotonic()
        try:
            if not await self.send_raw(
                f"QLC+API|getChannelsValues|{int(universe)}|{int(start)}|{int(count)}"
            ):
                return False
            try:
                result = await asyncio.wait_for(future, timeout=timeout)
            except asyncio.TimeoutError:
                if VERBOSE >= 1:
                    phase0_stats.note_poll_timeout()
                return False
            return bool(result)
        finally:
            if self._poll_future is future:
                self._poll_future = None
                self._poll_request = None
                self._poll_started_at = 0.0

    def poll_universes(self) -> list[int]:
        universes = {1, 2}
        for fixture in state.fixtures:
            universes.add(int(fixture.get("universe", 1)))
        return sorted(u for u in universes if 1 <= u <= 4)

    def _hold_max_age(self) -> float:
        hz = qlc_poll_hz()
        max_age = QLC_HOLD_MIN_SEC
        if hz > 0.0:
            # A full cycle polls every universe once, so the next poll of the
            # same universe is roughly len(universes) cycle periods away.
            cycles = max(1, len(self.poll_universes()))
            max_age = max(max_age, QLC_HOLD_POLLS * cycles / hz)
        return max_age

    def held_channels(self, now: float | None = None) -> set[int]:
        """Channels a pending QLC+ edit has temporarily removed from our output."""
        # Fast path: with no pending edit there is nothing to hold, and the
        # max-age lookup (env + fixture scan) would run every DMX frame.
        if not self._detector.has_holds():
            return set()
        if now is None:
            now = time.monotonic()
        return self._detector.held(now, self._hold_max_age())

    def is_held(self, global_ch: int, now: float | None = None) -> bool:
        # Called once per channel per frame from set_channels; skip the
        # max-age lookup entirely in the common no-hold case.
        if not self._detector.has_holds():
            return False
        if now is None:
            now = time.monotonic()
        return self._detector.is_held(global_ch, now, self._hold_max_age())

    async def poll_loop(self) -> None:
        """Poll Simple Desk read-back while at least one UI client is open."""
        hz = qlc_poll_hz()
        if hz <= 0.0:
            vlog(1, "[QLC+] Simple Desk polling disabled (QLC_POLL_HZ=0)", key="poll-disabled")
            return
        report_started = time.monotonic()
        report_at = report_started + 10.0
        report_requests = 0
        report_rtts: list[float] = []

        while True:
            hz = qlc_poll_hz()
            if hz <= 0.0:
                return
            period = 1.0 / hz
            self.note_audio_state()
            if not ui_hub.clients or not state.qlc_connected or self.ws is None:
                report_started = time.monotonic()
                report_at = report_started + 10.0
                report_requests = 0
                report_rtts.clear()
                await asyncio.sleep(max(0.05, period))
                continue

            if (
                not self._function_status_ready
                and self._function_status_retry_at > 0.0
                and time.monotonic() >= self._function_status_retry_at
            ):
                self._schedule_function_statuses()

            started = time.monotonic()
            ok = True
            for universe in self.poll_universes():
                if not ui_hub.clients or not state.qlc_connected or self.ws is None:
                    ok = False
                    break
                count = poll_channel_count(universe, state.fixtures)
                request_started = time.monotonic()
                if not await self.request_channels(
                    universe, 1, count, READBACK_POLL_TIMEOUT_SEC
                ):
                    ok = False
                    break
                report_requests += 1
                rtt_ms = (time.monotonic() - request_started) * 1000.0
                report_rtts.append(rtt_ms)
                vlog(
                    2,
                    f"[QLC+] poll U{universe} ch1-{count} {rtt_ms:.1f} ms",
                    key=f"poll-detail-{universe}",
                )

            if not ok:
                if not ui_hub.clients or not state.qlc_connected:
                    await asyncio.sleep(max(0.05, period))
                    continue
                vlog(
                    1,
                    f"[QLC+] Simple Desk poll failed; retrying in "
                    f"{POLL_FAIL_BACKOFF_SEC:.2f}s",
                    key="poll-failed",
                )
                report_started = time.monotonic()
                report_at = report_started + 10.0
                report_requests = 0
                report_rtts.clear()
                await asyncio.sleep(POLL_FAIL_BACKOFF_SEC)
                continue

            elapsed = time.monotonic() - started
            report_now = time.monotonic()
            if report_now >= report_at and report_rtts:
                avg_rtt = sum(report_rtts) / len(report_rtts)
                span = max(0.001, report_now - report_started)
                vlog(
                    1,
                    f"[QLC+] Simple Desk poll {report_requests / span:.1f} req/s "
                    f"RTT avg {avg_rtt:.1f} ms max {max(report_rtts):.1f} ms",
                    key="poll-summary",
                )
                report_started = report_now
                report_at = report_now + 10.0
                report_requests = 0
                report_rtts.clear()
            await asyncio.sleep(max(0.0, period - elapsed))

    def _handle_channels_reply(self, message: str) -> None:
        request = self._poll_request
        future = self._poll_future
        if request is None or future is None or future.done():
            return

        universe, start, count = request
        try:
            rows = parse_channels_values_reply(message, count)
        except (ValueError, IndexError):
            if not future.done():
                future.set_result(False)
            return

        if not rows or len(rows) != count or rows[0][0] != start:
            if not future.done():
                future.set_result(False)
            return

        values = self.readback.get(universe)
        if values is None or len(values) != 512:
            values = bytearray(512)
            self.readback[universe] = values
        overrides = self.readback_overrides.get(universe)
        if overrides is None or len(overrides) != 512:
            overrides = bytearray(b"\x01" * 512)
        else:
            overrides = bytearray(overrides)

        changed = False
        for channel, value, overridden in rows:
            index = int(channel) - 1
            if 0 <= index < 512:
                new_value = max(0, min(255, int(value)))
                if values[index] != new_value:
                    changed = True
                values[index] = new_value
                if overridden is not None:
                    flag = 1 if overridden else 0
                    if overrides[index] != flag:
                        changed = True
                    overrides[index] = flag

        self.readback_overrides[universe] = overrides
        now = time.monotonic()
        self.readback_at[universe] = now
        self.readback_count[universe] = count
        poll_started_at = self._poll_started_at
        if VERBOSE >= 1:
            phase0_stats.note_poll_reply(
                max(0.0, now - (poll_started_at or now)),
                len(message),
            )
        if not future.done():
            future.set_result(True)
        # An unchanged reply can only matter while a candidate is awaiting its
        # second poll; otherwise the full detector scan is wasted.
        if changed or self._detector.has_pending(universe):
            self._maybe_adopt(universe, now, poll_started_at)

    def _maybe_adopt(
        self,
        universe: int,
        now: float,
        poll_started_at: float = 0.0,
    ) -> None:
        if not self._function_status_ready:
            self._detector.reset()
            self._reported_holds.clear()
            return
        if not adoption_allowed(
            state.functions,
            self.grand_master,
            now,
            self._adopt_ignore_until,
        ):
            # The gates are global, so no universe may keep a held candidate.
            self._detector.reset()
            self._reported_holds.clear()
            return

        values = self.readback.get(universe)
        if values is None:
            return
        overrides = self.readback_overrides.get(universe)
        tracked = set(state.channels)
        tracked.update((u - 1) * 512 + c for (u, c) in state.manual_channels)
        tracked.update(self.last_sent)

        adopted = self._detector.observe(
            universe=universe,
            values=values,
            overrides=overrides,
            now=now,
            recent_sent=self.sent_recent,
            tracked=tracked,
            allowed=True,
            last_sent=self.last_sent,
            poll_started_at=poll_started_at,
            protected=set(self.protected_map()),
        )
        held = self.held_channels(now)
        for global_ch in sorted(held - self._reported_holds):
            held_universe, held_channel = channel_key(global_ch)
            vlog(
                1,
                f"[QLC+] Holding engine writes U{held_universe} "
                f"CH{held_channel} pending confirmation",
                key="hold",
            )
        self._reported_holds = held
        for global_ch, value in adopted:
            state.set_manual_channel(global_ch, value)
            state.channels[global_ch] = value
            self.last_sent[global_ch] = value
            self._remember_sent(global_ch, value, now)
            adopted_universe, adopted_channel = channel_key(global_ch)
            vlog(
                1,
                f"[QLC+] Adopted external edit U{adopted_universe} "
                f"CH{adopted_channel}={value}",
                key="adopt",
            )

    async def refresh_functions(self) -> None:
        await self.send_raw("QLC+API|getFunctionsList")

    async def refresh_function_statuses(self) -> None:
        """Read every function's running state once, one request at a time."""
        complete = True
        try:
            for fn in list(state.functions):
                if self.ws is None or self._function_status_future is not None:
                    complete = False
                    break
                loop = asyncio.get_running_loop()
                future: Any = loop.create_future()
                self._function_status_future = future
                try:
                    if not await self.send_raw(
                        f"QLC+API|getFunctionStatus|{int(fn['id'])}"
                    ):
                        complete = False
                        break
                    try:
                        status = await asyncio.wait_for(
                            future, timeout=READBACK_POLL_TIMEOUT_SEC
                        )
                    except asyncio.TimeoutError:
                        complete = False
                        break
                    if status is None:
                        complete = False
                        break
                    active = str(status).strip().lower() == "running"
                    if bool(fn.get("active")) != active:
                        fn["active"] = active
                        state.mark_functions_changed()
                        self._detector.reset()
                finally:
                    if self._function_status_future is future:
                        self._function_status_future = None
        finally:
            self._function_status_ready = (
                complete and self.ws is not None
            )
            if self._function_status_ready:
                self._function_status_retry_at = 0.0
                vlog(
                    1,
                    f"[QLC+] Function status ready "
                    f"({len(state.functions)} functions)",
                    key="fn-ready",
                )
            elif self.ws is not None:
                # A transient timeout must not leave adoption disabled for the
                # rest of the session; the poll loop retries this shortly.
                self._function_status_retry_at = time.monotonic() + 2.0
                vlog(
                    1,
                    "[QLC+] Function status incomplete; retrying in 2.0s",
                    key="fn-retry",
                )

    def _schedule_function_statuses(self) -> None:
        task = self._function_status_task
        if task is not None and not task.done():
            return
        self._function_status_task = asyncio.create_task(
            self.refresh_function_statuses()
        )

    async def set_function_status(self, func_id: int, active: bool) -> None:
        for fn in state.functions:
            if fn["id"] == func_id:
                if bool(fn.get("active")) != active:
                    fn["active"] = active
                    state.mark_functions_changed()
        await self.send_raw(f"QLC+API|setFunctionStatus|{func_id}|{1 if active else 0}")

    def _handle_function_status(self, parts: list[str]) -> None:
        if len(parts) < 3:
            return
        try:
            func_id = int(parts[1])
        except ValueError:
            return
        active = parts[2].strip().lower() in ("running", "true", "1")
        changed = False
        for fn in state.functions:
            if fn["id"] == func_id:
                if bool(fn.get("active")) != active:
                    fn["active"] = active
                    changed = True
                break
        if changed:
            state.mark_functions_changed()
            self._detector.reset()

    async def run_forever(self) -> None:
        while True:
            ws_url = state.config["qlc"].get("ws_url", "ws://127.0.0.1:9999/qlcplusWS")
            retry_delay = float(state.config["qlc"].get("reconnect_interval_sec", 2.0))
            try:
                async with websockets.connect(ws_url) as ws:
                    self.ws = ws
                    self.reset_stream_state()
                    state.qlc_connected = True
                    self._log_status("connected", f"[QLC+] Connected to {ws_url}")
                    await self.refresh_functions()

                    async for raw_msg in ws:
                        if state.config["qlc"].get("ws_url") != ws_url:
                            break
                        msg = str(raw_msg)
                        parts = msg.split("|")
                        if len(parts) >= 2 and parts[0] == "QLC+API" and parts[1] == "getFunctionsList":
                            parsed = []
                            for i in range(2, len(parts) - 1, 2):
                                try:
                                    fid = int(parts[i])
                                    fname = parts[i + 1]
                                    existing = next((f for f in state.functions if f["id"] == fid), None)
                                    parsed.append({
                                        "id": fid,
                                        "name": fname,
                                        "active": existing["active"] if existing else False,
                                    })
                                except ValueError:
                                    continue
                            state.functions = parsed
                            state.mark_functions_changed()
                            self._detector.reset()
                            self._function_status_ready = False
                            self._cancel_function_status_task()
                            self._schedule_function_statuses()
                        elif len(parts) >= 2 and parts[0] == "QLC+API" and parts[1] == "getFunctionStatus":
                            self._resolve_function_status(
                                parts[2] if len(parts) >= 3 else None
                            )
                        elif len(parts) >= 2 and parts[0] == "QLC+API" and parts[1] == "getChannelsValues":
                            self._handle_channels_reply(msg)
                        elif len(parts) >= 2 and parts[0] == "GM_VALUE":
                            try:
                                self.grand_master = max(0, min(255, int(parts[1])))
                            except ValueError:
                                continue
                            self._detector.reset()
                        elif parts[0] == "FUNCTION":
                            self._handle_function_status(parts)

                    self._mark_disconnected()
                    self._log_status("disconnected", "[QLC+] Disconnected")
            except asyncio.CancelledError:
                self._mark_disconnected()
                raise
            except Exception as exc:
                self._mark_disconnected()
                self._log_status(
                    "disconnected",
                    f"[QLC+] Disconnected ({type(exc).__name__}: {exc})",
                )
                await asyncio.sleep(retry_delay)


qlc = QlcBridge()
direct_output = dmx_output.DirectDmxOutput()


def get_merged_channels(now: float | None = None) -> dict[int, int]:
    """Values shown by the UI; the sent map stays internal to the engine."""
    if now is None:
        now = time.monotonic()
    return merge_readback_channels(
        state.channels,
        qlc.readback,
        qlc.readback_at,
        now,
        READBACK_FRESH_SEC,
        qlc.sent_recent,
        qlc.readback_count,
    )


class ConnectionManager:
    def __init__(self) -> None:
        self.clients: set[WebSocket] = set()
        # Per-connection EQ subscription; state.spectrum_wanted mirrors it.
        self.spectrum_clients: set[WebSocket] = set()
        self.closers: set[asyncio.Task[None]] = set()
        self.perf_last = 0.0
        self.perf_frames = 0
        self.perf_gap_max = 0.0
        self.perf_report = 0.0

    async def connect(self, ws: WebSocket) -> None:
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self.clients.discard(ws)
        self.spectrum_clients.discard(ws)
        state.spectrum_wanted = bool(self.spectrum_clients)

    def set_spectrum(self, ws: WebSocket, enabled: bool) -> None:
        if enabled:
            self.spectrum_clients.add(ws)
        else:
            self.spectrum_clients.discard(ws)
        state.spectrum_wanted = bool(self.spectrum_clients)

    async def broadcast(self, payload: dict[str, Any]) -> None:
        if not self.clients:
            return
        if APP_PERF and payload.get("type") == "telemetry":
            now = time.monotonic()
            if self.perf_last:
                gap = (now - self.perf_last) * 1000.0
                if gap > self.perf_gap_max:
                    self.perf_gap_max = gap
            self.perf_last = now
            self.perf_frames += 1
            if self.perf_report == 0.0:
                self.perf_report = now
            elif now - self.perf_report >= 1.0:
                elapsed = now - self.perf_report
                print(
                    f"[Perf] telemetry/s={self.perf_frames / elapsed:.1f} "
                    f"max_gap_ms={self.perf_gap_max:.1f}"
                )
                self.perf_frames = 0
                self.perf_gap_max = 0.0
                self.perf_report = now
        text = json.dumps(payload)
        clients = list(self.clients)
        # Send concurrently with a hard deadline: a half-closed tab must not
        # delay the other clients or the 30 Hz telemetry loop.
        results = await asyncio.gather(
            *(asyncio.wait_for(client.send_text(text), timeout=0.05) for client in clients),
            return_exceptions=True,
        )
        for client, result in zip(clients, results):
            if isinstance(result, BaseException):
                self.clients.discard(client)
                self.spectrum_clients.discard(client)
                state.spectrum_wanted = bool(self.spectrum_clients)
                # Close off the critical path; awaiting could stall again.
                task = asyncio.create_task(self.close_quietly(client))
                self.closers.add(task)
                task.add_done_callback(self.closers.discard)

    async def close_quietly(self, ws: WebSocket) -> None:
        try:
            await asyncio.wait_for(ws.close(), timeout=0.5)
        except Exception:
            pass


ui_hub = ConnectionManager()


def step_band_envelope(
    current: float,
    target: float,
    attack: float,
    decay: float,
    curve: str,
    hold_until: float,
    now: float,
) -> tuple[float, float]:
    """Asymmetric attack / hold / release step with linear or exponential decay."""
    if target >= current:
        next_val = current + (target - current) * attack
        new_hold = now + (state.peak_hold_ms / 1000.0)
        return next_val, new_hold

    if now < hold_until:
        return current, hold_until

    if curve == "linear":
        # Linear drop speed derived from release factor
        drop_step = max(0.002, (1.0 - decay) * 0.65)
        next_val = max(target, current - drop_step)
    else:
        release_alpha = 1.0 - decay
        next_val = current + (target - current) * release_alpha

    return next_val, hold_until


def audio_capture_thread(stop_event: threading.Event) -> None:
    """Dedicated OS thread for WASAPI loopback capture with flexible asymmetric envelope shaping."""
    warnings.filterwarnings("ignore", message="data discontinuity in recording")

    try:
        ctypes.windll.kernel32.SetThreadPriority(ctypes.windll.kernel32.GetCurrentThread(), 1)
    except Exception:
        pass

    peak_bass = 0.05
    peak_mid = 0.05
    peak_high = 0.05

    smooth_bass = smooth_mid = smooth_high = 0.0
    hold_bass = hold_mid = hold_high = 0.0
    # Onset-driven kick envelope (time-based) so sustained bass cannot saturate it.
    kick_baseline = 0.01
    kick_env = 0.0
    # Kick envelope driven by ML beats (BeatNet / madmom) when they own it.
    ml_env = 0.0
    last_kick_time = 0.0
    prev_raw_bass = 0.0
    last_audio_time = 0.0
    presence = 0.0
    last_sound_time = 0.0
    dbg_frames = 0
    dbg_sat = 0
    dbg_sum = 0.0
    dbg_min = 1.0
    dbg_max = 0.0
    dbg_onsets = 0
    dbg_last = 0.0
    last_logged_audio_status: str | None = None
    last_logged_audio_device: str | None = None

    while not stop_event.is_set():
        try:
            speaker = sc.default_speaker()
            loopback = sc.get_microphone(id=str(speaker.name), include_loopback=True)
            state.audio_device_name = str(speaker.name)
            if state.audio_available:
                state.audio_error = None
        except Exception as exc:
            state.mark_audio_unavailable(f"No audio device ({exc})")
            last_logged_audio_status = None
            last_logged_audio_device = None
            time.sleep(1.5)
            continue

        rates_to_try = [state.sample_rate] + ([44100] if state.sample_rate != 44100 else [48000])
        block_size = max(1024, state.block_size)
        window = np.hanning(block_size)

        stream_ok = False
        last_open_error: Exception | None = None
        for active_rate in rates_to_try:
            if stop_event.is_set():
                break
            freqs = np.fft.rfftfreq(block_size, d=1.0 / active_rate)
            cached_version = -1
            bass_mask = mid_mask = high_mask = None
            # Longer rolling window for the EQ analyzer; the 1024-sample band
            # analysis above is deliberately left untouched. Reset it when the
            # capture rate changes so old samples never cross rates.
            spectrum_ring = np.zeros(spectrum.WINDOW_SAMPLES, dtype=np.float64)
            spectrum_pos = 0

            try:
                with loopback.recorder(samplerate=active_rate, channels=2, blocksize=block_size * 2) as mic:
                    stream_ok = True
                    device_name = str(speaker.name)
                    state.mark_audio_available(device_name)
                    if (
                        last_logged_audio_status != "capturing"
                        or last_logged_audio_device != device_name
                    ):
                        print(f"[Audio] Capturing system loopback from: {device_name}")
                        last_logged_audio_status = "capturing"
                        last_logged_audio_device = device_name
                    while not stop_event.is_set():
                        if cached_version != state.config_version:
                            cached_version = state.config_version
                            bass_mask = (freqs >= state.bass_hz[0]) & (freqs <= state.bass_hz[1])
                            mid_mask = (freqs > state.mid_hz[0]) & (freqs <= state.mid_hz[1])
                            high_mask = (freqs > state.high_hz[0]) & (freqs <= state.high_hz[1])

                        data = mic.record(numframes=block_size)
                        if data is None or len(data) != block_size:
                            continue

                        mono = np.mean(data, axis=1)
                        rms = float(np.sqrt(np.mean(mono ** 2)))

                        chunk = mono[-spectrum_ring.size:]
                        n_new = chunk.size
                        end = spectrum_pos + n_new
                        if end <= spectrum_ring.size:
                            spectrum_ring[spectrum_pos:end] = chunk
                        else:
                            first = spectrum_ring.size - spectrum_pos
                            spectrum_ring[spectrum_pos:] = chunk[:first]
                            spectrum_ring[: end - spectrum_ring.size] = chunk[first:]
                        spectrum_pos = end % spectrum_ring.size

                        if state.spectrum_wanted:
                            if rms < state.noise_gate:
                                bins = (0,) * int(state.spectrum_config["bins"])
                            else:
                                ordered = np.concatenate(
                                    (spectrum_ring[spectrum_pos:], spectrum_ring[:spectrum_pos])
                                )
                                bins = tuple(
                                    spectrum.compute_spectrum_bins(
                                        ordered,
                                        active_rate,
                                        n_bins=int(state.spectrum_config["bins"]),
                                        floor_db=float(state.spectrum_config["floor_db"]),
                                        tilt_db_per_oct=float(
                                            state.spectrum_config["tilt_db_per_oct"]
                                        ),
                                    )
                                )
                            # One atomic replacement with an immutable tuple.
                            state.spectrum_bins = bins

                        decay = max(0.50, min(0.995, state.decay))
                        beat_decay = max(0.50, min(0.995, state.beat_decay))
                        attack = max(0.05, min(1.0, state.attack_rate))
                        curve = state.decay_curve
                        now = time.monotonic()
                        dt = now - last_audio_time
                        last_audio_time = now
                        if dt <= 0.0 or dt > 0.25:
                            dt = 0.05
                        # Peak Hold lengthens the kick tail instead of flat-holding it.
                        kick_tau = kick_release_tau(beat_decay) * (1.0 + state.peak_hold_ms / 1000.0)
                        music.feed(mono, active_rate, now)
                        ml_driving = music.drives_beat(now)

                        if rms < state.noise_gate:
                            smooth_bass, hold_bass = step_band_envelope(
                                smooth_bass, 0.0, attack, decay, curve, hold_bass, now
                            )
                            smooth_mid, hold_mid = step_band_envelope(
                                smooth_mid, 0.0, attack, decay, curve, hold_mid, now
                            )
                            smooth_high, hold_high = step_band_envelope(
                                smooth_high, 0.0, attack, decay, curve, hold_high, now
                            )
                            kick_env *= math.exp(-dt / kick_tau)
                            kick_baseline += (0.0 - kick_baseline) * (1.0 - math.exp(-dt / 2.0))
                            prev_raw_bass = 0.0
                            if now - last_sound_time > state.silence_hold_sec:
                                presence = max(0.0, presence - 0.025)
                        else:
                            last_sound_time = now
                            presence = min(1.0, presence + 0.08)

                            block_spectrum = np.abs(np.fft.rfft(mono * window))

                            raw_bass = float(np.mean(block_spectrum[bass_mask]))
                            raw_mid = float(np.mean(block_spectrum[mid_mask]))
                            raw_high = float(np.mean(block_spectrum[high_mask]))

                            peak_bass = max(raw_bass, peak_bass * 0.992)
                            peak_mid = max(raw_mid, peak_mid * 0.992)
                            peak_high = max(raw_high, peak_high * 0.992)

                            norm_bass = min(1.0, raw_bass / (peak_bass + 1e-6))
                            norm_mid = min(1.0, raw_mid / (peak_mid + 1e-6))
                            norm_high = min(1.0, raw_high / (peak_high + 1e-6))

                            kick_baseline += (raw_bass - kick_baseline) * (1.0 - math.exp(-dt / 1.2))
                            ratio = kick_onset_ratio(state.beat_sensitivity)
                            onset = False
                            if (
                                raw_bass > kick_baseline * (1.0 + ratio)
                                and raw_bass > prev_raw_bass * 1.03  # rising edge: no drone retriggers
                                and norm_bass > 0.15
                                and (now - last_kick_time) > 0.12
                            ):
                                last_kick_time = now
                                threshold = kick_baseline * (1.0 + ratio)
                                strength = (raw_bass - threshold) / (kick_baseline * ratio + 1e-6)
                                pulse = min(0.98, 1.0 - math.exp(-max(0.0, strength)))
                                if pulse > kick_env:
                                    kick_env = pulse
                                onset = True
                                if not ml_driving:
                                    state.beat_count += 1
                                if DEBUG_KICK:
                                    dbg_onsets += 1
                            if not onset:
                                kick_env *= math.exp(-dt / kick_tau)
                            prev_raw_bass = raw_bass

                            smooth_bass, hold_bass = step_band_envelope(
                                smooth_bass, norm_bass, attack, decay, curve, hold_bass, now
                            )
                            smooth_mid, hold_mid = step_band_envelope(
                                smooth_mid, norm_mid, attack, decay, curve, hold_mid, now
                            )
                            smooth_high, hold_high = step_band_envelope(
                                smooth_high, norm_high, attack, decay, curve, hold_high, now
                            )

                        state.bass = shape_envelope_curve(smooth_bass, curve)
                        state.mid = shape_envelope_curve(smooth_mid, curve)
                        state.high = shape_envelope_curve(smooth_high, curve)
                        # ML beats are always drained; they only drive the
                        # Kick envelope (and node beat hits) while trusted.
                        ml_env *= math.exp(-dt / kick_tau)
                        for strength in music.take_beats(now):
                            if ml_driving:
                                ml_env = max(ml_env, strength)
                                state.beat_count += 1
                        state.beat = shape_envelope_curve(ml_env if ml_driving else kick_env, curve)
                        state.presence = presence
                        if DEBUG_KICK:
                            dbg_frames += 1
                            dbg_sum += kick_env
                            if kick_env < dbg_min:
                                dbg_min = kick_env
                            if kick_env > dbg_max:
                                dbg_max = kick_env
                            if kick_env >= 0.99:
                                dbg_sat += 1
                            if now - dbg_last >= 1.0:
                                print(
                                    f"[Kick] n={dbg_frames} sat%={100.0 * dbg_sat / max(1, dbg_frames):.0f} "
                                    f"mean={dbg_sum / max(1, dbg_frames):.3f} min={dbg_min:.3f} max={dbg_max:.3f} "
                                    f"onsets/s={dbg_onsets}"
                                )
                                dbg_frames = 0
                                dbg_sat = 0
                                dbg_onsets = 0
                                dbg_sum = 0.0
                                dbg_min = 1.0
                                dbg_max = 0.0
                                dbg_last = now
            except Exception as exc:
                last_open_error = exc
                state.audio_error = f"Reconnecting audio ({exc})"
                if last_logged_audio_status != "interrupted":
                    print(f"[Audio] Stream interrupted at {active_rate} Hz ({exc}), recovering...")
                    last_logged_audio_status = "interrupted"
                time.sleep(0.35)

        if not stream_ok:
            if not stop_event.is_set():
                state.mark_audio_unavailable(
                    f"Could not open audio device {speaker.name!r} ({last_open_error})"
                )
            time.sleep(1.0)


def fixture_channel_count(
    universe: int,
    fixtures: list[dict[str, Any]],
    minimum: int = 1,
) -> int:
    """Highest channel used by fixtures in one universe, clamped to 512."""
    highest = 0
    for fx in fixtures:
        try:
            if int(fx.get("universe", 1)) != int(universe):
                continue
            start = int(fx.get("start_addr", 1))
        except (TypeError, ValueError):
            continue
        width = fixture_channel_width(fx.get("mode", "DRGBW"))
        highest = max(highest, start + width - 1)
    return min(512, max(int(minimum), highest))


def blackout_channel_count(
    universe: int,
    fixtures: list[dict[str, Any]],
    minimum: int = 64,
) -> int:
    """Highest channel used by fixtures in one universe, at least 64.

    The configured ``blackout_channels`` value is a floor, not a cap: a wash
    starting at channel 63 must also zero 64..67.
    """
    return fixture_channel_count(universe, fixtures, max(64, int(minimum)))


def poll_channel_count(universe: int, fixtures: list[dict[str, Any]]) -> int:
    """Read-back span: channels 1..64 plus any fixture channel above 64."""
    return fixture_channel_count(universe, fixtures, 64)


def current_look_values(
    fx: dict[str, Any],
    index: int,
    phase: float,
) -> tuple[float, float, float, float, float, float, float]:
    """The existing sound-reactive look as semantic floats.

    Returns (dimmer, r, g, b, white, pan, tilt); dimmer/white/pan/tilt are the
    exact bytes the old code produced, divided by 255.
    """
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

    w = int(max(0, min(state.white_channel_max, round(state.beat * state.white_channel_max))))

    pan_byte = 128
    tilt_byte = 128
    if mode == "MOVING":
        energy = max(0.10, state.mid * 0.55 + state.bass * 0.25)
        direction = 1 if index % 2 == 0 else -1
        pan = int(128 + direction * state.mh_pan_range * energy * math.sin(phase + index * 1.1))
        tilt = int(140 + state.mh_tilt_range * math.cos(phase * 0.7 + index * 0.85) - state.bass * 20)
        pan_byte = max(0, min(255, pan))
        tilt_byte = max(0, min(255, tilt))

    return (
        dim / 255.0,
        r_mix,
        g_mix,
        b_mix,
        w / 255.0,
        pan_byte / 255.0,
        tilt_byte / 255.0,
    )


def compute_fixture_channels(fx: dict[str, Any], index: int, phase: float) -> list[tuple[int, int]]:
    return nodegraph.fixture_channels_from_values(fx, current_look_values(fx, index, phase))


def all_white_channels_for_fixture(fixture: dict[str, Any]) -> tuple[int, ...]:
    """Channels All White writes for one fixture, from its channel layout.

    RGB: R,G,B.  DRGBW: dimmer,R,G,B,W.  MOVING: dimmer,R,G,B,W only —
    pan/tilt stay with the engine and Aim.
    """
    base = (int(fixture.get("universe", 1)) - 1) * 512 + int(fixture.get("start_addr", 1))
    mode = str(fixture.get("mode", "")).upper()
    if mode == "RGB":
        return (base, base + 1, base + 2)
    if mode == "MOVING":
        return (base + 2, base + 3, base + 4, base + 5, base + 6)
    return (base, base + 1, base + 2, base + 3, base + 4)


def all_white_frame(
    fixtures: list[dict[str, Any]],
    universes: set[int] | None,
    level: int = ALL_WHITE_LEVEL,
) -> list[tuple[int, int]]:
    """Explicit white channels for every fixture in a white universe."""
    if not universes:
        return []
    frame: list[tuple[int, int]] = []
    seen: set[int] = set()
    for fixture in fixtures:
        if int(fixture.get("universe", 1)) not in universes:
            continue
        for channel in all_white_channels_for_fixture(fixture):
            if channel in seen:
                continue
            seen.add(channel)
            frame.append((channel, level))
    return frame


def all_white_release_frame(
    fixtures: list[dict[str, Any]],
    universes: set[int] | None,
    manual_channels: dict[tuple[int, int], int],
    audio_on: bool,
) -> list[tuple[int, int]]:
    """Transition frame for releasing white.

    With audio ON the engine resumes, so nothing is sent.  With audio OFF the
    dimmer/colour channels white wrote are zeroed — unless a manual override
    exists, which is restored instead.  Pan/tilt are never written.
    """
    if audio_on or not universes:
        return []
    manual_values = {
        (universe - 1) * 512 + channel: value
        for (universe, channel), value in manual_channels.items()
    }
    frame: list[tuple[int, int]] = []
    seen: set[int] = set()
    for fixture in fixtures:
        if int(fixture.get("universe", 1)) not in universes:
            continue
        for channel in all_white_channels_for_fixture(fixture):
            if channel in seen:
                continue
            seen.add(channel)
            frame.append((channel, manual_values.get(channel, 0)))
    return frame


def apply_all_white(
    updates: list[tuple[int, int]],
    fixtures: list[dict[str, Any]],
    universes: set[int] | None,
) -> list[tuple[int, int]]:
    """Overlay full white on a DMX frame; runs LAST so white beats everything.

    Only fixture dimmer/colour channels are written, never pan/tilt, so Aim
    and the engine keep steering while a head shows white.
    """
    if not universes:
        return updates
    values = dict(updates)
    for fixture in fixtures:
        if int(fixture.get("universe", 1)) not in universes:
            continue
        for channel in all_white_channels_for_fixture(fixture):
            values[channel] = ALL_WHITE_LEVEL
    return list(values.items())


def apply_manual_channels(
    updates: list[tuple[int, int]],
    manual: dict[tuple[int, int], int],
) -> list[tuple[int, int]]:
    """Overlay manual per-channel values on an audio frame, in place."""
    if not manual:
        return updates
    # Index the frame once so each override is O(1) instead of a scan of the
    # whole frame (a full desk of faders made this O(manual * frame)).
    positions: dict[int, list[int]] = {}
    for i, (ch, _old) in enumerate(updates):
        positions.setdefault(ch, []).append(i)
    for (universe, channel), value in manual.items():
        global_ch = (universe - 1) * 512 + channel
        found = positions.get(global_ch)
        if found:
            for i in found:
                updates[i] = (updates[i][0], value)
        else:
            updates.append((global_ch, value))
    return updates


# ---------------------------------------------------------------------------
# Protected channels: channels the app must never drive
# ---------------------------------------------------------------------------

def build_engine_updates(now: float, phase: float) -> list[tuple[int, int]]:
    """One DMX frame from the node graph, or the existing look as fallback."""
    if not state.audio_enabled:
        return []

    nodes = state.nodes
    if nodes.enabled and nodes.compiled is not None and nodes.fault is None:
        try:
            return nodes.frame(now, phase, state, current_look_values)
        except Exception as exc:
            nodes.latch_fault(exc)

    updates: list[tuple[int, int]] = state.nodes.take_raw_release()
    for idx, fx in enumerate(state.fixtures):
        if fx.get("audio_sync", True):
            updates.extend(compute_fixture_channels(fx, idx, phase))
    return updates


def aim_head_statuses(
    fixtures: list[dict[str, Any]],
    manual_channels: dict[tuple[int, int], int],
    held: set[int],
    blackout: bool,
) -> dict[str, str]:
    """Per moving-head Aim status: ok / manual / held / audio_sync_off / blackout."""
    statuses: dict[str, str] = {}
    for fixture in fixtures:
        if str(fixture.get("mode", "")).upper() != "MOVING":
            continue
        name = str(fixture.get("id", "?"))
        if blackout:
            statuses[name] = "blackout"
        elif not fixture.get("audio_sync", True):
            statuses[name] = "audio_sync_off"
        else:
            base = (int(fixture.get("universe", 1)) - 1) * 512 + int(
                fixture.get("start_addr", 1)
            )
            if channel_key(base) in manual_channels or channel_key(base + 1) in manual_channels:
                statuses[name] = "manual"
            elif base in held or base + 1 in held:
                statuses[name] = "held"
            else:
                statuses[name] = "ok"
    return statuses


def aim_blockers_payload(
    fixtures: list[dict[str, Any]],
    manual_channels: dict[tuple[int, int], int],
    held: set[int],
    blackout: bool,
) -> dict[str, str] | None:
    """Blocked heads only; None when Aim is off or every head can follow."""
    if state.aim.mode == "off":
        return None
    blocked = {
        name: status
        for name, status in aim_head_statuses(
            fixtures, manual_channels, held, blackout
        ).items()
        if status != "ok"
    }
    return blocked or None


_aim_head_status: dict[str, str] = {}


def log_aim_head_status(
    fixtures: list[dict[str, Any]],
    manual_channels: dict[tuple[int, int], int],
    held: set[int],
    blackout: bool,
) -> None:
    """Log per-head Aim status transitions (manual/held/blackout win over Aim)."""
    for name, status in aim_head_statuses(
        fixtures, manual_channels, held, blackout
    ).items():
        if _aim_head_status.get(name) != status:
            old = _aim_head_status.get(name, "init")
            _aim_head_status[name] = status
            vlog(1, f"[Aim] head {name}: {old} -> {status}", f"aim_head_{name}")


async def dmx_loop() -> None:
    """Streams DMX frames (~45 Hz) against an absolute deadline."""
    start_time = time.monotonic()
    next_frame = start_time
    last_aim_at = start_time

    while True:
        next_frame += DMX_FRAME_SEC
        qlc.note_audio_state()
        now = time.monotonic()
        phase = (now - start_time) * state.mh_sweep_speed
        aim_dt = max(0.0, min(0.25, now - last_aim_at))
        last_aim_at = now

        # One frame at a time: building, merging and sending under the frame
        # lock means a blackout cannot be overtaken by an in-flight frame.
        async with qlc.frame_lock:
            # Engine first, then Aim pan/tilt, then manual overrides. Blackout
            # turns audio off and clears the Aim layer; it always wins.
            updates = build_engine_updates(now, phase)
            updates = state.aim_layer.apply(
                updates,
                state.aim,
                state.fixtures,
                state.trusses,
                state.aim_config,
                aim_dt,
                blackout=state.audio_paused_by_blackout,
            )
            apply_manual_channels(updates, state.manual_channels)
            held = qlc.held_channels()
            if held:
                updates = drop_held_channels(updates, held)
            # All White runs last: it beats engine, Aim, manual and holds.
            updates = apply_all_white(
                updates, state.fixtures, state.white_universes
            )
            # Protected holds ride every frame so they survive reconnects and
            # are enforced even when no writer touches the channel. The final
            # authority is still the choke point inside set_channels.
            updates = apply_protected_holds(updates, qlc.protected_map())
            if VERBOSE >= 1:
                log_aim_head_status(
                    state.fixtures,
                    state.manual_channels,
                    held,
                    state.audio_paused_by_blackout,
                )
            if updates:
                if VERBOSE >= 1:
                    phase0_stats.note_dmx_frame(time.monotonic())
                await qlc.set_channels(
                    updates, aim_channels=state.aim_layer.last_channels
                )

        delay = next_frame - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)
        else:
            # We missed one or more slots (slow send/blackout). Resume from now
            # instead of bursting to catch up.
            next_frame = time.monotonic()


def aim_telemetry_payload() -> dict[str, Any] | None:
    """Live Aim target for Stage pop-outs; omitted entirely while Aim is off."""
    if state.aim.mode == "off":
        return None
    return state.aim.snapshot()


async def telemetry_loop() -> None:
    """Pushes UI telemetry at a steady 30 Hz, independent of DMX sends."""
    interval = 1.0 / 30.0
    next_push = time.monotonic()
    # The snapshot carries the initial list; telemetry only resends it after a
    # change, which keeps the 30 Hz payload small and avoids re-serializing it.
    last_functions_version = state.functions_version
    last_spectrum: tuple[int, ...] | None = None
    last_ml: dict[str, Any] | None = None

    while True:
        next_push += interval
        now = time.monotonic()
        if now > next_push:
            # A send overran its slot; resume from now instead of bursting.
            next_push = now
        active_channels = active_channel_payload(get_merged_channels(now))
        if VERBOSE >= 1:
            phase0_stats.note_telemetry(now, active_channels)
        functions_version = state.functions_version
        spectrum_bins = state.spectrum_bins
        spectrum_active = state.spectrum_wanted and state.audio_enabled
        if not spectrum_active:
            last_spectrum = None
        payload = {
            "type": "telemetry",
            "qlc_connected": state.qlc_connected,
            "audio_enabled": state.audio_enabled,
            "audio_paused_by_blackout": state.audio_paused_by_blackout,
            "all_white": sorted(state.white_universes),
            "audio_device": state.audio_device_name,
            "audio_error": state.audio_error,
            "audio_available": state.audio_available,
            "config_version": state.config_version,
            "config_source": state.config_source,
            "config_error": state.config_error,
            # Meters are only meaningful while audio drives the output. Sending
            # changing values with audio off would keep idle UI tabs awake.
            "bass": round(state.bass, 3) if state.audio_enabled else 0.0,
            "mid": round(state.mid, 3) if state.audio_enabled else 0.0,
            "high": round(state.high, 3) if state.audio_enabled else 0.0,
            "beat": round(state.beat, 3) if state.audio_enabled else 0.0,
            # Lets the Audio tab plot the wash dimmer with the same fade-out
            # the fixtures get when the music stops.
            "presence": round(state.presence, 3) if state.audio_enabled else 0.0,
            "nodes_enabled": state.nodes.enabled,
            "nodes_fault": state.nodes.fault,
            "nodes_guard": state.nodes.guard_active,
            "channels": active_channels,
            "functions_version": functions_version,
        }
        aim_payload = aim_telemetry_payload()
        if aim_payload is not None:
            payload["aim"] = aim_payload
            blockers = aim_blockers_payload(
                state.fixtures,
                state.manual_channels,
                qlc.held_channels(),
                state.audio_paused_by_blackout,
            )
            if blockers:
                payload["aim_blockers"] = blockers
        if functions_version != last_functions_version:
            payload["functions"] = state.functions
            last_functions_version = functions_version
        if spectrum_active and spectrum_bins and spectrum_bins != last_spectrum:
            payload["spectrum"] = list(spectrum_bins)
            last_spectrum = spectrum_bins
        # ML status changes a few times per second at most; send on change.
        ml_status = ml_status_payload(now)
        if ml_status != last_ml:
            payload["ml"] = ml_status
            last_ml = ml_status
        await ui_hub.broadcast(payload)
        delay = next_push - time.monotonic()
        if delay > 0:
            await asyncio.sleep(delay)


def ml_status_payload(now: float | None = None) -> dict[str, Any]:
    """Analyzer status plus the automatic scene the server applied last."""
    status = music.status(time.monotonic() if now is None else now)
    status["scene"]["applied"] = state.active_scene
    return status


def get_full_snapshot() -> dict[str, Any]:
    return {
        "type": "snapshot",
        "qlc_connected": state.qlc_connected,
        "output_backend": direct_output.backend if direct_output.active else "qlc",
        "config_version": state.config_version,
        "config_source": state.config_source,
        "config_error": state.config_error,
        "audio_enabled": state.audio_enabled,
        "audio_paused_by_blackout": state.audio_paused_by_blackout,
        "all_white": sorted(state.white_universes),
        "protected_channels": state.protected_channels,
        "protected_keys": sorted(qlc.protected_map()),
        "audio_mode": state.audio_mode,
        "beat_sensitivity": state.beat_sensitivity,
        "attack_rate": state.attack_rate,
        "decay": state.decay,
        "beat_decay": state.beat_decay,
        "peak_hold_ms": state.peak_hold_ms,
        "decay_curve": state.decay_curve,
        "min_brightness": state.min_brightness,
        "max_brightness": state.max_brightness,
        "kick_boost": state.kick_boost,
        "beam_spread": state.beam_spread,
        "bands": {
            "bass_hz": list(state.bass_hz),
            "mid_hz": list(state.mid_hz),
            "high_hz": list(state.high_hz),
        },
        "spectrum_cfg": spectrum.public_config(state.spectrum_config),
        "ml": ml_status_payload(),
        "ml_cfg": audio_ml.public_config(state.ml_config),
        "noise_gate": state.noise_gate,
        "audio_device": state.audio_device_name,
        "audio_error": state.audio_error,
        "audio_available": state.audio_available,
        "trusses": state.trusses,
        "fixtures": state.fixtures,
        "aim": state.aim.snapshot(),
        "aim_cfg": state.aim_config,
        "presets": list(state.presets.keys()),
        "active_preset": state.active_preset,
        "functions": state.functions,
        "functions_version": state.functions_version,
        "nodes": {
            "enabled": state.nodes.enabled,
            "fault": state.nodes.fault,
            "guard_active": state.nodes.guard_active,
            "graph": state.nodes.graph,
            "graph_rev": state.nodes.graph_rev,
            "catalog": nodegraph.catalog_json(),
            "max_flash_hz": state.nodes.max_flash_hz,
        },
        "channels": active_channel_payload(get_merged_channels()),
    }


def aim_calibrate_reply(msg: dict[str, Any]) -> dict[str, Any]:
    """Build the read-only reply for a measured reach calibration."""
    fixture_id = msg.get("fixture_id")
    fixture = None
    for item in state.fixtures:
        if str(item.get("id")) == str(fixture_id):
            fixture = item
            break
    if fixture is None or str(fixture.get("mode", "")).upper() != "MOVING":
        return {
            "type": "aim_calibrate_result",
            "ok": False,
            "fixture_id": fixture_id,
            "pan_total_deg": None,
            "tilt_total_deg": None,
            "warnings": ["Unknown moving head."],
        }

    head = aim.plan_position(fixture, state.trusses, state.aim_config)
    height = aim.head_height_m(fixture, state.trusses, state.aim_config)
    result = aim.solve_scales(
        head,
        state.aim_config,
        aim.normalize_calibration(fixture.get("aim")),
        (msg.get("target_u"), msg.get("target_v")),
        (msg.get("observed_u"), msg.get("observed_v")),
        height,
    )
    return {
        "type": "aim_calibrate_result",
        "ok": result["ok"],
        "fixture_id": fixture.get("id"),
        "pan_total_deg": result["pan_total_deg"],
        "tilt_total_deg": result["tilt_total_deg"],
        "warnings": result["warnings"],
    }


def apply_look_params(look: dict[str, Any]) -> None:
    """Apply look settings only (never trusses or fixtures)."""
    state.audio_mode = look.get("audio_mode", state.audio_mode)
    state.beat_sensitivity = finite_float(look.get("beat_sensitivity"), state.beat_sensitivity)
    state.attack_rate = finite_float(look.get("attack_rate"), state.attack_rate)
    state.decay = finite_float(look.get("decay"), state.decay)
    state.beat_decay = finite_float(look.get("beat_decay"), state.beat_decay)
    state.peak_hold_ms = int(finite_float(look.get("peak_hold_ms"), state.peak_hold_ms))
    state.decay_curve = str(look.get("decay_curve", state.decay_curve))
    state.min_brightness = finite_float(look.get("min_brightness"), state.min_brightness)
    state.max_brightness = finite_float(look.get("max_brightness"), state.max_brightness)
    state.kick_boost = finite_float(look.get("kick_boost"), state.kick_boost)
    state.beam_spread = int(finite_float(look.get("beam_spread"), state.beam_spread))


def apply_scene(rule: dict[str, Any]) -> bool:
    """Apply an automatic scene: its inline look, or a saved preset's look."""
    look = dict(rule.get("look") or {})
    preset_name = rule.get("preset")
    if preset_name:
        preset = state.presets.get(preset_name)
        if not preset:
            print(f"[ML] Scene {rule.get('name')!r}: preset {preset_name!r} not found")
            return False
        # A preset's look keys first, the rule's own look on top.
        look = {**audio_ml.normalize_look(preset), **look}
    if not look:
        return False
    apply_look_params(look)
    state.active_scene = str(rule.get("name"))
    print(f"[ML] Scene -> {state.active_scene}")
    return True


async def ml_scene_loop() -> None:
    """Hands config changes to the analyzer and applies automatic scenes."""
    seen_version = state.ml_config_version
    while True:
        await asyncio.sleep(0.5)
        try:
            if state.ml_config_version != seen_version:
                seen_version = state.ml_config_version
                music.reconfigure(state.ml_config)
                if not state.ml_config["scenes"]["enabled"]:
                    state.active_scene = None
            if not state.audio_enabled:
                continue
            rule = music.poll_scene(time.monotonic())
            if rule is not None and apply_scene(rule):
                await ui_hub.broadcast(get_full_snapshot())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - never let scenes stop the server
            print(f"[ML] Scene loop error ({type(exc).__name__}: {exc})")


def apply_ml_settings(msg: dict[str, Any]) -> None:
    """UI changes to audio.ml; invalid values fall back via normalize_config."""
    merged = copy.deepcopy(state.ml_config)
    for key in ("beat_tracker", "beat_source", "classifier"):
        if isinstance(msg.get(key), str):
            merged[key] = msg[key]
    if isinstance(msg.get("scenes_enabled"), bool):
        merged["scenes"]["enabled"] = msg["scenes_enabled"]
    state.ml_config = audio_ml.normalize_config(merged)
    state.config["audio"]["ml"] = copy.deepcopy(state.ml_config)
    state.ml_config_version += 1


def apply_preset(name: str) -> bool:
    preset = state.presets.get(name)
    if not preset:
        return False
    state.active_preset = name
    state.active_scene = None
    # A manual look wins over automatic scenes for one hold period.
    music.hold_scene(time.monotonic())
    state.audio_mode = preset.get("audio_mode", state.audio_mode)
    state.beat_sensitivity = finite_float(preset.get("beat_sensitivity"), state.beat_sensitivity)
    state.attack_rate = finite_float(preset.get("attack_rate"), state.attack_rate)
    state.decay = finite_float(preset.get("decay"), state.decay)
    state.beat_decay = finite_float(preset.get("beat_decay"), state.beat_decay)
    state.peak_hold_ms = int(finite_float(preset.get("peak_hold_ms"), state.peak_hold_ms))
    state.decay_curve = str(preset.get("decay_curve", state.decay_curve))
    state.min_brightness = finite_float(preset.get("min_brightness"), state.min_brightness)
    state.max_brightness = finite_float(preset.get("max_brightness"), state.max_brightness)
    state.kick_boost = finite_float(preset.get("kick_boost"), state.kick_boost)
    state.beam_spread = int(finite_float(preset.get("beam_spread"), state.beam_spread))
    state.trusses = normalize_trusses(preset.get("trusses"))
    state.replace_fixtures(normalize_fixtures(preset.get("fixtures", []), state.trusses))
    return True


def start_audio_capture(stop_event: threading.Event) -> threading.Thread | None:
    """Start loopback capture, or hold audio off when `soundcard` is missing."""
    if sc is None:
        reason = f"soundcard not available ({SOUNDCARD_IMPORT_ERROR})"
        print(f"[Audio] Audio disabled: {reason}. Starting without audio-reactive features.")
        state.mark_audio_unavailable(reason)
        return None
    audio_thread = threading.Thread(target=audio_capture_thread, args=(stop_event,), daemon=True)
    audio_thread.start()
    return audio_thread


@asynccontextmanager
async def lifespan(app: FastAPI):
    stop_event = threading.Event()
    if start_audio_capture(stop_event) is not None:
        # ML workers only make sense with captured audio; each one loads its
        # package lazily and reports "unavailable" when it is not installed.
        music.start()

    # The backend is read once at startup; changing it needs a restart.
    direct_output.configure(state.config.get("output"))
    if direct_output.active:
        print(f"[DMX] Output backend: {direct_output.backend} (QLC+ bridge off)")
        if direct_output.is_usb:
            usb_universe = direct_output.usb_universe()
            skipped = sorted(
                {
                    str(fx.get("label") or fx.get("id"))
                    for fx in state.config.get("fixtures", [])
                    if clamp_universe(fx.get("universe", 1)) != usb_universe
                }
            )
            if skipped:
                print(
                    f"[DMX] USB output sends universe {usb_universe} only; "
                    f"not output: {', '.join(skipped)}"
                )
        qlc_task = asyncio.create_task(direct_output.run_forever())
        poll_task = asyncio.create_task(asyncio.Event().wait())
    else:
        qlc_task = asyncio.create_task(qlc.run_forever())
        poll_task = asyncio.create_task(qlc.poll_loop())
    dmx_task = asyncio.create_task(dmx_loop())
    telemetry_task = asyncio.create_task(telemetry_loop())
    stats_task = asyncio.create_task(phase0_stats_loop())
    scene_task = asyncio.create_task(ml_scene_loop())

    srv = state.config["server"]
    if srv.get("open_browser", True):
        threading.Timer(1.0, lambda: webbrowser.open(f"http://{srv['host']}:{srv['port']}")).start()

    yield

    state.nodes.flush()
    stop_event.set()
    music.stop()
    scene_task.cancel()
    qlc_task.cancel()
    poll_task.cancel()
    dmx_task.cancel()
    telemetry_task.cancel()
    stats_task.cancel()


app = FastAPI(title="QLC+ 5 Stage Visualizer & DMX Studio", lifespan=lifespan)


def static_file_path(name: str) -> Path | None:
    """Look up a static file in static/ first, then the project root."""
    for base in (STATIC_DIR, BASE_DIR):
        candidate = base / name
        if candidate.exists():
            return candidate
    return None


def dashboard_index_path() -> Path | None:
    return static_file_path("index.html")


def service_worker_build_id() -> str:
    """Cache-busting id for the offline shell.

    Covers both the dashboard and the worker itself so editing either file
    produces a new service-worker cache name.
    """
    parts: list[str] = []
    for name in ("index.html", "sw.js"):
        path = static_file_path(name)
        if path is None:
            continue
        try:
            st = path.stat()
        except OSError:
            continue
        parts.append(f"{st.st_mtime_ns}-{st.st_size}")
    return "_".join(parts) if parts else "dev"


@app.get("/sw.js")
async def serve_service_worker():
    sw_path = static_file_path("sw.js")
    if sw_path is None:
        return Response("/* sw.js missing */", status_code=404, media_type="application/javascript")
    try:
        content = sw_path.read_text(encoding="utf-8").replace("__BUILD_ID__", service_worker_build_id())
    except OSError:
        return Response("/* sw.js unavailable */", status_code=500, media_type="application/javascript")
    return Response(
        content,
        media_type="application/javascript",
        headers={
            "Cache-Control": "no-cache",
            "Service-Worker-Allowed": "/",
        },
    )


VENDOR_FILES = {
    "litegraph.min.js": "text/javascript",
    "litegraph.css": "text/css",
}


@app.get("/vendor/{name}")
async def serve_vendor(name: str):
    media_type = VENDOR_FILES.get(name)
    if media_type is None:
        return Response("", status_code=404)
    path = STATIC_DIR / "vendor" / name
    if not path.exists():
        return Response("", status_code=404)
    return FileResponse(path, media_type=media_type)


@app.get("/")
async def serve_dashboard():
    index = dashboard_index_path()
    if index is not None:
        return FileResponse(index)
    return JSONResponse({"error": "index.html not found in static/ or root directory"}, status_code=404)


@app.get("/api/state")
async def api_get_state():
    return JSONResponse(get_full_snapshot())


@app.get("/api/config")
async def api_get_config():
    # Exporting the config must not write config.json or clear a previous
    # upload error; only an explicit save should touch the disk.
    state.persist_runtime_to_config(write_to_disk=False)
    return JSONResponse(state.config)


@app.post("/api/config")
async def api_upload_config(request: Request):
    body = await request.json()
    ok, err = state.apply_uploaded_config(body, filename="api_upload.json", persist_to_disk=True)
    if not ok:
        return JSONResponse({"ok": False, "error": err}, status_code=400)
    await ui_hub.broadcast(get_full_snapshot())
    return {"ok": True, "config_version": state.config_version}


@app.get("/api/presets")
async def api_list_presets():
    return {"active_preset": state.active_preset, "presets": state.presets}


@app.post("/api/presets/load/{name}")
async def api_load_preset(name: str):
    if not apply_preset(name):
        return JSONResponse({"ok": False, "error": "Preset not found"}, status_code=404)
    await ui_hub.broadcast(get_full_snapshot())
    return {"ok": True, "active_preset": state.active_preset}


class ChannelPayload(BaseModel):
    updates: list[dict[str, int]]
    disable_audio: bool = False


@app.post("/api/channels")
async def api_set_channels(payload: ChannelPayload):
    if payload.disable_audio:
        state.set_audio_enabled(False)
    for item in payload.updates:
        state.set_manual_channel(int(item["channel"]), int(item["value"]))
    await ui_hub.broadcast(get_full_snapshot())
    return {"ok": True}


async def handle_all_white(on: bool) -> None:
    """Latch or release the All White overlay with a forced transition frame.

    The forced send (with the adopt/ignore grace set by set_channels) keeps
    QlcEditDetector from reading our own white values as external QLC+ edits.
    """
    async with qlc.frame_lock:
        if on:
            state.white_universes = {
                int(fixture.get("universe", 1)) for fixture in state.fixtures
            }
            frame = all_white_frame(state.fixtures, state.white_universes)
        else:
            frame = all_white_release_frame(
                state.fixtures,
                state.white_universes,
                state.manual_channels,
                state.audio_enabled,
            )
            state.white_universes.clear()
        await qlc.set_channels(frame, force=True)
    await ui_hub.broadcast(get_full_snapshot())


async def apply_protected_channel_entries(raw: Any) -> bool:
    """Validate and apply a protected-channel apply; True when accepted.

    On success the hold values are pushed immediately with one forced frame
    (same shape as the All White transition frame) and skip channels lose any
    stale telemetry value. On failure the old setting stays untouched.
    """
    entries, error = validate_protected_entries(raw)
    if error is not None:
        return False
    state.set_protected_channels(entries)
    protected = qlc.protected_map()
    for channel, value in protected.items():
        if value is None:
            # The app no longer drives it; telemetry must not show a stale one.
            state.channels.pop(channel, None)
    frame = [(channel, value) for channel, value in protected.items() if value is not None]
    if frame:
        async with qlc.frame_lock:
            await qlc.set_channels(frame, force=True)
    return True


@app.post("/api/blackout/{universe}")
async def api_blackout(universe: int):
    state.set_audio_enabled(False, blackout=True)
    target = clamp_universe(universe)
    count = blackout_channel_count(
        target,
        state.fixtures,
        int(state.config["qlc"].get("blackout_channels", 64)),
    )
    offset = (target - 1) * 512
    zeros = [(offset + i + 1, 0) for i in range(count)]
    async with qlc.frame_lock:
        zeros.extend(state.take_raw_dmx_release())
        state.manual_channels.clear()
        state.clear_white_universe(target)
        await qlc.set_channels(zeros, force=True)
    await ui_hub.broadcast(get_full_snapshot())
    return {"ok": True, "universe": target}


@app.websocket("/ws")
async def dashboard_ws(ws: WebSocket):
    await ui_hub.connect(ws)
    preview_times: list[float] = []
    try:
        await ws.send_text(json.dumps(get_full_snapshot()))
        while True:
            raw = await ws.receive_text()
            msg = json.loads(raw)
            mtype = msg.get("type")

            if mtype == "client_perf" and APP_PERF:
                try:
                    cp = {k: float(msg.get(k, 0) or 0) for k in (
                        "b_rate", "gap_mean", "gap_std", "gap_max", "r_rate",
                        "apply_rate", "apply_avg", "apply_max", "long_rate",
                        "long_max", "writes_rate",
                    )}
                except (TypeError, ValueError):
                    cp = None
                if cp is not None:
                    print(
                        f"[ClientPerf] tab={str(msg.get('tab', '?'))[:8]} "
                        f"vis={str(msg.get('vis', '?'))[:8]} "
                        f"focus={bool(msg.get('focus'))} "
                        f"B/s={cp['b_rate']:.1f} "
                        f"gaps={cp['gap_mean']:.1f}/{cp['gap_std']:.1f}/{cp['gap_max']:.0f}ms "
                        f"R/s={cp['r_rate']:.1f} apply/s={cp['apply_rate']:.1f} "
                        f"({cp['apply_avg']:.2f}/{cp['apply_max']:.2f}ms) "
                        f"long/s={cp['long_rate']:.1f} max={cp['long_max']:.0f}ms "
                        f"writes/s={cp['writes_rate']:.0f}"
                    )

            elif mtype == "node_select_preview":
                now_preview = time.monotonic()
                preview_times[:] = [
                    stamp for stamp in preview_times if now_preview - stamp < 1.0
                ]
                if len(preview_times) < 20:
                    preview_times.append(now_preview)
                    req = msg.get("req")
                    universe = msg.get("universe")
                    channel = msg.get("channel")
                    if not isinstance(universe, str) or not isinstance(channel, str):
                        result = {
                            "ok": False,
                            "errors": {
                                "universe": None if isinstance(universe, str) else "must be text",
                                "channel": None if isinstance(channel, str) else "must be text",
                            },
                            "count": 0,
                            "summary": "",
                        }
                    else:
                        try:
                            limit_from = int(msg.get("limit_from", 1))
                            limit_to = int(msg.get("limit_to", 512))
                        except (TypeError, ValueError):
                            limit_from, limit_to = 1, 512
                        try:
                            result = nodegraph.preview_selection(
                                universe, channel, limit_from, limit_to
                            )
                        except Exception as exc:
                            result = {
                                "ok": False,
                                "errors": {"universe": str(exc), "channel": str(exc)},
                                "count": 0,
                                "summary": "",
                            }
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_select_preview",
                            "req": req,
                            **result,
                        }))
                    except Exception:
                        pass

            elif mtype == "upload_config":
                raw_json = str(msg.get("raw_json", ""))
                filename = str(msg.get("filename", "config.json"))
                persist = bool(msg.get("persist", True))
                ok, err = state.apply_uploaded_config(raw_json, filename=filename, persist_to_disk=persist)
                await ws.send_text(json.dumps({
                    "type": "config_upload_result",
                    "ok": ok,
                    "filename": filename,
                    "version": state.config_version,
                    "error": err,
                }))
                if ok:
                    await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "set_channels":
                pairs = [(int(u["channel"]), int(u["value"])) for u in msg.get("updates", [])]
                for ch, val in pairs:
                    state.set_manual_channel(ch, val)

            elif mtype == "set_aim":
                # Validation lives in AimState: bad input is ignored, never fatal.
                before_aim = state.aim.snapshot()
                if state.aim.set(msg.get("mode"), msg.get("u"), msg.get("v")):
                    after_aim = state.aim.snapshot()
                    if after_aim["mode"] != before_aim["mode"]:
                        vlog(
                            1,
                            f"[Aim] mode {before_aim['mode']} -> {after_aim['mode']} "
                            f"target ({after_aim['u']:.3f}, {after_aim['v']:.3f})",
                            "aim_mode",
                        )
                    elif (after_aim["u"], after_aim["v"]) != (before_aim["u"], before_aim["v"]):
                        vlog(
                            1,
                            f"[Aim] target ({after_aim['u']:.3f}, {after_aim['v']:.3f})",
                            "aim_target",
                        )
                else:
                    vlog(
                        1,
                        f"[Aim] rejected set_aim mode={msg.get('mode')!r} "
                        f"u={msg.get('u')!r} v={msg.get('v')!r}",
                        "aim_reject",
                    )

            elif mtype == "aim_calibrate":
                # Read-only: solve and reply, never touch the fixture or config.
                await ws.send_text(json.dumps(aim_calibrate_reply(msg)))

            elif mtype == "set_spectrum":
                enabled = msg.get("enabled")
                if isinstance(enabled, bool):
                    ui_hub.set_spectrum(ws, enabled)

            elif mtype == "set_ml":
                apply_ml_settings(msg)
                await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "set_node_graph":
                try:
                    state.nodes.set_graph(msg.get("graph"))
                    await ws.send_text(json.dumps({
                        "type": "node_graph_result",
                        "ok": True,
                        "error": None,
                        "graph_rev": state.nodes.graph_rev,
                    }))
                    changed = json.dumps({
                        "type": "node_graph_changed",
                        "graph_rev": state.nodes.graph_rev,
                    })
                    for client in list(ui_hub.clients):
                        if client is ws:
                            continue
                        try:
                            await client.send_text(changed)
                        except Exception:
                            pass
                except Exception as exc:
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_graph_result",
                            "ok": False,
                            "error": str(exc),
                            "graph_rev": state.nodes.graph_rev,
                        }))
                    except Exception:
                        pass

            elif mtype == "set_node_param":
                try:
                    value = state.nodes.set_param(
                        msg.get("id"),
                        msg.get("key"),
                        msg.get("value"),
                    )
                    updated = json.dumps({
                        "type": "node_param",
                        "id": msg.get("id"),
                        "key": msg.get("key"),
                        "value": value,
                    })
                    for client in list(ui_hub.clients):
                        if client is ws:
                            continue
                        try:
                            await client.send_text(updated)
                        except Exception:
                            pass
                except Exception as exc:
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_graph_result",
                            "ok": False,
                            "error": str(exc),
                            "graph_rev": state.nodes.graph_rev,
                        }))
                    except Exception:
                        pass

            elif mtype == "set_nodes_enabled":
                try:
                    enabled = msg.get("enabled")
                    if not isinstance(enabled, bool):
                        raise ValueError("enabled must be true or false")
                    state.nodes.set_enabled(enabled)
                except Exception as exc:
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_graph_result",
                            "ok": False,
                            "error": str(exc),
                            "graph_rev": state.nodes.graph_rev,
                        }))
                    except Exception:
                        pass

            elif mtype == "node_button":
                try:
                    node_id = msg.get("id")
                    down = msg.get("down")
                    if isinstance(node_id, bool) or not isinstance(node_id, int):
                        raise ValueError("id must be an integer")
                    if not isinstance(down, bool):
                        raise ValueError("down must be true or false")
                    state.nodes.buttons[node_id] = down
                except Exception as exc:
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_graph_result",
                            "ok": False,
                            "error": str(exc),
                            "graph_rev": state.nodes.graph_rev,
                        }))
                    except Exception:
                        pass

            elif mtype == "get_node_graph":
                try:
                    await ws.send_text(json.dumps({
                        "type": "node_graph",
                        "graph": state.nodes.graph,
                        "graph_rev": state.nodes.graph_rev,
                    }))
                except Exception as exc:
                    try:
                        await ws.send_text(json.dumps({
                            "type": "node_graph_result",
                            "ok": False,
                            "error": str(exc),
                            "graph_rev": state.nodes.graph_rev,
                        }))
                    except Exception:
                        pass

            elif mtype == "blackout":
                state.set_audio_enabled(False, blackout=True)
                univ = clamp_universe(int(msg.get("universe", 1)))
                count = blackout_channel_count(
                    univ,
                    state.fixtures,
                    int(state.config["qlc"].get("blackout_channels", 64)),
                )
                offset = (univ - 1) * 512
                zeros = [(offset + i + 1, 0) for i in range(count)]
                async with qlc.frame_lock:
                    zeros.extend(state.take_raw_dmx_release())
                    state.manual_channels.clear()
                    state.clear_white_universe(univ)
                    await qlc.set_channels(zeros, force=True)
                await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "all_white":
                # Explicit boolean: idempotent, safe with several clients.
                if isinstance(msg.get("on"), bool):
                    await handle_all_white(msg["on"])

            elif mtype == "set_protected_channels":
                accepted = await apply_protected_channel_entries(msg.get("entries"))
                if not accepted:
                    await ws.send_text(json.dumps({
                        "type": "protected_channels_result",
                        "ok": False,
                        "error": "Invalid protected channel entry — the saved setting was kept.",
                    }))
                else:
                    await ws.send_text(json.dumps({
                        "type": "protected_channels_result",
                        "ok": True,
                        "error": None,
                    }))
                await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "toggle_function":
                fid = int(msg["id"])
                active = bool(msg["active"])
                await qlc.set_function_status(fid, active)
                await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "sync_functions":
                await qlc.refresh_functions()

            elif mtype == "update_audio_config":
                if "audio_enabled" in msg:
                    state.set_audio_enabled(bool(msg["audio_enabled"]))
                if "audio_mode" in msg:
                    state.audio_mode = str(msg["audio_mode"])
                if "beat_sensitivity" in msg:
                    state.beat_sensitivity = finite_float(msg["beat_sensitivity"], state.beat_sensitivity)
                if "attack_rate" in msg:
                    state.attack_rate = finite_float(msg["attack_rate"], state.attack_rate)
                if "decay" in msg:
                    state.decay = finite_float(msg["decay"], state.decay)
                if "beat_decay" in msg:
                    state.beat_decay = finite_float(msg["beat_decay"], state.beat_decay)
                if "peak_hold_ms" in msg:
                    state.peak_hold_ms = int(finite_float(msg["peak_hold_ms"], state.peak_hold_ms))
                if "decay_curve" in msg:
                    state.decay_curve = str(msg["decay_curve"])
                if "noise_gate" in msg:
                    state.noise_gate = finite_float(msg["noise_gate"], state.noise_gate)
                if "min_brightness" in msg:
                    state.min_brightness = finite_float(msg["min_brightness"], state.min_brightness)
                if "max_brightness" in msg:
                    state.max_brightness = finite_float(msg["max_brightness"], state.max_brightness)
                if "kick_boost" in msg:
                    state.kick_boost = finite_float(msg["kick_boost"], state.kick_boost)
                if "beam_spread" in msg:
                    state.beam_spread = int(finite_float(msg["beam_spread"], state.beam_spread))
                if "trusses" in msg:
                    state.trusses = normalize_trusses(msg["trusses"])
                if "fixtures" in msg:
                    state.replace_fixtures(normalize_fixtures(msg["fixtures"], state.trusses))
                if isinstance(msg.get("aim"), dict):
                    merged = dict(state.aim_config)
                    merged.update(msg["aim"])
                    state.aim_config = aim.normalize_config(merged)
                    state.config["aim"] = copy.deepcopy(state.aim_config)
                await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "save_preset":
                name = str(msg.get("name", "")).strip()
                if name:
                    state.presets[name] = {
                        "audio_mode": state.audio_mode,
                        "beat_sensitivity": state.beat_sensitivity,
                        "attack_rate": state.attack_rate,
                        "decay": state.decay,
                        "beat_decay": state.beat_decay,
                        "peak_hold_ms": state.peak_hold_ms,
                        "decay_curve": state.decay_curve,
                        "min_brightness": state.min_brightness,
                        "max_brightness": state.max_brightness,
                        "kick_boost": state.kick_boost,
                        "beam_spread": state.beam_spread,
                        "trusses": copy.deepcopy(state.trusses),
                        "fixtures": copy.deepcopy(state.fixtures),
                    }
                    state.active_preset = name
                    PRESETS_FILE.write_text(json.dumps(state.presets, indent=2), encoding="utf-8")
                    await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "load_preset":
                name = str(msg.get("name", ""))
                if apply_preset(name):
                    await ui_hub.broadcast(get_full_snapshot())

            elif mtype == "delete_preset":
                name = str(msg.get("name", ""))
                if name in state.presets and len(state.presets) > 1:
                    del state.presets[name]
                    if state.active_preset == name:
                        apply_preset(next(iter(state.presets.keys())))
                    PRESETS_FILE.write_text(json.dumps(state.presets, indent=2), encoding="utf-8")
                    await ui_hub.broadcast(get_full_snapshot())

    except WebSocketDisconnect:
        pass
    except Exception as exc:
        # A malformed message or bad field must not leave a dead socket in the
        # client set, where every telemetry broadcast would keep hitting it.
        print(f"[WS] Client error ({type(exc).__name__}: {exc})")
    finally:
        ui_hub.disconnect(ws)
        if not ui_hub.clients:
            state.nodes.buttons.clear()


if __name__ == "__main__":
    configure_verbose_from_argv()
    srv_cfg = state.config["server"]
    uvicorn.run(
        app,
        host=srv_cfg["host"],
        port=int(srv_cfg["port"]),
        log_level="warning",
        # Browser dashboard sockets can sleep/close without a close frame.
        # Uvicorn's keepalive pings then time out and log a noisy
        # ConnectionClosedError traceback. Telemetry broadcasts already prune
        # dead clients, so disable server-side WebSocket pings.
        ws_ping_interval=None,
        ws_ping_timeout=None,
    )