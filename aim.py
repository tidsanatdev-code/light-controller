"""Pure Aim math: plan-view geometry, pan/tilt bytes, smoothing and state.

No I/O and no imports from ``app`` or ``nodegraph``.  Everything here is
deterministic so it can be unit-tested without a server or real heads.
"""

from __future__ import annotations

import math
from typing import Any

import fixture_profiles  # pure channel-layout lookup, no I/O

AIM_MODES = ("off", "click", "follow")

DEFAULT_CONFIG: dict[str, Any] = {
    "stage_width_m": 8.0,
    "stage_depth_m": 6.0,
    "truss_height_m": 4.5,
    "glide_sec": 0.10,
    "max_speed_deg_s": 300.0,
    "release_sec": 1.0,
    "follow_hold": True,
    # Height above the floor the heads aim at (0 = beam pools on the floor).
    "target_height_m": 0.0,
    # "same": every head hits the target; "mirror": heads on the right half
    # of the plan hit the target mirrored across the centre line.
    "spread": "same",
    "hall": None,  # filled by normalize_config; see DEFAULT_HALL
}

AIM_SPREADS = ("same", "mirror")

# Hard limits of plan coordinates (stage widths / depths) for heads + targets.
PLAN_U_MIN = -6.0
PLAN_U_MAX = 7.0
PLAN_V_MAX = 40.0

# The room around the stage (top view).  Plan u/v stay stage-relative
# (u 0..1 across the stage, v 0..1 from the back wall to the stage edge);
# the hall extends them: v > 1 is the floor in front of the stage and the
# audience, u < 0 / u > 1 is beside the stage.  All heights are measured from
# the stage deck, so the hall floor sits at -stage_height_m.
DEFAULT_HALL: dict[str, Any] = {
    "enabled": False,
    "width_m": 16.0,          # wall to wall, centred on the stage
    "front_m": 3.0,           # open floor between stage edge and first seats
    "audience_m": 14.0,       # seating depth
    "stage_height_m": 1.0,    # stage deck above the hall floor
    "podium_x_m": -5.5,       # from the stage centre line, negative = left
    "podium_z_m": 1.5,        # in front of the stage edge
    "podium_height_m": 1.4,   # aim point above the hall floor (a speaker)
    "podium_radius_m": 0.6,   # targets this close snap to podium height
    # Keep beams out of the seating. Off by default: Ubali clears the
    # chairs for some events, so the heads may sweep the whole floor.
    "guard_audience": False,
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
    "height_m": None,
    "rotation_deg": 0.0,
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


def _optional_height(value: Any) -> float | None:
    """Return a clamped mount height, or None when the value is absent/bad."""
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(result):
        return None
    return _clamp(result, 0.3, 30.0)


def normalize_hall(raw: Any) -> dict[str, Any]:
    """Return a complete, clamped hall (room) section."""
    source = raw if isinstance(raw, dict) else {}
    d = DEFAULT_HALL
    return {
        "enabled": _flag(source.get("enabled"), d["enabled"]),
        "width_m": _clamp(_finite(source.get("width_m"), d["width_m"]), 1.0, 200.0),
        "front_m": _clamp(_finite(source.get("front_m"), d["front_m"]), 0.0, 50.0),
        "audience_m": _clamp(_finite(source.get("audience_m"), d["audience_m"]), 0.0, 200.0),
        "stage_height_m": _clamp(_finite(source.get("stage_height_m"), d["stage_height_m"]), 0.0, 5.0),
        "podium_x_m": _clamp(_finite(source.get("podium_x_m"), d["podium_x_m"]), -100.0, 100.0),
        "podium_z_m": _clamp(_finite(source.get("podium_z_m"), d["podium_z_m"]), 0.0, 100.0),
        "podium_height_m": _clamp(_finite(source.get("podium_height_m"), d["podium_height_m"]), 0.0, 5.0),
        "podium_radius_m": _clamp(_finite(source.get("podium_radius_m"), d["podium_radius_m"]), 0.1, 5.0),
        "guard_audience": _flag(source.get("guard_audience"), d["guard_audience"]),
    }


def normalize_config(raw: Any) -> dict[str, Any]:
    """Return a complete, clamped aim config section."""
    source = raw if isinstance(raw, dict) else {}
    spread = source.get("spread")
    return {
        "stage_width_m": _clamp(_finite(source.get("stage_width_m"), 8.0), 0.5, 100.0),
        "stage_depth_m": _clamp(_finite(source.get("stage_depth_m"), 6.0), 0.5, 100.0),
        "truss_height_m": _clamp(_finite(source.get("truss_height_m"), 4.5), 0.5, 30.0),
        "glide_sec": _clamp(_finite(source.get("glide_sec"), 0.10), 0.05, 1.0),
        "max_speed_deg_s": _clamp(_finite(source.get("max_speed_deg_s"), 300.0), 30.0, 720.0),
        "release_sec": _clamp(_finite(source.get("release_sec"), 1.0), 0.0, 10.0),
        "follow_hold": _flag(source.get("follow_hold"), True),
        "target_height_m": _clamp(_finite(source.get("target_height_m"), 0.0), 0.0, 3.0),
        "spread": spread if spread in AIM_SPREADS else "same",
        "hall": normalize_hall(source.get("hall")),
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
        # Plan overrides may sit off the stage (FOH bars, side booms).
        "plan_u": None if plan_u is None else _clamp(_finite(plan_u, 0.5), PLAN_U_MIN, PLAN_U_MAX),
        "plan_v": None if plan_v is None else _clamp(_finite(plan_v, 0.5), 0.0, PLAN_V_MAX),
        "height_m": _optional_height(source.get("height_m")),
        # Mount yaw in plan, degrees clockwise from facing the audience: the
        # direction pan centre points.  Set from fixture["rotation_deg"].
        "rotation_deg": wrap_deg(_finite(source.get("rotation_deg"), 0.0)),
        # False keeps this head out of Aim (it keeps its engine motion).
        "enabled": _flag(source.get("enabled"), True),
    }


def wrap_deg(value: float) -> float:
    """Wrap an angle to -180..180 degrees."""
    wrapped = (float(value) + 180.0) % 360.0 - 180.0
    return 180.0 if wrapped == -180.0 and value > 0 else wrapped


def fixture_calibration(fixture: dict[str, Any]) -> dict[str, Any]:
    """Calibration of one fixture with its stage-editor rotation applied."""
    raw = fixture.get("aim") if isinstance(fixture.get("aim"), dict) else {}
    merged = dict(raw)
    if "rotation_deg" in fixture:
        merged["rotation_deg"] = fixture.get("rotation_deg")
    return normalize_calibration(merged)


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
        depth = normalize_config(cfg)["stage_depth_m"]
        for truss in trusses or []:
            if not isinstance(truss, dict) or truss.get("id") != truss_id:
                continue
            depth_m = truss.get("depth_m")
            if _valid_number(depth_m) and depth_m >= 0:
                # Measured bar position (metres from the back wall); FOH bars
                # sit past the stage edge, so v can exceed 1.
                return u, _clamp(max(0.0, float(depth_m)) / depth, 0.0, PLAN_V_MAX)
            truss_y = _clamp(_finite(truss.get("y"), 0.12), 0.0, 0.62)
            v = 0.10 + 0.40 * (truss_y / 0.62)
            break
    return u, _clamp(v, 0.0, PLAN_V_MAX)


def target_bounds(cfg: dict[str, Any] | None) -> tuple[float, float, float, float]:
    """(u_min, u_max, v_min, v_max) a target may use.

    Without a hall this is the stage box (0..1).  With a hall it is the room;
    ``guard_audience`` stops at the first seat row so beams stay off faces.
    """
    active = normalize_config(cfg)
    hall = active["hall"]
    if not hall["enabled"]:
        return 0.0, 1.0, 0.0, 1.0
    width = active["stage_width_m"]
    depth = active["stage_depth_m"]
    half = max(width, hall["width_m"]) / 2.0
    u_min = _clamp(0.5 - half / width, PLAN_U_MIN, 0.0)
    u_max = _clamp(0.5 + half / width, 1.0, PLAN_U_MAX)
    reach_m = depth + hall["front_m"]
    if not hall["guard_audience"]:
        reach_m += hall["audience_m"]
    return u_min, u_max, 0.0, _clamp(reach_m / depth, 1.0, PLAN_V_MAX)


def clamp_target(cfg: dict[str, Any] | None, u: float, v: float) -> tuple[float, float]:
    u_min, u_max, v_min, v_max = target_bounds(cfg)
    return _clamp(u, u_min, u_max), _clamp(v, v_min, v_max)


def podium_uv(cfg: dict[str, Any] | None) -> tuple[float, float]:
    """Plan position of the podium (hall config, metres -> u/v)."""
    active = normalize_config(cfg)
    hall = active["hall"]
    return (
        0.5 + hall["podium_x_m"] / active["stage_width_m"],
        (active["stage_depth_m"] + hall["podium_z_m"]) / active["stage_depth_m"],
    )


def on_stage(cfg: dict[str, Any] | None, u: float, v: float) -> bool:
    return 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0


def floor_z_m(cfg: dict[str, Any] | None, u: float, v: float) -> float:
    """Floor height at a plan point, relative to the stage deck."""
    active = normalize_config(cfg)
    hall = active["hall"]
    if not hall["enabled"] or on_stage(active, u, v):
        return 0.0
    return -hall["stage_height_m"]


def target_z_m(cfg: dict[str, Any] | None, u: float, v: float) -> float:
    """Height the heads aim at: floor + target height, or the podium speaker."""
    active = normalize_config(cfg)
    hall = active["hall"]
    if hall["enabled"]:
        pu, pv = podium_uv(active)
        dx = (u - pu) * active["stage_width_m"]
        dz = (v - pv) * active["stage_depth_m"]
        if math.hypot(dx, dz) <= hall["podium_radius_m"]:
            return -hall["stage_height_m"] + hall["podium_height_m"]
    return floor_z_m(active, u, v) + active["target_height_m"]


def head_target(
    cfg: dict[str, Any] | None,
    head_pos: tuple[float, float],
    u: float,
    v: float,
) -> tuple[float, float]:
    """The point one head aims at, after the spread pattern."""
    active = normalize_config(cfg)
    if active["spread"] == "mirror" and head_pos[0] > 0.5:
        u = 1.0 - u
    return clamp_target(active, u, v)


def head_height_m(
    fixture: dict[str, Any],
    trusses: list[dict[str, Any]] | None,
    cfg: dict[str, Any] | None = None,
) -> float:
    """Mount height in metres: fixture override, then truss row, then global."""
    cal = normalize_calibration(fixture.get("aim"))
    if cal["height_m"] is not None:
        return cal["height_m"]

    truss_id = fixture.get("truss_id")
    for truss in trusses or []:
        if not isinstance(truss, dict) or truss.get("id") != truss_id:
            continue
        height = _optional_height(truss.get("height_m"))
        if height is not None:
            return height
        break

    return _clamp(normalize_config(cfg)["truss_height_m"], 0.3, 30.0)


def aim_bytes(
    head_pos: tuple[float, float],
    target_uv: tuple[float, float],
    cal: dict[str, Any] | None,
    cfg: dict[str, Any] | None,
    height_m: float | None = None,
    target_z_m: float = 0.0,
) -> tuple[float, float]:
    """Convert a plan-view head/target pair to unrounded pan/tilt bytes.

    ``height_m`` is the head's own mount height; ``None`` keeps the legacy
    global ``truss_height_m`` behaviour.  ``target_z_m`` lifts (or, below the
    stage deck, lowers) the aim point.
    """
    pan_byte, tilt_byte = aim_bytes_raw(
        head_pos, target_uv, cal, cfg, height_m, target_z_m
    )
    return _clamp(pan_byte, 0.0, 255.0), _clamp(tilt_byte, 0.0, 255.0)


def aim_bytes_raw(
    head_pos: tuple[float, float],
    target_uv: tuple[float, float],
    cal: dict[str, Any] | None,
    cfg: dict[str, Any] | None,
    height_m: float | None = None,
    target_z_m: float = 0.0,
) -> tuple[float, float]:
    """Like :func:`aim_bytes` but unclamped, so callers can spot out-of-reach."""
    active_cfg = normalize_config(cfg)
    active_cal = normalize_calibration(cal)

    width = active_cfg["stage_width_m"]
    depth = active_cfg["stage_depth_m"]
    active_height = _optional_height(height_m)
    height = (
        active_cfg["truss_height_m"]
        if active_height is None
        else active_height
    )

    head_u, head_v = head_pos
    target_u, target_v = target_uv
    hx = (head_u - 0.5) * width
    hz = head_v * depth
    tx = (target_u - 0.5) * width
    tz = target_v * depth

    dx = tx - hx
    dz = tz - hz
    # World direction minus the mount yaw = pan relative to pan centre.
    pan_deg = wrap_deg(math.degrees(math.atan2(dx, dz)) - active_cal["rotation_deg"])
    distance = math.hypot(dx, dz)
    drop = height - _finite(target_z_m, 0.0)
    # Aim points at or above the head: tilt to just above the horizon.
    tilt_from_down_deg = math.degrees(math.atan2(distance, max(drop, 0.05)))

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
    return pan_byte, tilt_byte


def in_reach(raw: tuple[float, float]) -> bool:
    """True when unclamped bytes from :func:`aim_bytes_raw` fit 0..255."""
    return all(-0.5 <= value <= 255.5 for value in raw)


PAN_SCALE_MIN = 90.0
PAN_SCALE_MAX = 1080.0
TILT_SCALE_MIN = 90.0
TILT_SCALE_MAX = 540.0
MIN_SCALE_BYTE_OFFSET = 10.0


def _valid_number(value: Any) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    )


def _valid_pair(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and _valid_number(value[0])
        and _valid_number(value[1])
    )


def solve_scales(
    head_pos: Any,
    cfg: dict[str, Any] | None,
    cal: dict[str, Any] | None,
    target_uv: Any,
    observed_uv: Any,
    height_m: float | None = None,
) -> dict[str, Any]:
    """Estimate pan/tilt degrees-per-255 from one measured landing.

    The target was commanded with the current calibration; ``observed_uv`` is
    where the beam actually landed.  The ratio of the measured direction to
    the commanded direction corrects the full-range angles.  This is pure: it
    never writes a fixture and returns the current scales when a measurement
    cannot be trusted.
    """
    active_cfg = normalize_config(cfg)
    active_cal = normalize_calibration(cal)
    current_pan = active_cal["pan_total_deg"]
    current_tilt = active_cal["tilt_total_deg"]
    result: dict[str, Any] = {
        "ok": False,
        "pan_total_deg": current_pan,
        "tilt_total_deg": current_tilt,
        "warnings": [],
    }
    warnings: list[str] = result["warnings"]

    if not (
        _valid_pair(head_pos)
        and _valid_pair(target_uv)
        and _valid_pair(observed_uv)
    ):
        warnings.append("Invalid measurement input; calibration unchanged.")
        return result

    width = active_cfg["stage_width_m"]
    depth = active_cfg["stage_depth_m"]
    active_height = _optional_height(height_m)
    height = (
        active_cfg["truss_height_m"]
        if active_height is None
        else active_height
    )
    head_u = _clamp(float(head_pos[0]), PLAN_U_MIN, PLAN_U_MAX)
    head_v = _clamp(float(head_pos[1]), 0.0, PLAN_V_MAX)
    hx = (head_u - 0.5) * width
    hz = head_v * depth

    def floor_angles(uv: tuple[float, float], z: float) -> tuple[float, float]:
        tx = (float(uv[0]) - 0.5) * width
        tz = float(uv[1]) * depth
        dx = tx - hx
        dz = tz - hz
        pan = wrap_deg(math.degrees(math.atan2(dx, dz)) - active_cal["rotation_deg"])
        tilt = math.degrees(math.atan2(math.hypot(dx, dz), max(height - z, 0.05)))
        return pan, tilt

    target = (float(target_uv[0]), float(target_uv[1]))
    observed = (float(observed_uv[0]), float(observed_uv[1]))
    # The observed mark is where the beam hit the floor (stage deck or, in a
    # hall, the lower hall floor); the target used the live aim height.
    observed_pan, observed_tilt = floor_angles(
        observed, floor_z_m(active_cfg, observed[0], observed[1])
    )

    pan_byte, tilt_byte = aim_bytes(
        (head_u, head_v), target, active_cal, active_cfg, height,
        target_z_m(active_cfg, target[0], target[1]),
    )
    pan_offset = float(pan_byte) - active_cal["pan_center_byte"]
    tilt_offset = active_cal["tilt_down_byte"] - float(tilt_byte)

    pan_ok = abs(pan_offset) >= MIN_SCALE_BYTE_OFFSET
    if not pan_ok:
        warnings.append(
            "Pan target is too close to centre (byte offset < 10); "
            "pan scale unchanged."
        )
    tilt_ok = abs(tilt_offset) >= MIN_SCALE_BYTE_OFFSET
    if not tilt_ok:
        warnings.append(
            "Tilt target is too close to straight down (byte offset < 10); "
            "tilt scale unchanged."
        )

    if pan_ok:
        pan_sign = -1.0 if active_cal["invert_pan"] else 1.0
        commanded_pan = (
            pan_sign * pan_offset * current_pan / 255.0
        )
        ratio = observed_pan / commanded_pan if commanded_pan else 0.0
        if ratio <= 0.0 or not math.isfinite(ratio):
            warnings.append("Pan direction is reversed; check Invert pan.")
            pan_ok = False
        else:
            solved = current_pan * ratio
            if not math.isfinite(solved):
                warnings.append("Pan scale is not finite; pan scale unchanged.")
                pan_ok = False
            else:
                clamped = _clamp(solved, PAN_SCALE_MIN, PAN_SCALE_MAX)
                if not math.isclose(clamped, solved, rel_tol=1e-9, abs_tol=1e-9):
                    warnings.append("Pan scale clamped to 90..1080 degrees.")
                result["pan_total_deg"] = clamped
    else:
        pan_ok = False

    if tilt_ok:
        tilt_sign = -1.0 if active_cal["invert_tilt"] else 1.0
        commanded_tilt = (
            tilt_sign * tilt_offset * current_tilt / 255.0
        )
        ratio = observed_tilt / commanded_tilt if commanded_tilt else 0.0
        if ratio <= 0.0 or not math.isfinite(ratio):
            warnings.append("Tilt direction is reversed; check Invert tilt.")
            tilt_ok = False
        else:
            solved = current_tilt * ratio
            if not math.isfinite(solved):
                warnings.append("Tilt scale is not finite; tilt scale unchanged.")
                tilt_ok = False
            else:
                clamped = _clamp(solved, TILT_SCALE_MIN, TILT_SCALE_MAX)
                if not math.isclose(clamped, solved, rel_tol=1e-9, abs_tol=1e-9):
                    warnings.append("Tilt scale clamped to 90..540 degrees.")
                result["tilt_total_deg"] = clamped
    else:
        tilt_ok = False

    result["ok"] = bool(pan_ok and tilt_ok)
    return result


def forward_floor_point(
    head_pos: tuple[float, float],
    height_m: float,
    cal: dict[str, Any] | None,
    cfg: dict[str, Any] | None,
    pan_byte: float,
    tilt_byte: float,
) -> dict[str, Any]:
    """Project live pan/tilt bytes onto the floor plane (z = 0).

    Returns ``u``/``v`` (unclamped), horizontal ``range_m``, beam ``throw_m``
    and ``hit``.  A beam tilted past vertical flips to the opposite side; one
    at or past the horizon is clamped to 88 degrees and reported as a miss.
    """
    active_cfg = normalize_config(cfg)
    active_cal = normalize_calibration(cal)
    active_height = _optional_height(height_m)
    height = (
        active_cfg["truss_height_m"]
        if active_height is None
        else active_height
    )
    width = active_cfg["stage_width_m"]
    depth = active_cfg["stage_depth_m"]

    pan = _clamp(_finite(pan_byte, 0.0), 0.0, 255.0)
    tilt = _clamp(_finite(tilt_byte, 0.0), 0.0, 255.0)

    pan_deg = (
        (pan - active_cal["pan_center_byte"])
        * (active_cal["pan_total_deg"] / 255.0)
    )
    if active_cal["invert_pan"]:
        pan_deg = -pan_deg

    tilt_deg = (
        (active_cal["tilt_down_byte"] - tilt)
        * (active_cal["tilt_total_deg"] / 255.0)
    )
    if active_cal["invert_tilt"]:
        tilt_deg = -tilt_deg
    if tilt_deg < 0.0:
        # Tilted past vertical: the beam emerges on the opposite pan side.
        pan_deg += 180.0
        tilt_deg = -tilt_deg

    t_eff = min(tilt_deg, 88.0)
    range_m = height * math.tan(math.radians(t_eff))
    pan_rad = math.radians(pan_deg + active_cal["rotation_deg"])
    head_u = _clamp(_finite(head_pos[0], 0.5), PLAN_U_MIN, PLAN_U_MAX)
    head_v = _clamp(_finite(head_pos[1], 0.5), 0.0, PLAN_V_MAX)
    x = (head_u - 0.5) * width + math.sin(pan_rad) * range_m
    z = head_v * depth + math.cos(pan_rad) * range_m
    drop_floor = floor_z_m(active_cfg, x / width + 0.5, z / depth)
    if drop_floor < 0.0:
        # Missed the stage deck: the beam carries on down to the hall floor.
        height = height - drop_floor
        range_m = height * math.tan(math.radians(t_eff))
        x = (head_u - 0.5) * width + math.sin(pan_rad) * range_m
        z = head_v * depth + math.cos(pan_rad) * range_m
    return {
        "u": x / width + 0.5,
        "v": z / depth,
        "range_m": range_m,
        "throw_m": math.hypot(range_m, height),
        "hit": tilt_deg < 88.0,
    }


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

        tau = max(0.001, _finite(glide_sec, 0.10))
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

    def set(
        self,
        mode: Any,
        u: Any = None,
        v: Any = None,
        bounds: tuple[float, float, float, float] = (0.0, 1.0, 0.0, 1.0),
    ) -> bool:
        """Apply a validated set_aim request.  Bad input changes nothing.

        ``bounds`` is (u_min, u_max, v_min, v_max), see :func:`target_bounds`.
        """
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
        self.u = _clamp(next_u, bounds[0], bounds[1])
        self.v = _clamp(next_v, bounds[2], bounds[3])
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
        # Global channel indexes pan/tilt were last written on, so the QLC+
        # bridge can exempt them from the audio dead-band.
        self.last_channels: set[int] = set()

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
            self.last_channels = set()
            return updates

        active_cfg = normalize_config(cfg)
        aim_state.advance(dt, active_cfg["release_sec"])
        if aim_state.mode == "off" and aim_state.release <= 0.0:
            self._smoothers.clear()
            self.last_channels = set()
            return updates

        engine = {int(ch): int(value) for ch, value in updates}
        live_keys: set[str] = set()
        aim_channels: set[int] = set()

        for index, fixture in enumerate(fixtures):
            if not fixture_profiles.is_moving(fixture.get("mode")):
                continue
            if not fixture.get("audio_sync", True):
                continue
            cal = fixture_calibration(fixture)
            if not cal["enabled"]:
                continue

            key = str(fixture.get("id", index))
            live_keys.add(key)
            pan_channel, tilt_channel = pan_tilt_channels(fixture)

            head = plan_position(fixture, trusses, active_cfg)
            height = head_height_m(fixture, trusses, active_cfg)
            target = head_target(active_cfg, head, aim_state.u, aim_state.v)
            target_pan, target_tilt = aim_bytes(
                head, target, cal, active_cfg, height,
                target_z_m(active_cfg, target[0], target[1]),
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
            fine = _fine_channels(fixture)
            for channel, fine_channel, value, byte in (
                (pan_channel, fine[0], pan_value, pan_byte),
                (tilt_channel, fine[1], tilt_value, tilt_byte),
            ):
                if fine_channel is None:
                    _set_channel(updates, channel, byte)
                else:
                    # 16-bit head: coarse + fine from the unrounded glide.
                    coarse, low = fixture_profiles.split16(_clamp(value, 0.0, 255.0) / 255.0)
                    _set_channel(updates, channel, coarse)
                    _set_channel(updates, fine_channel, low)
                    aim_channels.add(fine_channel)
                aim_channels.add(channel)

        self.last_channels = aim_channels

        if aim_state.mode == "off" and aim_state.release <= 0.0:
            self._smoothers.clear()
        else:
            for key in list(self._smoothers):
                if key not in live_keys:
                    del self._smoothers[key]
        return updates


def pan_tilt_channels(fixture: dict[str, Any]) -> tuple[int, int]:
    """Global (pan, tilt) coarse channels of a moving head, from its profile."""
    base = fixture_profiles.base_channel(fixture)
    roles = fixture_profiles.get(fixture.get("mode")).roles
    return base + roles.get("pan", 0), base + roles.get("tilt", 1)


def _fine_channels(fixture: dict[str, Any]) -> tuple[int | None, int | None]:
    return (
        fixture_profiles.role_channel(fixture, "pan_fine"),
        fixture_profiles.role_channel(fixture, "tilt_fine"),
    )


def _set_channel(updates: list[tuple[int, int]], channel: int, value: int) -> None:
    for index, (existing, _old) in enumerate(updates):
        if existing == channel:
            updates[index] = (channel, value)
            return
    updates.append((channel, value))
