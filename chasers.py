"""Built-in Chasers: a list of steps played one after another, on the beat.

A chaser works on every output (QLC+, Art-Net, sACN, USB). Its values are
laid over the show frame in `dmx_loop` just before the Desk layer, so a desk
fader (or a recalled Look) still wins a channel, and the Grand Master, Flash
and All White still act on top.

Steps are plain channel snapshots, like Looks:

    {"name": "Red chase", "beats": 1, "fade": 0, "order": "loop",
     "sync": "music", "bpm": 120,
     "steps": [{"label": "Back 1", "channels": {"37": 255, "38": 0}}, ...]}

Channel keys are global DMX channels, (universe - 1) * 512 + channel. A
channel used by any step but missing from another step is 0 in that step.

The quick maker (`make_steps`) builds the steps from a pattern, a list of
lights and a few colours, so a chase takes three clicks instead of one Look
per step.

Timing: one step lasts ``beats`` beats. With ``sync`` "music" the beats come
from the app's beat clock (tap tempo when set, else the locked music clock),
and the chaser falls back to its own ``bpm`` while there is no clock. With
``sync`` "bpm" it always runs at ``bpm``. ``fade`` is the share (0-100 %) of
each step spent crossfading from the previous step.
"""

from __future__ import annotations

import math
import random
from typing import Any

import beatwave
import fixture_profiles
import looks

MAX_CHASERS = 50
MAX_STEPS = 256
MAX_NAME = looks.MAX_NAME
MAX_CHANNEL = looks.MAX_CHANNEL
BEAT_CHOICES = (0.25, 0.5, 1.0, 2.0, 4.0, 8.0, 16.0)
ORDERS = ("loop", "bounce", "random", "once")
SYNCS = ("music", "bpm")
PATTERNS = ("chase", "fill", "alternate", "split", "random", "colours", "rotate")
DIRECTIONS = ("ltr", "rtl", "out", "in")
SETTING_KEYS = ("name", "beats", "fade", "order", "sync", "bpm", "wave", "wave_ms")
MIN_BPM = 20.0
MAX_BPM = 300.0
DEFAULT_BPM = 120.0
# How hard a running chaser is pulled onto the music beat each frame (share
# of the phase error), so steps land on the beat without jumping.
PHASE_PULL = 0.15


def clean_name(value: Any) -> str:
    return looks.clean_name(value)


def clamp_beats(value: Any, default: float = 1.0) -> float:
    """Nearest allowed step length in beats."""
    try:
        beats = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(beats) or beats <= 0:
        return default
    return min(BEAT_CHOICES, key=lambda choice: abs(math.log(choice / beats)))


def clamp_fade(value: Any, default: int = 0) -> int:
    try:
        fade = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(fade):
        return default
    return int(max(0, min(100, round(fade))))


def clamp_bpm(value: Any, default: float = DEFAULT_BPM) -> float:
    try:
        bpm = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(bpm):
        return default
    return round(max(MIN_BPM, min(MAX_BPM, bpm)), 1)


def pick(value: Any, choices: tuple[str, ...], default: str) -> str:
    text = str(value or "").lower()
    return text if text in choices else default


def normalize_step(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    channels = looks.normalize_channels(raw.get("channels"))
    if not channels:
        return None
    return {"label": " ".join(str(raw.get("label") or "").split())[:MAX_NAME], "channels": channels}


def normalize_settings(raw: Any, base: dict[str, Any] | None = None) -> dict[str, Any]:
    """Timing settings from a message or file, missing keys from ``base``."""
    raw = raw if isinstance(raw, dict) else {}
    base = base or {}
    return {
        "beats": clamp_beats(raw.get("beats", base.get("beats", 1.0))),
        "fade": clamp_fade(raw.get("fade", base.get("fade", 0))),
        "order": pick(raw.get("order", base.get("order")), ORDERS, "loop"),
        "sync": pick(raw.get("sync", base.get("sync")), SYNCS, "music"),
        "bpm": clamp_bpm(raw.get("bpm", base.get("bpm", DEFAULT_BPM))),
        # Beat wave: each step change ripples across the lights (beatwave.py).
        "wave": beatwave.clean_mode(raw.get("wave", base.get("wave", "off"))),
        "wave_ms": beatwave.clamp_ms(raw.get("wave_ms", base.get("wave_ms", beatwave.DEFAULT_MS))),
    }


def normalize_chaser(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = clean_name(raw.get("name"))
    if not name:
        return None
    raw_steps = raw.get("steps") if isinstance(raw.get("steps"), list) else []
    steps = [step for step in map(normalize_step, raw_steps[:MAX_STEPS]) if step]
    return {"name": name, **normalize_settings(raw), "steps": steps}


def normalize_chasers(raw: Any) -> list[dict[str, Any]]:
    """Valid chasers in order, first one wins on a duplicate name."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        chaser = normalize_chaser(item)
        if chaser is None or chaser["name"].lower() in seen:
            continue
        seen.add(chaser["name"].lower())
        out.append(chaser)
        if len(out) >= MAX_CHASERS:
            break
    return out


def to_json(chasers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Disk form: channel keys as text, sorted."""
    return [
        {
            **{key: chaser[key] for key in SETTING_KEYS},
            "steps": [
                {
                    "label": step["label"],
                    "channels": {str(ch): step["channels"][ch] for ch in sorted(step["channels"])},
                }
                for step in chaser["steps"]
            ],
        }
        for chaser in chasers
    ]


def payload(chasers: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """UI form: settings and step labels, no channel values."""
    return [
        {
            **{key: chaser[key] for key in SETTING_KEYS},
            "steps": [
                {"label": step["label"], "count": len(step["channels"])} for step in chaser["steps"]
            ],
        }
        for chaser in chasers
    ]


def find(chasers: list[dict[str, Any]], name: Any) -> dict[str, Any] | None:
    wanted = clean_name(name).lower()
    for chaser in chasers:
        if chaser["name"].lower() == wanted:
            return chaser
    return None


def unique_name(chasers: list[dict[str, Any]], wanted: str) -> str:
    """``wanted``, or ``wanted 2``, ``wanted 3``... if it is taken."""
    base = clean_name(wanted) or "Chaser"
    if find(chasers, base) is None:
        return base
    for n in range(2, 1000):
        name = clean_name(f"{base[: MAX_NAME - 4]} {n}")
        if find(chasers, name) is None:
            return name
    return base


# ---------------------------------------------------------------------------
# Quick maker: steps from a pattern, lights and colours
# ---------------------------------------------------------------------------

def parse_colour(value: Any) -> tuple[int, int, int] | None:
    """'#ff8000' / 'ff8000' / [255, 128, 0] -> (255, 128, 0)."""
    if isinstance(value, (list, tuple)) and len(value) == 3:
        try:
            return tuple(max(0, min(255, int(v))) for v in value)  # type: ignore[return-value]
        except (TypeError, ValueError):
            return None
    text = str(value or "").strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if len(text) != 6:
        return None
    try:
        return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))
    except ValueError:
        return None


def fixture_state(fx: dict[str, Any], colour: tuple[int, int, int] | None) -> dict[int, int]:
    """Channels for one light: on in ``colour``, or off when it is None.

    Lights with a dimmer get it full on; RGB lights get the colour (white
    also lights a W channel); a light with only a dimmer (halogen, beam with
    a colour wheel) shows the colour's brightness. Held channels of an R20
    fixture (shutter open, lamp) ride along so the light can show at all.
    Pan/tilt are never touched.
    """
    profile = fixture_profiles.get(fx.get("mode"))
    roles = profile.roles
    base = fixture_profiles.base_channel(fx)
    out: dict[int, int] = {base + offset: value for offset, value in profile.defaults}
    r, g, b = colour or (0, 0, 0)
    has_rgb = profile.has_color
    if "dimmer" in roles:
        if colour is None:
            level = 0
        elif has_rgb:
            level = 255
        else:
            level = max(r, g, b)
        out[base + roles["dimmer"]] = level
    if has_rgb:
        for role, value in (("r", r), ("g", g), ("b", b)):
            if role in roles:
                out[base + roles[role]] = value
    if "w" in roles:
        white = colour is not None and min(r, g, b) >= 250
        out[base + roles["w"]] = 255 if white else 0
    return {ch: v for ch, v in out.items() if 1 <= ch <= MAX_CHANNEL}


def order_slots(fixtures: list[dict[str, Any]], direction: str) -> list[list[dict[str, Any]]]:
    """Lights in chase order, as slots (lights in one slot move together).

    Left to right is stage x across the whole rig (lights at the same x
    on different bars move together). Centre out / outside in pair the
    lights mirrored around the middle.
    """
    ordered = sorted(fixtures, key=lambda fx: (round(float(fx.get("x", 0.5)), 3), str(fx.get("truss_id", ""))))
    slots: list[list[dict[str, Any]]] = []
    for fx in ordered:
        x = round(float(fx.get("x", 0.5)), 3)
        if slots and abs(round(float(slots[-1][0].get("x", 0.5)), 3) - x) < 0.004:
            slots[-1].append(fx)
        else:
            slots.append([fx])
    if direction == "rtl":
        slots.reverse()
    elif direction in ("out", "in"):
        pairs: list[list[dict[str, Any]]] = []
        i, j = 0, len(slots) - 1
        while i <= j:
            pairs.append(slots[i] + (slots[j] if j != i else []))
            i += 1
            j -= 1
        # pairs[0] is the outermost pair.
        slots = pairs if direction == "in" else list(reversed(pairs))
    return slots


def make_steps(
    fixtures: list[dict[str, Any]],
    pattern: str,
    colours: list[tuple[int, int, int]],
    direction: str = "ltr",
    seed: int = 1,
) -> list[dict[str, Any]]:
    """Chaser steps for a quick pattern. Every step sets every chosen light."""
    if not fixtures:
        return []
    colours = colours or [(255, 255, 255)]
    slots = order_slots(fixtures, direction)
    n = len(slots)
    off = [None] * n

    def step(label: str, slot_colours: list[tuple[int, int, int] | None]) -> dict[str, Any]:
        channels: dict[int, int] = {}
        for slot, colour in zip(slots, slot_colours):
            for fx in slot:
                channels.update(fixture_state(fx, colour))
        return {"label": label[:MAX_NAME], "channels": channels}

    steps: list[dict[str, Any]] = []
    if pattern == "fill":
        for colour in colours:
            for k in range(n):
                steps.append(step(f"{k + 1} on", [colour if i <= k else None for i in range(n)]))
            steps.append(step("All off", off))
    elif pattern == "alternate":
        for colour in colours:
            steps.append(step("Odd", [colour if i % 2 == 0 else None for i in range(n)]))
            steps.append(step("Even", [colour if i % 2 == 1 else None for i in range(n)]))
    elif pattern == "split":
        half = (n + 1) // 2
        for colour in colours:
            steps.append(step("First half", [colour if i < half else None for i in range(n)]))
            steps.append(step("Second half", [colour if i >= half else None for i in range(n)]))
    elif pattern == "random":
        rng = random.Random(seed)
        last = -1
        for colour in colours:
            for _ in range(max(n, 8)):
                choices = [i for i in range(n) if i != last] or [0]
                k = rng.choice(choices)
                last = k
                steps.append(step(f"Random {k + 1}", [colour if i == k else None for i in range(n)]))
    elif pattern == "colours":
        for c, colour in enumerate(colours):
            steps.append(step(f"Colour {c + 1}", [colour] * n))
    elif pattern == "rotate":
        m = len(colours)
        for s in range(max(m, 2) if m > 1 else 1):
            steps.append(step(f"Shift {s + 1}", [colours[(i + s) % m] for i in range(n)]))
    else:  # chase: one slot lit at a time
        for colour in colours:
            for k in range(n):
                names = "+".join(str(fx.get("label", "")) for fx in slots[k])
                steps.append(step(names or f"Light {k + 1}", [colour if i == k else None for i in range(n)]))
    return steps[:MAX_STEPS]


# ---------------------------------------------------------------------------
# Player
# ---------------------------------------------------------------------------

def sequence_index(k: int, n: int, order: str, seed: int) -> int:
    """Step played as the k-th step (k >= 0) of a run."""
    if n <= 1:
        return 0
    if order == "once":
        return min(k, n - 1)
    if order == "bounce":
        m = k % (2 * n - 2)
        return m if m < n else 2 * n - 2 - m
    if order == "random":
        if n == 2:
            return k % 2
        # A fresh shuffle every lap (each step once per lap); a lap never
        # starts with the step the last lap ended on.
        lap, i = divmod(k, n)
        return _random_lap(lap, n, seed)[i]
    return k % n


def _random_lap(lap: int, n: int, seed: int) -> list[int]:
    perm = list(range(n))
    random.Random(seed * 1_000_003 + lap).shuffle(perm)
    if lap > 0:
        prev = list(range(n))
        random.Random(seed * 1_000_003 + lap - 1).shuffle(prev)
        # Fixing a lap only ever swaps its first two steps, so prev's last is final.
        if perm[0] == prev[-1]:
            perm[0], perm[1] = perm[1], perm[0]
    return perm


class ChaserPlayer:
    """Plays one chaser at a time; ``frame`` gives its channels for now."""

    def __init__(self) -> None:
        self.chaser: dict[str, Any] | None = None
        self.pos = 0.0  # steps since start (float)
        self._last: float | None = None
        self._from: dict[int, int] = {}
        self._seed = 1
        self.source = "bpm"  # what drives the speed this frame: music / tap / bpm
        self.bpm = DEFAULT_BPM
        self.index = 0
        self.lit: set[int] = set()  # channels written last frame
        # Beat wave: {channel: 0-1 place on the wave}; the app fills it from
        # where each light hangs (channels not in it change first).
        self.wave_map: dict[int, float] = {}
        self._step_sec = 0.5

    @property
    def name(self) -> str | None:
        return self.chaser["name"] if self.chaser else None

    def go(self, chaser: dict[str, Any], output: dict[int, int], now: float) -> None:
        """Start from step 1. The first step fades from what is on the output."""
        self.chaser = chaser
        self.pos = 0.0
        self._last = None
        channels = self.channels()
        self._from = {ch: int(output.get(ch, 0)) for ch in channels}
        self._seed = random.randrange(1, 1_000_000)
        self.index = 0

    def stop(self) -> None:
        self.chaser = None
        self._from = {}
        self._last = None

    def channels(self) -> set[int]:
        out: set[int] = set()
        for step in (self.chaser or {}).get("steps", []):
            out.update(step["channels"])
        return out

    def _advance(self, now: float, clock: tuple | None, offset: float, tapped: bool) -> None:
        chaser = self.chaser or {}
        beats = chaser.get("beats", 1.0)
        use_clock = chaser.get("sync") == "music" and clock is not None
        period = clock[1] if use_clock else 60.0 / chaser.get("bpm", DEFAULT_BPM)
        period = max(0.05, float(period))
        self._step_sec = period * beats
        self.source = ("tap" if tapped else "music") if use_clock else "bpm"
        self.bpm = round(60.0 / period, 1)
        if self._last is None:
            self._last = now
            if use_clock:
                # Start on the beat that just passed, so step 2 lands on the next one.
                beat = (now - offset - clock[0]) / period
                self.pos = (beat - math.floor(beat)) / beats
                if self.pos >= 1.0:
                    self.pos = math.fmod(self.pos, 1.0)
            return
        dt = max(0.0, min(2.0, now - self._last))
        self._last = now
        self.pos += dt / (period * beats)
        if use_clock:
            # Pull the step grid onto the beat grid (phase only, never a jump).
            beat = (now - offset - clock[0]) / period
            mine = self.pos * beats
            err = beat - mine
            err -= round(err)  # phase error in beats, -0.5..0.5
            self.pos += PHASE_PULL * err / beats

    def frame(self, now: float, clock: tuple | None = None, offset: float = 0.0, tapped: bool = False) -> dict[int, int]:
        """Channel values this frame (empty when stopped or empty)."""
        chaser = self.chaser
        if not chaser or not chaser["steps"]:
            return {}
        self._advance(now, clock, offset, tapped)
        n = len(chaser["steps"])
        order = chaser.get("order", "loop")
        self.index = sequence_index(max(0, int(math.floor(self.pos))), n, order, self._seed)
        union = self.channels()
        wave_ms = chaser.get("wave_ms", 0) if chaser.get("wave", "off") != "off" else 0
        if not wave_ms or not self.wave_map:
            return self._values_at(self.pos, union)
        # Each light plays the chase a little later along the wave.
        shift = wave_ms / 1000.0 / max(1e-3, self._step_sec)
        groups: dict[float, list[int]] = {}
        for ch in union:
            groups.setdefault(self.wave_map.get(ch, 0.0), []).append(ch)
        values: dict[int, int] = {}
        for place, chans in groups.items():
            values.update(self._values_at(self.pos - place * shift, chans))
        return values

    def _values_at(self, pos: float, chans: Any) -> dict[int, int]:
        """Values of ``chans`` at a point of the run (in steps)."""
        chaser = self.chaser or {}
        steps = chaser["steps"]
        n = len(steps)
        if pos < 0:
            # The wave has not reached these lights yet.
            return {ch: self._from.get(ch, 0) for ch in chans}
        k = int(math.floor(pos))
        t = pos - k
        order = chaser.get("order", "loop")
        current = steps[sequence_index(k, n, order, self._seed)]["channels"]
        values = {ch: current.get(ch, 0) for ch in chans}
        fade = chaser.get("fade", 0) / 100.0
        if order == "once" and k >= n:
            return values
        if fade > 0 and t < fade:
            if k == 0:
                prev = self._from
            else:
                prev = steps[sequence_index(k - 1, n, order, self._seed)]["channels"]
            mix = t / fade
            values = {
                ch: int(round(prev.get(ch, 0) + (v - prev.get(ch, 0)) * mix)) for ch, v in values.items()
            }
        return values

    def status(self) -> dict[str, Any] | None:
        if not self.chaser:
            return None
        return {
            "name": self.chaser["name"],
            "step": self.index,
            "steps": len(self.chaser["steps"]),
            "source": self.source,
            "bpm": self.bpm,
        }
