# STAGE PREVIEW = AIM PREVIEW + PER-HEAD HEIGHT (spec for Opencode)

Repo: light-controller (FastAPI `app.py`, pure math in `aim.py`, single-file UI `static/index.html`).
Builds on AIM_AND_EQ_SPEC.md (Aim math/calibration). Three phases. Do ONE phase, then STOP for approval.

Everything marked "(hypothesis)" is a guess. Verify it in the code. Never present a guess as a fact.

---

## 0. The user's request (their words)

"I kinda want the stage visualizer to behave like it is previewing the Aim tab, which is two headlights aiming for the same spot on the stage (maybe adding a height variable to vary the calculation needed for the angle, which light is which?)."

They recorded a screen video: left window = Stage visualizer pop-out (`/?popout=stage#stage`), right window = Aim tab. When both heads are aimed at one spot in the Aim tab, the Stage view does NOT show two beams landing on the same spot.

## 1. Why it happens today (read the code to confirm, line numbers drift)

`drawStageFrame` (static/index.html, search `function drawStageFrame`), moving-head branch:
- `panAngle = (pan-128)/127 * 52deg`: ignores the per-head Aim calibration (pan_center_byte, pan_total_deg, invert_pan).
- `targetY = targetFloorY - 12 + (tilt/255 - 0.5)*34`: tilt only nudges the pool by about +-17 px. `targetFloorY` comes from the truss row, NOT from where the head points.
- So pool depth is a decoration, and two heads aimed at one floor point cannot converge.
The Aim canvas already has a correct-ish forward model for its "actual" dots (`aimActualPoint`), but it uses ONE global truss height and clamps tilt at 89.5 deg.

Verified by script (so you do not need to rediscover it): with default calibration, engine motion (pan 128, tilt 140 +-52) maps to tilt-from-down 40..150 degrees, i.e. mostly ABOVE horizontal, so beams would never touch the floor. Therefore the physical preview must NOT be always on. It is used while Aim is active (and optionally forced by a setting).

## 2. Design (decided)

### 2.1 One shared physical model, used by Aim math, Aim canvas and Stage view

World model (same as the Aim spec): stage width W_m, depth D_m; plan position (u, v) of a head from `plan_position` / `aimPlanFor` (u=0 left, v=0 back wall, v=1 audience).

NEW per-head mount height `h_m` (metres above the floor). Resolution order, first non-null wins:
1. fixture `aim.height_m`
2. truss `height_m` (the truss row the fixture sits on)
3. `aim_cfg.truss_height_m` (existing global default, 4.5)
Clamp 0.3..30. Floor target plane is z=0 (no target-height variable in this task).

Inverse (already exists, now per head): `dx,dz` = target minus head in metres, `r = hypot(dx,dz)`, `pan_deg = atan2(dx,dz)`, `tilt_from_down_deg = atan2(r, h_m)` (use `h_m`, not the global height). Bytes as before.

NEW forward model (live bytes -> floor point). Add in aim.py `forward_floor_point(head_pos, height_m, cal, cfg, pan_byte, tilt_byte)` and a JS twin `aimFloorPoint(fixture, pan, tilt)`; both return `{u, v, range_m, throw_m, hit}`:
```
pan_deg  = (pan - pan_center_byte)  * (pan_total_deg  / 255) * (invert_pan  ? -1 : 1)
t        = (tilt_down_byte - tilt)  * (tilt_total_deg / 255) * (invert_tilt ? -1 : 1)   # degrees from straight down
if t < 0: pan_deg += 180; t = -t          # tilted past vertical = beam flips to the other side
t_eff    = min(t, 88)                      # never pretend to hit the floor at the horizon
range_m  = h_m * tan(t_eff)
X = (head_u-0.5)*W_m + sin(pan_deg)*range_m ;  Z = head_v*D_m + cos(pan_deg)*range_m
u = X/W_m + 0.5 ; v = Z/D_m ; throw_m = hypot(range_m, h_m) ; hit = (t < 88)
```
Why per-head height matters (verified): two heads at (0.18,0.177) h=4.5 and (0.82,0.177) h=3.0 aimed at (0.88,0.67) need tilt bytes 178.4 and 187.5. Forward-projecting the 3.0 m head with the 4.5 m default lands at v=0.92 instead of 0.67. So every function that touches angles must take the head's own height: `aim_bytes`, `solve_scales`, `AimLayer.apply`, `aim_calibrate_reply`, `aimActualPoint`, the new forward model, and the Stage view.

### 2.2 Stage view geometry (front view, existing layout kept)

Keep the rig layer (trusses, head positions, labels, drag, hit-testing) exactly as it is. Only the BEAM END POINT of MOVING heads changes, and only when the physical preview is on.

Floor mapping used for pools (pure, one function `stageFloorPoint(u, v, W, H)`):
```
x = u * W                         # same mapping as heads (fixture x * W)
y = H * (0.72 + 0.24 * v)         # v=0 sits on the existing floor horizon line, v=1 about 0.96H
```
Clamp u to [-0.15, 1.15] and v to [0, 1.15] before mapping. Outside the stage rectangle fade pool and beam alpha by up to 60%.
Check (verified): v=0.177 maps to y about 457, close to today's back-truss wash pool (about 455).
Because the pool position is a pure function of the target point, two heads aimed at the same point land on the same pixel (their pools add up with the existing "lighter" blend and get brighter). That is the effect the user wants.

Beam: origin stays the lens (head screen x, truss y + 20). End = mapped pool point. Pool/beam half width: `classicHalf * clamp(throw_m / aim_cfg.truss_height_m, 0.5, 3)` where `classicHalf` is the existing straight-down formula (so a straight-down head at the default height looks the same as today). Lower heads give smaller pools, higher heads bigger: that is the visible "which light is which" cue.
Head yoke icon: rotate toward the beam (`atan2(end.x - x, end.y - y)`, clamp +-60 deg) instead of the fixed pan*48 deg, blended with the classic angle.
Target marker: when Aim is active draw a faint ring + dot on the floor at `stageFloorPoint(aim.u, aim.v)` (ellipse scaled like pools). Low alpha, no animation under reduced motion.
Light smoothing of the drawn pool point per head (exponential, tau about 70 ms) to hide 8-bit byte stepping. 8-bit rounding means two pools can differ by about 0.2 m. That is real behaviour, do not chase it.

Non-moving fixtures (washes, RGB): UNCHANGED.

### 2.3 When the physical preview is used

Setting `stageBeamGeometry` = `auto` (default) | `physical` | `classic`, localStorage with try/catch, UI in Settings -> Display (`#settingsDisplay`), live-updated through the `storage` event so the pop-out follows.
- `classic`: exactly today's drawing.
- `physical`: always physical (useful to check calibration against engine motion; engine motion may point above the floor, that is expected, see section 1).
- `auto`: physical while Aim mode is click/follow, classic otherwise.
Transition: one eased variable `stagePhysBlend` 0..1 (tau about 0.45 s, frame-rate independent). End point = lerp(classicEnd, physicalEnd, blend). When blend == 0 the old code path must run untouched, so output stays pixel-identical to today with Aim off.

### 2.4 The pop-out window must know Aim state

The pop-out is a separate browser window with its own WebSocket. It receives snapshots (fixtures, trusses, `aim_cfg`) but today NOT live Aim mode/target. Add to the 30 Hz telemetry a key `aim: {mode, u, v}` ONLY while `state.aim.mode != "off"` (omit otherwise, so idle payload and existing tests stay unchanged). Client stores it in a separate `stageAim` object used only by the Stage view. Do NOT write it into `aimUi` (it would fight the user's own pointer input in the Aim tab).
Config edits (stage size, heights, calibration) already broadcast a full snapshot to every client, so the pop-out stays in sync; confirm this for the new height fields.

## 3. PHASE 1: backend and pure math (STOP when done)

1. INVESTIGATE (no edits): aim.py (`aim_bytes`, `solve_scales`, `AimLayer.apply`, `normalize_calibration`), `normalize_trusses` (it currently DROPS unknown keys), `normalize_fixtures` (aim sub-dict), `aim_calibrate_reply`, the telemetry loop, and the preset save/load path (presets store trusses and fixtures). Report in 6 lines max.
2. aim.py:
   - `normalize_calibration`: add `height_m` (None or clamped 0.3..30); keep every other key and default.
   - `head_height_m(fixture, trusses, cfg) -> float` with the resolution order of 2.1.
   - `aim_bytes(head_pos, target_uv, cal, cfg, height_m=None)`: `None` keeps today's behaviour (cfg height). `solve_scales(..., height_m=None)` likewise.
   - `forward_floor_point(...)` exactly as 2.1.
   - `AimLayer.apply` and `aim_calibrate_reply` pass `head_height_m(...)` per head.
3. app.py: `normalize_trusses` keeps an optional `height_m` (None or clamped 0.3..30, omitted/None when absent so old configs round-trip unchanged). Telemetry `aim` key per 2.4. Fixture `aim.height_m` survives save/load/preset round trips.
4. Tests (stdlib unittest, in test_aim.py):
   - `head_height_m` order: fixture beats truss beats cfg; None and garbage fall through; clamps.
   - Round trip: for heights {0.5, 3.0, 4.5, 9.0}, invert flags {false,true} for pan and tilt, targets including one BEHIND the head (v smaller than the head's v) and one far corner: `forward_floor_point(aim_bytes(...))` returns the target within 0.01 in u and v. I checked this with a script: it holds for all 96 combinations as long as (a) the tilt-from-down angle stays under 88 degrees (so skip or assert `hit == False` for such targets) and (b) for `invert_tilt = true` the test calibration uses `tilt_down_byte = 25` (with the default 230 the inverted byte exceeds 255 and clamps, which is a property of the calibration and not a bug).
   - The "two heads, one spot" case from 2.1 (heights 4.5 and 3.0, target 0.88/0.67): both forward-project to the target; bytes differ.
   - Past-vertical flip (tilt byte beyond tilt_down) and `t_eff` clamp at 88 deg: no NaN, no exception, `hit` false.
   - `solve_scales` with a non-default height recovers the scales (extend the existing round-trip test).
   - Telemetry helper: no `aim` key when off, correct dict when click/follow.
   - Old config without any height keys: identical bytes to before the change (regression vectors).
5. Print a vector table (head, height, cal, target, pan_byte_float, tilt_byte_float, expected_floor_uv) from the tests into `test_vectors_aim.json` so Phase 2 can reuse it for the JS parity test.
6. VERIFY: `python -m unittest test_nodegraph test_manual_channels test_aim test_spectrum`. Report counts. STOP.

## 4. PHASE 2: height inputs and shared JS model (STOP when done)

1. INVESTIGATE `aimCalFor`, `aimPlanFor`, `aimActualPoint`, `renderTrussStrip`, `renderFixtureInspector`, `aimRenderCalibration`, `aimCalChanged`, and how fixtures/trusses are pushed to the server (`update_audio_config` with `fixtures`/`trusses`). Confirm `aimUi.cfg` is populated from the snapshot even when the Aim tab never opened (pop-out case). Report in 5 lines.
2. Shared pure JS helpers at top level (NOT inside Aim tab init; they must work in the pop-out): `aimHeadHeight(fixture)` (same resolution order, uses `state.trusses` and `aimUi.cfg`), `aimFloorPoint(fixture, pan, tilt)` per 2.1. Refactor `aimActualPoint` to call `aimFloorPoint` (the Aim canvas "actual" dots now use per-head height and the same math).
3. UI inputs (smallest additions, same styling as neighbours, blank = inherit, placeholder shows the inherited value in metres):
   - Truss strip: small "Height (m)" number input per truss row.
   - Stage tab "Selected fixture" inspector: "Mount height (m)" override for MOVING fixtures.
   - Aim tab Calibrate section: the same override, so it is next to pan/tilt range.
   All three write through the existing fixture/truss save path and must survive reload and preset save/load.
4. Tests (Playwright mock-WS, reuse existing style): load `test_vectors_aim.json`, evaluate `aimFloorPoint` in the page for each vector, expect the same floor point within 0.01. Truss/fixture height inputs send the right payload and show the inherited placeholder.
5. VERIFY all tests. STOP.

## 5. PHASE 3: Stage view uses the physical model (STOP when done)

1. INVESTIGATE `drawStageFrame`, `drawTaperedBeam`, `drawStagePool`, how `quality === "low"` skips pools, the telemetry handler, the Settings Display section, and `IS_POPOUT_MODE`. Report in 5 lines.
2. Implement 2.2, 2.3, 2.4: `stageFloorPoint`, `stageAim` from telemetry, `stagePhysBlend`, geometry setting (default `auto`), physical end points for MOVING heads with intensity > 0.01, throw-based width, yoke icon angle, target marker, light smoothing. `quality === "low"` keeps skipping pools exactly as today.
3. Keep the draw cost small: no per-frame allocations beyond what exists (reuse small objects/maps), no gradient creation per frame (the static layer owns gradients).
4. Expose a harmless debug hook `window.__stageDebug = { blend, pools: {fixtureId: {x, y, r}}, marker: {x,y} }` updated each draw, for tests.
5. Tests (Playwright mock-WS):
   - Two moving heads at different heights (3.0 and 4.5), channel bytes taken from `test_vectors_aim.json` for one shared target, telemetry `aim:{mode:"click",u,v}`: after the blend settles the two pool centres are within 0.25 m of each other and of the target marker (convert px to metres with W/stage_width_m).
   - Aim off, `auto`: `blend == 0` and the canvas bytes equal the baseline. Do this by checking out the previous commit into a temporary `git worktree`, rendering the same mocked telemetry there, and comparing the PNG bytes of the canvas. Report the result. Remove the worktree afterwards.
   - `classic` setting with Aim on: blend stays 0.
   - `physical` setting with Aim off: blend goes to 1 and a beam pointing above the floor produces a clamped, faded pool without errors.
   - Pop-out (`/?popout=stage`): receives `aim` telemetry and shows the same convergence; changing a truss height in the main window updates the pop-out within about 1 s (snapshot broadcast).
   - No console errors; the stage loop still stops on other tabs and when hidden.
6. VERIFY all tests. STOP.

## 6. Constraints (every phase)

- Minimal diff, match style, no refactors of unrelated code, no new dependencies.
- Never edit `static/vendor/*` or the PURE-UI block. Blackout and manual faders keep winning. `audio_sync:false` fixtures are never written by Aim.
- Old config.json / presets without the new keys must load and behave exactly as before.
- Do not invent APIs. If code and spec disagree, stop and ask.
- Real heads and QLC+ output cannot be tested in your sandbox. Say so.

## 7. Out of scope (ask first)

Target-height plane (aiming at body height), drawing head screen position from mount height, 3D camera, fan/spread modes, changing wash or RGB drawing, changing engine motion.

## Final report (after each phase)

Files changed with one line each, test commands with counts, anything you could not test, every guess, proposed next step.
