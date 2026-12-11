"""Pure Aim math: plan-view geometry, pan/tilt bytes, smoothing and state.

No I/O and no imports from ``app`` or ``nodegraph``.  Everything here is
deterministic so it can be unit-tested without a server or real heads.
"""

from __future__ import annotations

import math
from typing import Any

AIM_MODES = ("off", "click", "follow")

DEFAULT_CONFIG: dict[str, Any] = {
    "stage_width_m": 8.0,
    "stage_depth_m": 6.0,
    "truss_height_m": 4.5,
    "glide_sec": 0.25,
    "max_speed_deg_s": 300.0,
    "release_sec": 1.0,
    "follow_hold": True,
}

DEFAULT_CALIBRATION: dict[str, Any] = {
    "pan_center_byte": 128.0,
    "pan_total_deg": 540.0,
    "tilt_down_byte": 230.0,
    "tilt_total_deg": 270.0,
    "invert_pan": False,
    "invert_tilt": False,
    "plan_u": None,
    "plan_v": None,
}


def _finite(value: Any, default: float) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _flag(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and math.isfinite(value):
        return bool(value)
    return default


def normalize_config(raw: Any) -> dict[str, Any]:
    """Return a complete, clamped aim config section."""
    source = raw if isinstance(raw, dict) else {}
    return {
        "stage_width_m": _clamp(_finite(source.get("stage_width_m"), 8.0), 0.5, 100.0),
        "stage_depth_m": _clamp(_finite(source.get("stage_depth_m"), 6.0), 0.5, 100.0),
        "truss_height_m": _clamp(_finite(source.get("truss_height_m"), 4.5), 0.5, 30.0),
        "glide_sec": _clamp(_finite(source.get("glide_sec"), 0.25), 0.05, 1.0),
        "max_speed_deg_s": _clamp(_finite(source.get("max_speed_deg_s"), 300.0), 30.0, 720.0),
        "release_sec": _clamp(_finite(source.get("release_sec"), 1.0), 0.0, 10.0),
        "follow_hold": _flag(source.get("follow_hold"), True),
    }


def normalize_calibration(raw: Any) -> dict[str, Any]:
    """Return a complete per-fixture calibration dict.

    Only known keys are kept, so unknown config data cannot leak into the
    fixture list.  ``plan_u`` / ``plan_v`` stay ``None`` unless supplied.
    """
    source = raw if isinstance(raw, dict) else {}
    plan_u = source.get("plan_u")
    plan_v = source.get("plan_v")
    return {
        "pan_center_byte": _clamp(_finite(source.get("pan_center_byte"), 128.0), 0.0, 255.0),
        "pan_total_deg": _clamp(_finite(source.get("pan_total_deg"), 540.0), 1.0, 3600.0),
        "tilt_down_byte": _clamp(_finite(source.get("tilt_down_byte"), 230.0), 0.0, 255.0),
        "tilt_total_deg": _clamp(_finite(source.get("tilt_total_deg"), 270.0), 1.0, 3600.0),
        "invert_pan": _flag(source.get("invert_pan"), False),
        "invert_tilt": _flag(source.get("invert_tilt"), False),
        "plan_u": None if plan_u is None else _clamp(_finite(plan_u, 0.5), 0.0, 1.0),
        "plan_v": None if plan_v is None else _clamp(_finite(plan_v, 0.5), 0.0, 1.0),
    }


def plan_position(
    fixture: dict[str, Any],
    trusses: list[dict[str, Any]] | None,
    cfg: dict[str, Any] | None = None,
) -> tuple[float, float]:
    """Plan-view (u, v) of a fixture; v grows toward the audience."""
    cal = normalize_calibration(fixture.get("aim"))
    if cal["plan_u"] is not None:
        u = cal["plan_u"]
    else:
        u = _clamp(_finite(fixture.get("x"), 0.5), 0.0, 1.0)

    if cal["plan_v"] is not None:
        v = cal["plan_v"]
    else:
        v = 0.15
        truss_id = fixture.get("truss_id")
        for truss in trusses or []:
            if not isinstance(truss, dict) or truss.get("id") != truss_id:
                continue
            truss_y = _clamp(_finite(truss.get("y"), 0.12), 0.0, 0.62)
            v = 0.10 + 0.40 * (truss_y / 0.62)
            break
    return _clamp(u, 0.0, 1.0), _clamp(v, 0.0, 1.0)


def aim_bytes(
    head_pos: tuple[float, float],
    target_uv: tuple[float, float],
    cal: dict[str, Any] | None,
    cfg: dict[str, Any] | None,
) -> tuple[float, float]:
    """Convert a plan-view head/target pair to unrounded pan/tilt bytes."""
    active_cfg = normalize_config(cfg)
    active_cal = normalize_calibration(cal)

    width = active_cfg["stage_width_m"]
    depth = active_cfg["stage_depth_m"]
    height = active_cfg["truss_height_m"]

    head_u, head_v = head_pos
    target_u, target_v = target_uv
    hx = (head_u - 0.5) * width
    hz = head_v * depth
    tx = (target_u - 0.5) * width
    tz = target_v * depth

    dx = tx - hx
    dz = tz - hz
    pan_deg = math.degrees(math.atan2(dx, dz))
    distance = math.hypot(dx, dz)
    tilt_from_down_deg = math.degrees(math.atan2(distance, height))

    pan_sign = -1.0 if active_cal["invert_pan"] else 1.0
    tilt_sign = -1.0 if active_cal["invert_tilt"] else 1.0

    pan_byte = (
        active_cal["pan_center_byte"]
        + pan_sign * pan_deg / (active_cal["pan_total_deg"] / 255.0)
    )
    tilt_byte = (
        active_cal["tilt_down_byte"]
        - tilt_sign * tilt_from_down_deg / (active_cal["tilt_total_deg"] / 255.0)
    )
    return _clamp(pan_byte, 0.0, 255.0), _clamp(tilt_byte, 0.0, 255.0)


class AimSmoother:
    """Per-head exponential glide with a hard angular speed cap."""

    def __init__(self, pan: float | None = None, tilt: float | None = None) -> None:
        self.pan = pan
        self.tilt = tilt

    def reset(self, pan: float | None = None, tilt: float | None = None) -> None:
        self.pan = pan
        self.tilt = tilt

    def step(
        self,
        target_pan: float,
        target_tilt: float,
        dt: float,
        glide_sec: float,
        max_speed_deg_s: float,
        cal: dict[str, Any] | None,
    ) -> tuple[float, float]:
        active_cal = normalize_calibration(cal)
        target_pan = _clamp(float(target_pan), 0.0, 255.0)
        target_tilt = _clamp(float(target_tilt), 0.0, 255.0)

        if self.pan is None or self.tilt is None:
            self.pan, self.tilt = target_pan, target_tilt
            return self.pan, self.tilt

        dt = _finite(dt, 0.0)
        if dt <= 0.0:
            return self.pan, self.tilt

        tau = max(0.001, _finite(glide_sec, 0.25))
        alpha = 1.0 - math.exp(-dt / tau)
        next_pan = self.pan + (target_pan - self.pan) * alpha
        next_tilt = self.tilt + (target_tilt - self.tilt) * alpha

        # Convert the byte delta to degrees so the cap is a real head speed.
        pan_deg_per_byte = active_cal["pan_total_deg"] / 255.0
        tilt_deg_per_byte = active_cal["tilt_total_deg"] / 255.0
        delta_pan_deg = (next_pan - self.pan) * pan_deg_per_byte
        delta_tilt_deg = (next_tilt - self.tilt) * tilt_deg_per_byte
        speed_deg = math.hypot(delta_pan_deg, delta_tilt_deg)
        max_step_deg = max(0.0, _finite(max_speed_deg_s, 300.0)) * dt
        if speed_deg > max_step_deg > 0.0:
            scale = max_step_deg / speed_deg
            delta_pan_deg *= scale
            delta_tilt_deg *= scale
            next_pan = self.pan + delta_pan_deg / pan_deg_per_byte
            next_tilt = self.tilt + delta_tilt_deg / tilt_deg_per_byte

        self.pan = _clamp(next_pan, 0.0, 255.0)
        self.tilt = _clamp(next_tilt, 0.0, 255.0)
        return self.pan, self.tilt


class AimState:
    """Mode + target.  ``release`` is the remaining Aim weight, 1 -> 0."""

    def __init__(self) -> None:
        self.mode = "off"
        self.u = 0.5
        self.v = 0.5
        self.release = 0.0

    def set(self, mode: Any, u: Any = None, v: Any = None) -> bool:
        """Apply a validated set_aim request.  Bad input changes nothing."""
        if not isinstance(mode, str) or mode not in AIM_MODES:
            return False
        if mode == "off":
            if self.mode != "off":
                # Keep last target and blend back to the engine over release_sec.
                self.release = 1.0
            self.mode = "off"
            return True

        # Reject strings/bools/arrays: JSON numbers arrive as int or float.
        if not isinstance(u, (int, float)) or isinstance(u, bool):
            return False
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            return False
        next_u = float(u)
        next_v = float(v)
        if not math.isfinite(next_u) or not math.isfinite(next_v):
            return False

        if self.mode == "off":
            self.release = 1.0
        self.mode = mode
        self.u = _clamp(next_u, 0.0, 1.0)
        self.v = _clamp(next_v, 0.0, 1.0)
        return True

    def advance(self, dt: float, release_sec: float) -> None:
        if self.mode != "off":
            self.release = 1.0
            return
        if self.release <= 0.0:
            return
        dt = max(0.0, _finite(dt, 0.0))
        release_sec = max(0.0, _finite(release_sec, 1.0))
        if release_sec <= 0.0:
            self.release = 0.0
            return
        self.release = max(0.0, self.release - dt / release_sec)

    def snapshot(self) -> dict[str, Any]:
        return {"mode": self.mode, "u": self.u, "v": self.v}


class AimLayer:
    """Overlay aim pan/tilt on an engine frame; manual/blackout stay outside."""

    def __init__(self) -> None:
        self._smoothers: dict[str, AimSmoother] = {}

    def reset(self) -> None:
        self._smoothers.clear()

    def apply(
        self,
        updates: list[tuple[int, int]],
        aim_state: AimState,
        fixtures: list[dict[str, Any]],
        trusses: list[dict[str, Any]] | None,
        cfg: dict[str, Any] | None,
        dt: float,
        blackout: bool = False,
    ) -> list[tuple[int, int]]:
        if blackout:
            self._smoothers.clear()
            return updates

        active_cfg = normalize_config(cfg)
        aim_state.advance(dt, active_cfg["release_sec"])
        if aim_state.mode == "off" and aim_state.release <= 0.0:
            self._smoothers.clear()
            return updates

        engine = {int(ch): int(value) for ch, value in updates}
        live_keys: set[str] = set()

        for index, fixture in enumerate(fixtures):
            if str(fixture.get("mode", "")).upper() != "MOVING":
                continue
            if not fixture.get("audio_sync", True):
                continue

            key = str(fixture.get("id", index))
            live_keys.add(key)
            base = (int(fixture.get("universe", 1)) - 1) * 512 + int(
                fixture.get("start_addr", 1)
            )
            pan_channel = base
            tilt_channel = base + 1

            cal = normalize_calibration(fixture.get("aim"))
            head = plan_position(fixture, trusses, active_cfg)
            target_pan, target_tilt = aim_bytes(
                head, (aim_state.u, aim_state.v), cal, active_cfg
            )

            smoother = self._smoothers.get(key)
            if smoother is None:
                # Prefer starting from what the engine is already sending.
                smoother = AimSmoother(
                    float(engine[pan_channel]) if pan_channel in engine else None,
                    float(engine[tilt_channel]) if tilt_channel in engine else None,
                )
                self._smoothers[key] = smoother

            smooth_pan, smooth_tilt = smoother.step(
                target_pan,
                target_tilt,
                dt,
                active_cfg["glide_sec"],
                active_cfg["max_speed_deg_s"],
                cal,
            )

            if aim_state.mode == "off":
                # Blend back to live engine values; with no engine pan/tilt
                # keep the last Aim value until the ramp ends, then stop.
                release = aim_state.release
                pan_value = (
                    smooth_pan * release + engine[pan_channel] * (1.0 - release)
                    if pan_channel in engine
                    else smooth_pan
                )
                tilt_value = (
                    smooth_tilt * release + engine[tilt_channel] * (1.0 - release)
                    if tilt_channel in engine
                    else smooth_tilt
                )
            else:
                pan_value, tilt_value = smooth_pan, smooth_tilt

            pan_byte = int(round(_clamp(pan_value, 0.0, 255.0)))
            tilt_byte = int(round(_clamp(tilt_value, 0.0, 255.0)))
            _set_channel(updates, pan_channel, pan_byte)
            _set_channel(updates, tilt_channel, tilt_byte)

        if aim_state.mode == "off" and aim_state.release <= 0.0:
            self._smoothers.clear()
        else:
            for key in list(self._smoothers):
                if key not in live_keys:
                    del self._smoothers[key]
        return updates


def _set_channel(updates: list[tuple[int, int]], channel: int, value: int) -> None:
    for index, (existing, _old) in enumerate(updates):
        if existing == channel:
            updates[index] = (channel, value)
            return
    updates.append((channel, value))
