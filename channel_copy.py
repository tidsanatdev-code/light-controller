"""Channel Copy: make one DMX channel follow another.

A copy {"from": 8, "to": 7} sends whatever ends up on channel 8 (engine,
nodes, Aim, desk fader, All White) to channel 7 as well. Channels are global
numbers (universe 1 = 1-512, universe 2 = 513-1024, ...).

Stored in config as a top-level list ``channel_copies``. The copy runs after
every other writer in the DMX frame, so the target always matches the source;
only protected channels (Settings) still win over it.
"""

from __future__ import annotations

from typing import Any, Iterable

MAX_COPIES = 64
MAX_CHANNEL = 2048


def _channel(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    if isinstance(value, float) and value != number:
        return None
    if 1 <= number <= MAX_CHANNEL:
        return number
    return None


def coerce_copy(raw: Any) -> tuple[dict[str, int] | None, str | None]:
    """One entry -> {"from", "to"} or (None, reason)."""
    if not isinstance(raw, dict):
        return None, "each copy must be an object"
    source = _channel(raw.get("from"))
    target = _channel(raw.get("to"))
    if source is None:
        return None, f"'from' must be a channel 1-{MAX_CHANNEL}"
    if target is None:
        return None, f"'to' must be a channel 1-{MAX_CHANNEL}"
    if source == target:
        return None, "a channel cannot copy itself"
    return {"from": source, "to": target}, None


def _makes_loop(sources: dict[int, int], source: int, target: int) -> bool:
    """True when adding target<-source would close a loop."""
    seen = {target}
    current = source
    while current in sources:
        if current in seen:
            return True
        seen.add(current)
        current = sources[current]
    return current in seen


def _add(sources: dict[int, int], entry: dict[str, int]) -> str | None:
    target, source = entry["to"], entry["from"]
    if target in sources:
        return f"channel {target} already copies channel {sources[target]}"
    if _makes_loop(sources, source, target):
        return f"copying {source} to {target} would make a loop"
    sources[target] = source
    return None


def validate(raw: Any) -> tuple[list[dict[str, int]] | None, str | None]:
    """Strict check for a list sent by the UI; any bad entry rejects it all."""
    if not isinstance(raw, list):
        return None, "copies must be a list"
    if len(raw) > MAX_COPIES:
        return None, f"at most {MAX_COPIES} copies are allowed"
    sources: dict[int, int] = {}
    result: list[dict[str, int]] = []
    for raw_entry in raw:
        entry, reason = coerce_copy(raw_entry)
        if entry is None:
            return None, reason
        reason = _add(sources, entry)
        if reason is not None:
            return None, reason
        result.append(entry)
    return result, None


def normalize(raw: Any) -> list[dict[str, int]]:
    """Lenient load from config: bad entries are dropped with a log line."""
    if not isinstance(raw, list):
        return []
    sources: dict[int, int] = {}
    result: list[dict[str, int]] = []
    for raw_entry in raw[:MAX_COPIES]:
        entry, reason = coerce_copy(raw_entry)
        if entry is not None:
            reason = _add(sources, entry)
        if reason is not None:
            print(f"[Output] Dropping channel copy: {reason}")
            continue
        result.append(entry)  # type: ignore[arg-type]
    return result


def source_map(copies: Iterable[dict[str, int]]) -> dict[int, int]:
    """{target: source} for valid (already normalized) copies."""
    return {int(c["to"]): int(c["from"]) for c in copies}


def apply(
    updates: list[tuple[int, int]],
    sources: dict[int, int],
    last_values: dict[int, int],
) -> list[tuple[int, int]]:
    """Write each copy target with its source's value for this frame.

    The source value is the one in this frame, else the last value sent on
    that channel (a channel nobody writes this frame keeps its level), else 0.
    Chains (6 <- 7 <- 8) resolve to the first channel that is not a copy.
    """
    if not sources:
        return updates
    values = dict(updates)

    def resolve(channel: int) -> int:
        hops = 0
        while channel in sources and hops <= len(sources):
            channel = sources[channel]
            hops += 1
        if channel in values:
            return int(values[channel])
        return int(last_values.get(channel, 0))

    for target in sources:
        values[target] = resolve(target)
    return list(values.items())


def release_frame(
    old: dict[int, int],
    new: dict[int, int],
    manual: dict[int, int],
) -> list[tuple[int, int]]:
    """Targets that stopped copying go back to their desk value, else 0.

    Anything else that drives the channel takes it back on the next frame.
    """
    return [
        (target, int(manual.get(target, 0)))
        for target in sorted(old)
        if target not in new
    ]
