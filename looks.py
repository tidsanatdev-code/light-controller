"""Built-in Looks: saved channel snapshots recalled with a timed fade.

A Look works on every output (QLC+, Art-Net, sACN, USB) because it plays
through the Desk layer: recalling one fades the desk overrides
(`RigState.manual_channels`) to the stored values. Channels that were
overridden before but are not in the Look are released when the fade ends,
so the show (audio engine, nodes) drives them again.

Looks are stored as a list in `config/looks.json`:

    [{"name": "Warm wash", "fade_ms": 1000, "channels": {"37": 255, "41": 180}}]

Channel keys are global DMX channels, (universe - 1) * 512 + channel.
"""

from __future__ import annotations

from typing import Any

MAX_LOOKS = 99
MAX_NAME = 40
MAX_FADE_MS = 60_000
DEFAULT_FADE_MS = 1000
MAX_CHANNEL = 4 * 512


def clean_name(value: Any) -> str:
    return " ".join(str(value or "").split())[:MAX_NAME]


def clamp_fade_ms(value: Any, default: int = DEFAULT_FADE_MS) -> int:
    try:
        fade = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(0, min(MAX_FADE_MS, fade))


def normalize_channels(raw: Any) -> dict[int, int]:
    """{global channel: 0-255}; bad keys and values are dropped."""
    out: dict[int, int] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        try:
            channel = int(key)
            level = int(round(float(value)))
        except (TypeError, ValueError):
            continue
        if 1 <= channel <= MAX_CHANNEL:
            out[channel] = max(0, min(255, level))
    return out


def normalize_look(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    name = clean_name(raw.get("name"))
    if not name:
        return None
    return {
        "name": name,
        "fade_ms": clamp_fade_ms(raw.get("fade_ms")),
        "channels": normalize_channels(raw.get("channels")),
    }


def normalize_looks(raw: Any) -> list[dict[str, Any]]:
    """Valid Looks in order, first one wins on a duplicate name."""
    looks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw if isinstance(raw, list) else []:
        look = normalize_look(item)
        if look is None or look["name"].lower() in seen:
            continue
        seen.add(look["name"].lower())
        looks.append(look)
        if len(looks) >= MAX_LOOKS:
            break
    return looks


def to_json(looks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Disk/UI form: channel keys as text, sorted."""
    return [
        {
            "name": look["name"],
            "fade_ms": look["fade_ms"],
            "channels": {str(ch): look["channels"][ch] for ch in sorted(look["channels"])},
        }
        for look in looks
    ]


def find(looks: list[dict[str, Any]], name: Any) -> dict[str, Any] | None:
    wanted = clean_name(name).lower()
    for look in looks:
        if look["name"].lower() == wanted:
            return look
    return None


def capture(
    source: str,
    manual: dict[int, int],
    output: dict[int, int],
    patched: set[int],
) -> dict[int, int]:
    """Channel values for a new Look.

    "desk": only the current desk overrides. "output": what the rig shows
    right now (every patched fixture channel, plus any desk override), which
    freezes an audio-driven moment into a static Look.
    """
    if source == "desk":
        return dict(manual)
    values = {ch: int(output.get(ch, 0)) for ch in patched}
    values.update(manual)
    return values


class LookPlayer:
    """Fades the desk layer from where it is to a Look's values."""

    def __init__(self) -> None:
        self.name: str | None = None  # last Look recalled (stays after the fade)
        self._start: dict[int, int] = {}
        self._target: dict[int, int] = {}
        self._release: set[int] = set()
        self._t0 = 0.0
        self._duration = 0.0
        self.fading = False

    def go(
        self,
        look: dict[str, Any],
        manual: dict[int, int],
        output: dict[int, int],
        now: float,
        fade_ms: int | None = None,
    ) -> None:
        """Start a fade. A channel starts from its desk value, else from what
        is on the output now, so nothing jumps."""
        target = dict(look["channels"])
        self._start = {ch: int(manual.get(ch, output.get(ch, 0))) for ch in target}
        self._target = target
        self._release = set(manual) - set(target)
        self._t0 = now
        fade = look["fade_ms"] if fade_ms is None else clamp_fade_ms(fade_ms)
        self._duration = fade / 1000.0
        self.name = look["name"]
        self.fading = True

    def progress(self, now: float) -> float:
        if not self.fading:
            return 1.0
        if self._duration <= 0:
            return 1.0
        return max(0.0, min(1.0, (now - self._t0) / self._duration))

    def step(self, now: float) -> tuple[dict[int, int], set[int]]:
        """Desk values to set this frame, and channels to release (once, at the end)."""
        if not self.fading:
            return {}, set()
        t = self.progress(now)
        values = {
            ch: int(round(self._start[ch] + (target - self._start[ch]) * t))
            for ch, target in self._target.items()
        }
        release: set[int] = set()
        if t >= 1.0:
            release = self._release
            self.fading = False
            self._start, self._target, self._release = {}, {}, set()
        return values, release

    def touch(self, channels: list[int] | set[int]) -> None:
        """The desk moved these channels: the fade stops driving them."""
        for ch in channels:
            self._start.pop(ch, None)
            self._target.pop(ch, None)
            self._release.discard(ch)

    def cancel(self, forget: bool = True) -> None:
        self.fading = False
        self._start, self._target, self._release = {}, {}, set()
        if forget:
            self.name = None

    def status(self, now: float) -> dict[str, Any] | None:
        if self.name is None:
            return None
        return {"name": self.name, "progress": round(self.progress(now), 3), "fading": self.fading}
