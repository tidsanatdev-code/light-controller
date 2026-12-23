"""Phase-locked beat clock: fire kick flashes on the beat grid, not on detections.

Why: a detector that reacts to each kick is late by a varying amount (how
fast that kick's attack rises, which hop it lands in, output pacing), and it
also fires on off-beat bass notes. That is the "sometimes early, sometimes
late" look. Lighting consoles and DJ lighting tools do it differently: they
lock a tempo and phase (BPM master, tap tempo, beatgrid) and run effects on
that clock, so every flash has the same timing.

``BeatTracker`` does the same live:

* observations (onset times from the kick detector, and beats from the ML
  tracker when it runs) estimate the tempo from inter-onset intervals and
  then only *nudge* the phase and period of a running clock (a PLL);
* observations that do not fall near the grid are ignored, so off-beat bass
  notes and fills do not flash;
* while locked, beats are emitted at the predicted grid time (optionally a
  little early, to cancel output latency); while not locked, the caller
  falls back to reacting to onsets directly;
* lock and unlock use hysteresis, so the source does not flip back and forth.

All times are seconds on one monotonic clock. Pure Python, no threads.
"""

from __future__ import annotations

import math
from collections import deque

# Tempo range: exactly one octave, so every interval folds to one tempo.
# (With a wider range, kicks every 0.4 s could also read as 75 BPM, a grid
# on every second kick, which never locks.)
MIN_BPM = 88.0
MAX_BPM = 176.0
# Matching window around a grid point, as a fraction of the period: onsets
# inside GATE steer the clock, only those inside HIT_GATE count as hits.
GATE = 0.2
HIT_GATE = 0.1
# PLL gains: how much of each phase error is corrected (phase), and how much
# feeds the period. Small values = steady grid, slow to follow tempo changes.
PHASE_GAIN = 0.2
PERIOD_GAIN = 0.04
# Until the first lock the grid is still finding its place: correct faster.
SEEK_PHASE_GAIN = 0.5
# Lock after this many matched beats out of the last WINDOW grid beats...
LOCK_HITS = 5
# ...unlock when this many of the last WINDOW grid beats had no match.
UNLOCK_MISSES = 6
WINDOW = 8
# Kicks back on a held grid (end of a breakdown): lock again after this many
# hits in a row.
RELOCK_HITS = 2
# Onsets kept for the tempo estimate.
HISTORY_SEC = 8.0
TEMPO_TOL = 0.04
# The clock flashes only while the last grid beat had a matching onset: one
# missed kick (a breakdown starting) and it waits for the next real one.
MISS_GATE = 1
# Re-check the phase this often; move it only when the onsets clearly sit
# elsewhere (a seed on an off-beat bass note, or a drift).
REPHASE_GAIN = 1.25
# After it was locked, the grid is kept (unlocked) this long after the last
# matching kick, so a breakdown does not hand the grid to its bass line.
MEMORY_SEC = 16.0
# Meanwhile onsets weaker than this share of the kicks' peak are not used
# to place the grid (off-beat bass notes peak well below the kick).
KICK_FLOOR = 0.65


def _fold(interval: float) -> float | None:
    """Fold an inter-onset interval into the MIN_BPM..MAX_BPM period range."""
    lo, hi = 60.0 / MAX_BPM, 60.0 / MIN_BPM
    if interval <= 0.0:
        return None
    for _ in range(4):
        if interval < lo:
            interval *= 2.0
        elif interval > hi:
            interval /= 2.0
        else:
            return interval
    return interval if lo <= interval <= hi else None


def _wrap(error: float, period: float) -> float:
    """Signed distance to the nearest grid point, in -period/2..period/2."""
    return (error + 0.5 * period) % period - 0.5 * period


def _octave_of(period: float, reference: float) -> bool:
    """True if period is about 2x, 1/2, 3/2 or 2/3 of reference (the same
    music counted another way, e.g. a breakdown heard at half time)."""
    ratio = period / reference
    return any(abs(ratio - r) <= 2.0 * TEMPO_TOL * r for r in (2.0, 0.5, 1.5, 2.0 / 3.0))


def phase_score(onsets: list[tuple[float, float]], period: float, anchor: float) -> float:
    """How well onsets (time, strength) sit on the grid anchor + k*period."""
    gate = GATE * period
    score = 0.0
    for t, w in onsets:
        err = abs(_wrap(t - anchor, period))
        if err < gate:
            score += w * (1.0 - err / gate)
    return score


def best_phase(onsets: list[tuple[float, float]], period: float) -> tuple[float | None, float]:
    """Grid anchor that the strongest onsets agree on, and its score.

    Every onset is tried as an anchor; the winner is then refined to the
    strength-weighted mean of the onsets near it. Kicks are stronger than
    off-beat bass notes, so the grid lands on the kicks even when both are
    regular.
    """
    best, best_score = None, 0.0
    for t, _w in onsets:
        score = phase_score(onsets, period, t)
        if score > best_score:
            best, best_score = t, score
    if best is None:
        return None, 0.0
    gate = GATE * period
    num = den = 0.0
    for t, w in onsets:
        err = _wrap(t - best, period)
        if abs(err) < gate:
            num += w * err
            den += w
    if den > 0.0:
        best += num / den
    return best, best_score


def estimate_period(times: list[float]) -> tuple[float | None, int]:
    """Most supported beat period from onset times (and its support count).

    Uses intervals between each onset and the next few (not just neighbours),
    folded into the tempo range, and picks the period that the most
    intervals agree with within TEMPO_TOL. Robust to missing and extra onsets.
    """
    if len(times) < 4:
        return None, 0
    candidates: list[float] = []
    for i, t in enumerate(times):
        for j in range(i + 1, min(len(times), i + 5)):
            folded = _fold(times[j] - t)
            if folded is not None:
                candidates.append(folded)
    if not candidates:
        return None, 0
    best, best_support = None, 0
    for c in candidates:
        support = [x for x in candidates if abs(x - c) <= TEMPO_TOL * c]
        if len(support) > best_support:
            best_support = len(support)
            best = sum(support) / len(support)
    return best, best_support


class BeatTracker:
    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.period: float | None = None
        self.next_beat: float | None = None
        self.locked = False
        self.beat_index = 0
        self.last_emitted: float | None = None
        # Last grid beat emitted while driving (the last one that flashed).
        self.last_flashed: float | None = None
        # [time, strength] of recent onsets.
        self._onsets: deque[list[float]] = deque()
        self._matched_current = False
        self._results: deque[bool] = deque(maxlen=WINDOW)
        # The newest result is provisional until its late-hit window closes
        # (the detector hears a kick a few ms after the grid fires it).
        self._grace = False
        self._last_estimate_at = -math.inf
        # Onsets that matched the grid (same lists as in _onsets).
        self._hits: deque[list[float]] = deque(maxlen=16)
        # Onsets far from the grid (evidence against it), as in _onsets.
        self._strays: deque[list[float]] = deque()
        self._was_locked = False

    # -- state

    @property
    def bpm(self) -> float | None:
        return None if self.period is None else 60.0 / self.period

    @property
    def recent_misses(self) -> int:
        """Grid beats in a row (most recent first) that had no matching onset."""
        count = 0
        results = list(self._results)
        if self._grace and results:
            results.pop()
        for hit in reversed(results):
            if hit:
                break
            count += 1
        return count

    @property
    def holding(self) -> bool:
        """Unlocked, but keeping the grid of a recent lock (breakdown)."""
        return not self.locked and self._was_locked and self.next_beat is not None

    @property
    def kick_level(self) -> float | None:
        """Median peak of the last kicks that hit the grid, or None."""
        if len(self._hits) < 4:
            return None
        values = sorted(w for _t, w in self._hits)
        return values[len(values) // 2]

    def _strong(self, onsets: list[list[float]]) -> list[list[float]]:
        level = self.kick_level
        if level is None:
            return list(onsets)
        return [o for o in onsets if o[1] >= KICK_FLOOR * level]

    @property
    def driving(self) -> bool:
        """True while grid beats should flash (locked, and the last one hit)."""
        return self.locked and self.recent_misses < MISS_GATE

    def on_grid(self, t: float) -> bool:
        """True if ``t`` is within the hit window of a grid beat."""
        if self.period is None or self.next_beat is None:
            return False
        return abs(_wrap(t - self.next_beat, self.period)) <= HIT_GATE * self.period

    def phase(self, now: float) -> float | None:
        """0..1 position inside the current beat, or None without a grid."""
        if self.period is None or self.next_beat is None:
            return None
        return 1.0 - max(0.0, min(1.0, (self.next_beat - now) / self.period))

    # -- inputs

    def observe(self, t: float, weight: float = 1.0, strength: float = 1.0) -> bool:
        """Feed an onset/beat at time ``t``; returns True if it matched the grid.

        ``weight`` scales how much it steers the clock; ``strength`` (onset
        size) decides which phase wins when the grid is (re)placed.
        """
        onset = [t, max(0.0, float(strength))]
        self._onsets.append(onset)
        while self._onsets and self._onsets[0][0] < t - HISTORY_SEC:
            self._onsets.popleft()
        if self._hits and self._hits[-1][0] < t - MEMORY_SEC:
            self._hits.clear()
        if self.period is None or self.next_beat is None:
            self._seed(t)
            return False
        period = self.period
        # Nearest grid point to t (the upcoming beat or one already emitted).
        k = round((t - self.next_beat) / period)
        grid = self.next_beat + k * period
        error = t - grid
        if abs(error) > GATE * period:
            self._strays.append(onset)
            return False
        hit = abs(error) <= HIT_GATE * period
        w = max(0.0, min(1.0, weight))
        gain = PHASE_GAIN if self._was_locked else SEEK_PHASE_GAIN
        self.next_beat += gain * w * error
        self.period = min(60.0 / MIN_BPM, max(60.0 / MAX_BPM, period + PERIOD_GAIN * w * error))
        if not hit:
            return False
        self._hits.append(onset)
        if k >= 0:
            # Early hit for the upcoming beat (it fires on the grid anyway).
            self._matched_current = True
        elif k == -1 and self._results:
            # Late hit for the beat just emitted.
            self._results[-1] = True
            self._grace = False
            self._update_lock()
        return True

    def raise_strength(self, value: float) -> None:
        """Raise the latest onset's strength (to its peak, measured after it)."""
        if self._onsets and value > self._onsets[-1][1]:
            self._onsets[-1][1] = float(value)

    def _times(self) -> list[float]:
        return [t for t, _w in self._strong(self._onsets)]

    def _place(self, period: float, now: float, onsets: list[list[float]] | None = None) -> bool:
        """Put the grid where the onsets agree; next_beat ends up after now."""
        if onsets is None:
            onsets = self._strong(self._onsets)
        anchor, _score = best_phase(onsets, period)
        if anchor is None:
            return False
        self.period = period
        steps = math.floor((now - anchor) / period) + 1
        self.next_beat = anchor + steps * period
        self._results.clear()
        self._matched_current = False
        self._grace = False
        self._was_locked = False
        # Kicks and strays were measured against the old grid.
        self._hits.clear()
        self._strays.clear()
        return True

    def _seed(self, t: float) -> None:
        period, support = estimate_period(self._times())
        if period is None or support < 4:
            return
        if self._place(period, t):
            # The onset at t is on the grid if the grid came out on it:
            # a hit for the coming grid beat, or for the one just before.
            if self.next_beat - t <= HIT_GATE * period:
                self._matched_current = True
            elif t - (self.next_beat - period) <= HIT_GATE * period:
                self._results.append(True)

    def retempo(self, now: float) -> None:
        """Re-check tempo and phase from recent onsets (about once a second).

        Not locked and the onsets agree on another period (tempo change, or
        the first estimate was off): re-place the grid. Either way, if the
        strong onsets clearly sit on another phase than the grid (it seeded
        on an off-beat, or drifted), move the grid there and lock again.
        """
        if now - self._last_estimate_at < 1.0 or self.period is None or self.next_beat is None:
            return
        self._last_estimate_at = now
        if not self.locked:
            period, support = estimate_period(self._times())
            if (
                period is not None
                and support >= 6
                and abs(period - self.period) > 2.5 * TEMPO_TOL * self.period
                and not (self.holding and _octave_of(period, self.period))
            ):
                self._place(period, now)
                return
        recent = [o for o in self._strong(self._onsets) if o[0] >= now - HISTORY_SEC / 2]
        if len(recent) < 4:
            return
        anchor, score = best_phase(recent, self.period)
        if anchor is None:
            return
        current = phase_score(recent, self.period, self.next_beat)
        offset = abs(_wrap(anchor - self.next_beat, self.period))
        if offset > GATE * self.period and score > REPHASE_GAIN * current:
            self.locked = False
            self._place(self.period, now, recent)

    # -- output

    def advance(self, now: float, lead: float = 0.0) -> list[float]:
        """Grid beats due by ``now`` (+ ``lead``), as their exact grid times.

        Beats are returned only while locked; the grid keeps running (and
        counting hits and misses) either way. With ``lead`` > 0 beats are
        released that many seconds early, so a slow output path lands them
        on time; the returned time is still the grid time.
        """
        if self.period is None or self.next_beat is None:
            return []
        out: list[float] = []
        # Skip anything far behind (stalls) instead of bursting.
        if now - self.next_beat > 2.0 * self.period:
            behind = math.floor((now - self.next_beat) / self.period)
            self.next_beat += behind * self.period
            for _ in range(min(behind, WINDOW)):
                self._results.append(False)
            self._update_lock()
        if self._grace and self.last_emitted is not None:
            if now >= self.last_emitted + GATE * self.period:
                self._grace = False
        while self.next_beat <= now + lead:
            due = self.next_beat
            if self.driving:
                self.last_flashed = due
            self._results.append(self._matched_current)
            self._grace = not self._matched_current
            self._matched_current = False
            was_locked = self.locked
            self._update_lock()
            self.beat_index += 1
            self.last_emitted = due
            self.next_beat = due + self.period
            # (A beat that only now completes the lock was already shown
            # by the caller's own onset.)
            if was_locked and self.locked:
                out.append(due)
        last_hit = self._hits[-1][0] if self._hits else -math.inf
        if (
            len(self._results) == WINDOW
            and not any(self._results)
            and (not self._was_locked or now - last_hit > MEMORY_SEC)
        ):
            # Nothing has matched for a whole window (and, after a lock, for
            # MEMORY_SEC): drop the grid and wait for onsets to agree again.
            self.period = None
            self.next_beat = None
            self.locked = False
            self._grace = False
            self._was_locked = False
            self._hits.clear()
            self._strays.clear()
        return out

    def _update_lock(self) -> None:
        hits = sum(1 for r in self._results if r)
        misses = len(self._results) - hits
        if self.period is not None and self.next_beat is not None:
            since = self.next_beat - (WINDOW + 1) * self.period
            while self._strays and self._strays[0][0] < since:
                self._strays.popleft()
        # Strong onsets all over the place (no steady beat): do not lock onto
        # the few that happen to fall on a grid.
        steady = len(self._strong(self._strays)) <= hits // 2
        relock = (
            self._was_locked
            and len(self._results) >= RELOCK_HITS
            and all(list(self._results)[-RELOCK_HITS:])
        )
        if not self.locked and steady and (hits >= LOCK_HITS or relock):
            self.locked = True
            self._was_locked = True
        elif self.locked and misses >= UNLOCK_MISSES:
            self.locked = False


# ---------------------------------------------------------------------------
# Tap tempo: a hand-set grid that overrides the detected one
# ---------------------------------------------------------------------------

# Taps further apart than this start a new tap sequence.
TAP_RESET_SEC = 2.0
# Tempo range a tap sequence may set (wider than the detector's octave).
TAP_MIN_BPM = 40.0
TAP_MAX_BPM = 240.0
# Taps used for the tempo (the most recent ones).
TAP_KEEP = 8
# An interval further than this share from the median is a fumbled tap.
TAP_OUTLIER = 0.2


class TapTempo:
    """Tempo and phase from taps (a T key or a Tap button), like a console.

    * Two or more taps less than TAP_RESET_SEC apart set the tempo (median of
      the recent intervals, fumbled taps dropped) and put a beat on the last
      tap.
    * A single tap after a pause keeps the tempo and only moves the beat onto
      that tap (re-sync on the downbeat).
    * ``set_bpm`` types a tempo in; ``clear`` hands timing back to the
      detector.
    """

    def __init__(self) -> None:
        self.period: float | None = None
        self.anchor: float | None = None
        self._taps: list[float] = []

    @property
    def active(self) -> bool:
        return self.period is not None and self.anchor is not None

    @property
    def bpm(self) -> float | None:
        return None if self.period is None else 60.0 / self.period

    def tap(self, t: float) -> None:
        if self._taps and t - self._taps[-1] > TAP_RESET_SEC:
            self._taps = []
        if self._taps and t <= self._taps[-1]:
            return
        self._taps.append(t)
        self._taps = self._taps[-TAP_KEEP:]
        if len(self._taps) >= 2:
            intervals = [b - a for a, b in zip(self._taps, self._taps[1:])]
            ordered = sorted(intervals)
            median = ordered[len(ordered) // 2]
            good = [i for i in intervals if abs(i - median) < TAP_OUTLIER * median]
            period = sum(good) / len(good) if good else median
            if 60.0 / TAP_MAX_BPM <= period <= 60.0 / TAP_MIN_BPM:
                self.period = period
        if self.period is not None:
            self.anchor = t

    def set_bpm(self, bpm: float, now: float) -> bool:
        if not (TAP_MIN_BPM <= bpm <= TAP_MAX_BPM):
            return False
        self.period = 60.0 / bpm
        if self.anchor is None:
            self.anchor = now
        return True

    def clear(self) -> None:
        self.period = None
        self.anchor = None
        self._taps = []

    def next_beat(self, now: float) -> float | None:
        """First grid beat at or after ``now``."""
        if not self.active:
            return None
        k = math.ceil((now - self.anchor) / self.period - 1e-9)
        return self.anchor + k * self.period
