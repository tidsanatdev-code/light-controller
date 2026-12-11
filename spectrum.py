"""Pure EQ spectrum math: log-spaced FFT bins for the Audio-tab analyzer.

No I/O and no imports from ``app``.  ``compute_spectrum_bins`` is
deterministic, so it can be tested without an audio device.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

DEFAULT_CONFIG: dict[str, Any] = {
    "bins": 96,
    "tilt_db_per_oct": 3.0,
    "floor_db": -90.0,
}

MIN_HZ = 20.0
MAX_HZ = 20000.0
WINDOW_SAMPLES = 4096


def _finite(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def normalize_config(raw: Any) -> dict[str, Any]:
    """Return a complete, clamped ``audio.spectrum`` section."""
    source = raw if isinstance(raw, dict) else {}
    bins = int(round(_finite(source.get("bins"), 96.0)))
    return {
        "bins": max(32, min(160, bins)),
        "tilt_db_per_oct": _clamp(_finite(source.get("tilt_db_per_oct"), 3.0), -6.0, 12.0),
        "floor_db": _clamp(_finite(source.get("floor_db"), -90.0), -120.0, -20.0),
    }


def public_config(config: dict[str, Any]) -> dict[str, Any]:
    """Snapshot-friendly config plus the fixed axis bounds."""
    return {
        "bins": int(config.get("bins", 96)),
        "min_hz": MIN_HZ,
        "max_hz": MAX_HZ,
        "floor_db": float(config.get("floor_db", -90.0)),
    }


def compute_spectrum_bins(
    samples_mono: Any,
    sample_rate: float,
    n_bins: int = 96,
    min_hz: float = MIN_HZ,
    max_hz: float = MAX_HZ,
    floor_db: float = -90.0,
    tilt_db_per_oct: float = 3.0,
) -> list[int]:
    """Return ``n_bins`` log-spaced levels, 0 = ``floor_db`` and 255 = 0 dBFS.

    A Hann window and a 4096-sample (or longer) window give the bass enough
    resolution; each log bin takes the strongest FFT bin inside it, or
    interpolates the dB curve when the bin is narrower than one FFT bin.
    """
    n_bins = max(1, int(n_bins))
    floor_db = _finite(floor_db, -90.0)
    if floor_db >= 0.0:
        # The 0..255 mapping needs a negative floor; keep it sane.
        floor_db = -1e-6
    tilt = _finite(tilt_db_per_oct, 3.0)
    min_hz = _finite(min_hz, MIN_HZ)
    max_hz = _finite(max_hz, MAX_HZ)
    rate = _finite(sample_rate, 0.0)
    zeros = [0] * n_bins
    if rate <= 0.0 or min_hz <= 0.0 or max_hz <= min_hz:
        return zeros

    samples = np.asarray(samples_mono, dtype=np.float64).reshape(-1)
    samples = np.nan_to_num(samples, nan=0.0, posinf=0.0, neginf=0.0)
    if samples.size < 2:
        return zeros

    # Never ask for frequencies above what this sample rate can represent.
    top_hz = min(max_hz, 0.98 * (rate * 0.5))
    if top_hz <= min_hz:
        return zeros

    window = np.hanning(samples.size)
    magnitude = np.abs(np.fft.rfft(samples * window))
    # A full-scale sine on a Hann window peaks at N/4.
    magnitude /= max(1e-12, samples.size / 4.0)
    freqs = np.fft.rfftfreq(samples.size, d=1.0 / rate)
    db = 20.0 * np.log10(np.maximum(magnitude, 1e-12))
    db += tilt * np.log2(np.maximum(freqs, 1.0) / 1000.0)

    edges = np.geomspace(min_hz, top_hz, n_bins + 1)
    centres = np.sqrt(edges[:-1] * edges[1:])
    resolution = rate / samples.size
    out: list[int] = []
    denominator = -floor_db
    for index in range(n_bins):
        low = float(edges[index])
        high = float(edges[index + 1])
        if high - low < resolution:
            # Bass bins are narrower than one FFT bin: interpolate instead of
            # leaving empty steps between them.
            value = float(np.interp(float(centres[index]), freqs, db))
        else:
            left = int(np.searchsorted(freqs, low, side="left"))
            right = int(np.searchsorted(freqs, high, side="left"))
            if right > left:
                value = float(np.max(db[left:right]))
            else:
                value = float(np.interp(float(centres[index]), freqs, db))
        if not math.isfinite(value):
            out.append(0)
            continue
        scaled = (value - floor_db) / denominator * 255.0
        out.append(max(0, min(255, int(round(scaled)))))
    return out
