"""Beat wave: a beat travels across the rig instead of hitting every light at once.

Each light gets a delay from where it hangs, like a console phaser's phase
spread (grandMA "phase 0 thru 360", wings for a mirrored centre-out):

    out   centre out: the middle lights hit first, the wave runs to both ends
    in    outside in: the end lights first, meeting in the middle
    ltr   left to right (stage x, as seen from the audience)
    rtl   right to left
    down  top to down: bar by bar from the back of the stage (Stage Back,
          Mid, Front, then FOH 2, FOH 1 ...), by each bar's depth
    up    down to top: the reverse

``positions`` gives each light a 0-1 place on the wave; a light's delay is
that place times the wave time. The kick flash samples the beat at
``now - delay`` per light (exactly from the beat clock when it is locked,
else from a short history of the beat envelope), and a chaser plays each
light's step that much later, so the step change ripples out.
"""

from __future__ import annotations

import bisect
import math
from collections import deque
from typing import Any

MODES = ("off", "out", "in", "ltr", "rtl", "down", "up")
DEFAULT_MS = 300
MIN_MS = 20
MAX_MS = 2000
# History the delayed kick envelope is read from (longest wave + margin).
HISTORY_SEC = MAX_MS / 1000.0 + 0.25
# Two lights closer than this (in stage-x units) count as the same column.
SAME_X = 0.004


def clean_mode(value: Any) -> str:
    text = str(value or "").lower()
    return text if text in MODES else "off"


def clamp_ms(value: Any, default: int = DEFAULT_MS) -> int:
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(ms):
        return default
    return int(max(MIN_MS, min(MAX_MS, round(ms))))


def _x(fx: dict[str, Any]) -> float:
    try:
        x = float(fx.get("x", 0.5))
    except (TypeError, ValueError):
        return 0.5
    return x if math.isfinite(x) else 0.5


def positions(
    fixtures: list[dict[str, Any]],
    trusses: list[dict[str, Any]] | None,
    mode: str,
) -> dict[str, float]:
    """{fixture id: 0..1 place on the wave}; 0 hits first. Empty when off."""
    mode = clean_mode(mode)
    if mode == "off" or not fixtures:
        return {}
    out: dict[str, float] = {}
    if mode in ("down", "up"):
        depth: dict[str, float] = {}
        for i, truss in enumerate(trusses or []):
            try:
                d = float(truss.get("depth_m", truss.get("y", i)))
            except (TypeError, ValueError):
                d = float(i)
            depth[str(truss.get("id"))] = d if math.isfinite(d) else float(i)
        used = sorted({depth.get(str(fx.get("truss_id")), 0.0) for fx in fixtures})
        rank = {d: i for i, d in enumerate(used)}
        last = max(1, len(used) - 1)
        for fx in fixtures:
            p = rank[depth.get(str(fx.get("truss_id")), 0.0)] / last if len(used) > 1 else 0.0
            out[str(fx.get("id"))] = round(p if mode == "down" else 1.0 - p, 4)
        return out
    xs = [_x(fx) for fx in fixtures]
    lo, hi = min(xs), max(xs)
    span = hi - lo
    if span < SAME_X:
        return {str(fx.get("id")): 0.0 for fx in fixtures}
    centre = (lo + hi) / 2.0
    for fx, x in zip(fixtures, xs):
        if mode == "ltr":
            p = (x - lo) / span
        elif mode == "rtl":
            p = (hi - x) / span
        else:
            p = abs(x - centre) / (span / 2.0)
            # Snap the middle column(s) to 0 so the wave starts on a light.
            if abs(x - centre) < SAME_X:
                p = 0.0
            if mode == "in":
                p = 1.0 - p
        out[str(fx.get("id"))] = round(max(0.0, min(1.0, p)), 4)
    return out


class History:
    """Recent (time, values) frames, read back at an earlier time."""

    def __init__(self, keep_sec: float = HISTORY_SEC) -> None:
        self.keep = keep_sec
        self._t: deque[float] = deque()
        self._v: deque[tuple[float, ...]] = deque()

    def push(self, t: float, *values: float) -> None:
        if self._t and t <= self._t[-1]:
            # Same frame time again: keep the newest values.
            self._v[-1] = tuple(values)
            return
        self._t.append(t)
        self._v.append(tuple(values))
        while self._t and self._t[0] < t - self.keep:
            self._t.popleft()
            self._v.popleft()

    def sample(self, t: float, default: tuple[float, ...]) -> tuple[float, ...]:
        """Values at time ``t``, linearly between the frames around it."""
        times = self._t
        if not times:
            return default
        if t >= times[-1]:
            return self._v[-1]
        if t <= times[0]:
            return self._v[0]
        i = bisect.bisect_right(times, t)
        t0, t1 = times[i - 1], times[i]
        v0, v1 = self._v[i - 1], self._v[i]
        a = (t - t0) / (t1 - t0) if t1 > t0 else 1.0
        return tuple(x + (y - x) * a for x, y in zip(v0, v1))

    def clear(self) -> None:
        self._t.clear()
        self._v.clear()


class TestWave:
    """One wave fired by hand (Test wave button), so the effect can be seen
    without music: each light flashes full, then fades, at its delay."""

    HOLD_SEC = 0.06  # peak held at least one DMX frame
    TAU_SEC = 0.16   # fade after the peak
    TAIL_SEC = 0.9   # how long the last light keeps fading

    def __init__(self) -> None:
        self.t0: float | None = None
        self.delays: dict[str, float] = {}

    def start(self, now: float, delays: dict[str, float]) -> None:
        self.t0 = now
        self.delays = dict(delays)

    @property
    def active(self) -> bool:
        return self.t0 is not None

    def level(self, now: float, fixture_id: str) -> float | None:
        """0..1 for one light now; None before the wave reaches it."""
        if self.t0 is None:
            return None
        age = now - self.t0 - self.delays.get(fixture_id, 0.0)
        if age < 0:
            return None
        return math.exp(-max(0.0, age - self.HOLD_SEC) / self.TAU_SEC)

    def finished(self, now: float) -> bool:
        if self.t0 is None:
            return True
        last = max(self.delays.values(), default=0.0)
        if now - self.t0 > last + self.TAIL_SEC:
            self.t0 = None
            self.delays = {}
            return True
        return False
