# AIM MODE + EQ SPECTRUM VISUALIZER (spec for Opencode)

Repo: light-controller (FastAPI `app.py`, single-file UI `static/index.html`, `nodegraph.py`).
Four phases. Do ONE phase at a time and STOP after each for approval:

- Phase 1: Aim backend (math, layering, WS message, tests)
- Phase 2: Aim tab UI (canvas, click mode, follow mode, calibration)
- Phase 3: EQ backend (spectrum bins, subscription, telemetry, tests)
- Phase 4: EQ canvas on the Audio tab

Everything marked "(hypothesis)" is a guess. Verify it in the code or with the user. Do not present it as fact.

---

## 0. Global rules (apply to every phase)

G1. Minimal diff. No refactors, renames or reformatting of unrelated code. Match existing style.
G2. Never edit `static/vendor/*` (hash-pinned) or the PURE-UI block. Node UI code stays between `// NODE-UI-START` / `// NODE-UI-END`.
G3. New pure logic goes in NEW small modules (`aim.py`, `spectrum.py`) with their own tests (`test_aim.py`, `test_spectrum.py`). `app.py` only gets thin wiring.
G4. Existing behaviour must not change when the new features are off. Existing tests must stay green: `python -m unittest test_nodegraph test_manual_channels` plus whatever smoke/Playwright suite the repo already has. Run them before AND after.
G5. Safety rules that already exist still win:
   - Blackout wins over everything, including Aim.
   - Manual desk/stage faders (`apply_manual_channels`) win over Aim for the channels they hold.
   - Fixtures with `audio_sync: false` are never written by Aim (hypothesis: same meaning as for nodes; check how the node code treats them and mirror it).
   - No stuck channels: when Aim turns off or the fixture is removed, nothing may keep being written.
   - QLC+ edit adoption / held channels must not mistake Aim-written channels for external edits (find `engine_channel_keys()` or its equivalent and include the Aim channels, or explain why not needed).
G6. Mobile and desktop must both work. Pointer events only (mouse + touch + pen). Respect `prefers-reduced-motion`.
G7. Do not add dependencies. numpy is already used by app.py.
G8. If anything here conflicts with the real code, STOP and ask. Do not invent APIs, files, config keys or function names. Grep first.
G9. localStorage (if used) must be wrapped in try/catch.
G10. Do not touch real hardware assumptions. QLC+ output and real moving heads cannot be tested in your sandbox. Say so in the final report.

---

# PART A: AIM MODE

## A.0 What the user wants (their words)

"A mode where all the moving lights are pointing straight at a user-selected location via a mouse click onto a new blank 2D canvas box representing the stage, or continuously moving the light to point at the moving user cursor, to create a very awesome exciting lighting effect."

So:
1. A new blank 2D box = the stage seen from ABOVE (plan view).
2. Click mode: click a spot, ALL moving heads swing and point at that spot.
3. Follow mode: heads keep pointing at the cursor while it moves over the box.
4. It must look and feel exciting: smooth glide (not robotic jumps), live beams drawn on the canvas.

## A.1 Facts already known (verify before relying on them)

- Fixture modes: `FIXTURE_CHANNEL_WIDTHS = {"RGB":3,"DRGBW":5,"MOVING":7}`.
- MOVING layout (nodegraph.py `fixture_channels_from_values`, ~line 2221): base = `(universe-1)*512 + start_addr`, channels in order: pan, tilt, dimmer, R, G, B, white. Pan and tilt are 8-bit ONLY (no fine channels).
- Fixture dict keys: id, label, universe, start_addr, mode, truss_id, x (0..1), y, audio_sync. Trusses: `{"id","label","y"}`; default Back Truss y=0.12, Front Truss y=0.29, max y 0.62.
- Engine pan/tilt today (`current_look_values`): pan around 128 swinging with `mh_pan_range`, tilt around 140 swinging with `mh_tilt_range`.
- Existing manual tester presets in static/index.html (~line 2041): Center (128,128), Left (64,150), Right (192,150), Down (128,230). (hypothesis) This suggests: pan 128 is straight ahead, tilt about 230 is straight down, tilt about 150 is roughly horizontal toward the front.
- `build_engine_updates(now, phase)` returns `[]` when `state.audio_enabled` is false. Aim must NOT depend on audio being on (see A.3 step 3).
- 8-bit pan over about 540 degrees is about 2.1 degrees per step. At 5 m throw that is about 18 cm per step. Follow mode will look slightly stepped. Smoothing helps. Do NOT change the channel layout to add fine channels.

## A.2 Plan-view geometry (all defaults are hypotheses, all configurable)

Canvas coordinates: u = 0..1 left to right, v = 0..1 top to bottom. TOP = back wall / upstage. BOTTOM = audience.

Config (new section `aim`, loaded with the same helpers used for other numeric config such as `finite_float`, clamped, defaults applied when missing so old config.json files keep working):

```
aim.stage_width_m      8.0
aim.stage_depth_m      6.0
aim.truss_height_m     4.5
aim.glide_sec          0.25   # time constant of the exponential smoothing
aim.max_speed_deg_s    300    # hard cap on head speed (protects motors, avoids whiplash)
aim.release_sec        1.0    # blend time back to engine motion when Aim turns off
aim.follow_hold        true   # keep last point when pointer leaves the canvas
```

Head plan position: x = fixture `x` (0..1 across the stage). Depth: from its truss row. (hypothesis) `plan_v = 0.10 + 0.40 * clamp(truss.y / 0.62, 0, 1)`, so Back Truss sits near the top and Front Truss lower, both still upstage of the middle. If the fixture has no truss, use `plan_v = 0.15`. Allow an optional per-fixture override `aim.plan_v` / `aim.plan_u` if present (do not build UI for dragging heads in v1).

World metres: head = `(hx, hz, H)` with `hx = (plan_u - 0.5) * W`, `hz = plan_v * D`, `H = truss_height_m`. Target on the floor = `(tx, tz, 0)` with `tx = (u - 0.5) * W`, `tz = v * D`.

Angles:
- `dx = tx - hx`, `dz = tz - hz` (dz positive toward the audience)
- `pan_deg = degrees(atan2(dx, dz))`; 0 = toward the audience, positive = toward canvas-right
- `r = hypot(dx, dz)`; `tilt_from_down_deg = degrees(atan2(r, H))`; 0 = straight down, 90 = horizontal

Per-fixture calibration (stored as optional `aim` sub-dict on the fixture, with these defaults; hypotheses until the user tests real heads):

```
pan_center_byte        128
pan_total_deg          540     # degrees covered by 0..255
tilt_down_byte         230     # byte value when the head points straight down
tilt_total_deg         270     # degrees covered by 0..255
invert_pan             false
invert_tilt            false
```

Byte conversion:
- `pan_byte  = pan_center_byte + s_pan * pan_deg / (pan_total_deg/255)`, `s_pan = -1 if invert_pan else +1`
- `tilt_byte = tilt_down_byte  - s_tilt * tilt_from_down_deg / (tilt_total_deg/255)`, `s_tilt = -1 if invert_tilt else +1`
- clamp both to 0..255, round to int AFTER smoothing.
- If the wanted pan would need more than the head's range, clamp (do not wrap in v1).

## A.3 PHASE 1: backend (STOP when done)

1. INVESTIGATE (no edits): read `dmx_loop`, `build_engine_updates`, `apply_manual_channels`, the blackout path, `engine_channel_keys()` (or equivalent), how fixtures are validated and saved, how WS messages are dispatched (`set_channels`, `set_node_graph`), and the snapshot builder. Report in 5-8 lines: exactly where an extra "aim layer" fits, and what the DMX loop sends when audio is OFF.
2. Create `aim.py` (pure, no I/O, no app imports):
   - `plan_position(fixture, trusses, cfg) -> (u, v)`
   - `aim_bytes(head_pos, target_uv, cal, cfg) -> (pan_byte_float, tilt_byte_float)`
   - `class AimSmoother`: per-fixture state, `step(target_pan, target_tilt, dt, glide_sec, max_speed_deg_s, cal) -> (pan_float, tilt_float)` using exponential smoothing then a per-frame step cap (convert deg/s to bytes/s using the calibration). First sample after activation starts FROM the head's current engine/last pan/tilt if known, otherwise jumps (hypothesis: acceptable, but prefer starting from the live value).
   - `class AimState`: mode `off|click|follow`, target (u, v) clamped 0..1, `release` blend 0..1 ramp using `release_sec`.
3. Wire into `app.py` with the smallest possible change:
   - The Aim layer produces updates ONLY for pan and tilt channels of MOVING fixtures (never dimmer or colour). Dimmer/colour keep coming from the engine, nodes, QLC+ scene or manual faders, so beams stay audio reactive.
   - Order: engine/nodes updates, then Aim overrides pan/tilt, then `apply_manual_channels` (manual still wins), then blackout handling as today.
   - Aim must work when audio is OFF (user may light the heads with the manual dimmer or a QLC+ scene). Check what the DMX loop does with empty engine updates and make Aim still send pan/tilt while active. It must NEVER send while blackout is on.
   - While Aim is active, node graph and engine Pan/Tilt for those fixtures are overridden. This is intended. Document it in a code comment and in the UI later.
   - When Aim turns off: ramp the blend from Aim values back to engine values over `release_sec` (if the engine is not producing pan/tilt, just stop writing after the ramp). No stuck channels.
   - Aim mode is NEVER persisted. Server start = Off.
4. WS message `set_aim` with fields `mode` (`off|click|follow`), `u`, `v`. Validate: mode in the allowed set, u/v finite numbers (reject NaN/inf/strings), clamp to 0..1, ignore unknown extra fields, never crash the socket on bad input. A reply is not required. Include `aim: {mode, u, v}` in the snapshot so reconnecting or second browser tabs show the real state. (Prefer NOT adding it to the 30 Hz telemetry.)
5. Config defaults + the optional per-fixture `aim` sub-dict must survive config save/load/upload round trips and the existing fixture validation. Old configs without them must load unchanged.
6. Tests `test_aim.py` (stdlib unittest, same style as the other tests):
   - head directly above target -> tilt byte equals `tilt_down_byte`
   - target left/right of the head -> pan bytes symmetric around `pan_center_byte`
   - `invert_pan` / `invert_tilt` mirror the result
   - clamping at 0 and 255
   - smoother never exceeds `max_speed_deg_s`, converges to the target, `dt = 0` is safe
   - `set_aim` validation rejects NaN, inf, strings, huge numbers
   - layering: manual channel beats Aim; blackout beats Aim; `audio_sync:false` fixture untouched; non-MOVING fixtures untouched; Aim off writes nothing
7. VERIFY: run the full existing test commands and the new tests. Report counts.

STOP after Phase 1. Report: files changed, tests, anything uncertain (especially the audio-off behaviour and the layering point you chose).

## A.4 PHASE 2: Aim tab UI (STOP when done)

1. INVESTIGATE how the Nodes tab was added (tab bar markup, `activateTab`, hash routing, `#tabIndicator` sliding highlight, `section.tab-panel[data-tab-panel=...]`, `body.layout-compact`). Copy that pattern exactly.
2. Add a tab "Aim" (target icon, consistent with the other icons) placed between Stage and Audio (my call; easy to move). `#aim` hash must work. The sliding tab indicator must still measure correctly with one more tab, including on narrow screens.
3. Panel layout (desktop: canvas left, controls right; narrow/compact: canvas on top, controls below):
   - Mode switch (segmented control): Off | Click | Follow. Default Off.
   - The canvas: a square-ish "blank stage box" that keeps the stage aspect ratio (`stage_width_m : stage_depth_m`), DPR-aware, resized with ResizeObserver, `touch-action: none`, crosshair cursor while Click/Follow is active.
   - Controls: Glide (0.05..1.0 s), Max speed (30..720 deg/s), a "Release now" button (same as mode Off), and the Calibrate section from step 6.
   - One-line hint under the canvas, plain wording: "Click to aim every moving head. Follow mode tracks your cursor." No long paragraphs.
4. Canvas drawing (use the app's existing palette variables; only draw while the Aim tab is visible and the page is not hidden; one requestAnimationFrame loop that stops otherwise):
   - Dark floor, faint 1 m grid, stage outline, small muted labels "Back" (top) and "Audience" (bottom).
   - Dashed truss lines at each truss row's plan position.
   - Each moving head: small circle at its plan position with its short label.
   - Live beam: a thin line (or very narrow gradient wedge) from each head to the TARGET, tinted with the head's live colour and brightness (reuse the existing `getFixtureTelemetry(fx)` or the live channel data; if a head is dark use a faint grey line).
   - Optional but nice: a small dot per head showing where it is ACTUALLY pointing (forward kinematics from the live pan/tilt bytes), so the glide lag is visible.
   - Target marker: ring + crosshair; on click a short ripple (about 400 ms, skipped under reduced motion).
   - Follow mode: a short fading trail of the last positions (about 400 ms).
5. Interaction:
   - Click mode: `pointerdown` and drag set the target.
   - Follow mode: `pointermove` over the canvas sets the target, no click needed; with `follow_hold` true the last point is kept when the pointer leaves. Touch: dragging counts as moving.
   - Send `set_aim` at most 30 times per second (coalesce to the latest value, always send the final position). Send `{mode:'off'}` on tab leave? NO: leaving the tab must not turn Aim off (the user may want the effect running while they use other tabs). Instead show a small "Aim active" pill in the existing top status area ONLY if that is trivial; otherwise skip it.
   - `Esc` while the Aim tab is focused sets mode Off.
   - On reconnect, apply the snapshot's `aim` state to the UI.
6. Calibrate section (inside the Aim tab, collapsed by default): for the selected moving head: pan center byte, tilt-down byte, invert pan, invert tilt, plus two test buttons: "Point straight down" (sets the target directly under that head) and "Point at stage centre". Edits write the fixture's `aim` sub-dict through the same path other fixture edits use. Label the defaults honestly: "Defaults are a starting guess. Test with a real head."
7. Tests: Playwright with a mocked WebSocket (the repo or earlier work already uses `route_web_socket`; reuse that style if present):
   - click on the canvas sends one `set_aim` with the right normalized u, v
   - follow mode sends throttled messages (assert at most about 30/s) and the last one is the final position
   - tab indicator still lands on the right tab after adding the tab
   - no console errors; rAF loop stops when switching away
   - canvas is not blank (sample pixels)
8. VERIFY: run all existing tests + new tests + Playwright.

STOP after Phase 2. Report what you could not test (real heads, QLC+ output).

---

# PART B: EQ SPECTRUM VISUALIZER (FL Studio style)

## B.0 What the user wants

"An audio EQ visualizer kinda like in FL Studio, maybe add it in our Audio page." Reference = the Fruity Parametric EQ 2 window in their screen recording.

## B.1 What the reference looks like (I watched it; you cannot)

- Dark navy/teal panel, very faint grid. Vertical lines at the log-frequency steps, horizontal lines at dB steps.
- One smooth FILLED mountain (not bars): semi-transparent grey-blue fill, a thin lighter outline on top (about 1.5 px, light grey with a slight blue tint). It shows fine detail: broad bass hump on the left, narrow sharp peaks in the mids, a gentle fall toward the highs and a steep drop near the top of the range.
- Log frequency axis along the bottom in a dark strip, labels like 20, 50, 100, 200, 500, 1k, 2k, 5k, 10k.
- dB scale at the right edge.
- A strip of band names along the top (SUB, BASS, LOW MID, MID, HIGH MID, PRS, TREBLE) as thin boxes.
- Motion is fluid: fast attack, slower release, no blockiness.
- Do NOT copy FL's EQ handles, knobs, plugin title bar or logo. This is only the analyzer part.

Our version keeps the app's own dark palette and accents but follows that analyzer look. The top strip shows the app's real three reactive bands (Bass / Mid / High) in the same colours as the meters (rose / emerald / sky), their widths from the configured band Hz ranges (`bass_hz`, `mid_hz`, `high_hz` in state/config; verify names and that the snapshot exposes them). Make each band's strip/tint brighten slightly with that band's live meter value. That ties the picture to what the lights are doing.

## B.2 Facts already known (verify)

- Audio thread (app.py ~1875-2000): loopback `rate` 48000 (fallback 44100), `block_size` 1024 (so only about 47 Hz per FFT bin: too coarse for bass), computes `spectrum = np.abs(np.fft.rfft(mono * window))` only when `rms >= noise_gate`, then only band MEANS are used. No per-bin data leaves the thread.
- Telemetry (`telemetry_loop`, ~line 2192) is a 30 Hz broadcast to all clients, JSON. Meter values are zeroed when `audio_enabled` is false on purpose, so idle tabs are not woken. Keep that property.
- Client: `updateMeter()` only writes full meters while `activeTab === "audio"` and the page is visible. Same pattern for the new canvas.
- Audio panel: `section#tab-audio` -> `.audio-panel` -> `.audio-scroll` -> `.meters` grid, then `.audio-groups`.

## B.3 PHASE 3: EQ backend (STOP when done)

1. INVESTIGATE (no edits): audio thread loop, `ConnectionManager`, the WS message dispatch, the telemetry loop, how `state` is shared with the audio thread. Report in 5 lines where the new pieces go.
2. New `spectrum.py` (pure, numpy only):
   - `compute_spectrum_bins(samples_mono, sample_rate, n_bins=96, min_hz=20, max_hz=20000, floor_db=-90.0, tilt_db_per_oct=3.0) -> list[int]` (length `n_bins`, ints 0..255, where 0 = `floor_db` and 255 = 0 dBFS).
   - Use a LONGER window than the existing 1024 block: keep a ring buffer of the last 4096 mono samples (new variable in the audio thread; do not change the existing 1024 analysis). Hann window, `rfft`, magnitude normalised so a full-scale sine is about 0 dB (divide by `N/4`).
   - Log-spaced bin edges from `min_hz` to `min(max_hz, 0.98*Nyquist)`. For each bin take the MAX magnitude of the FFT bins inside it (keeps the sharp FL-style peaks). When the bin is narrower than one FFT bin (low bass), interpolate the dB curve at the bin centre instead of leaving gaps (`np.interp` on dB).
   - Spectral tilt compensation: `+tilt_db_per_oct * log2(f / 1000)` dB (hypothesis: about +3 dB/oct gives a pleasant balanced look; keep it a config value).
   - Clip to the floor/ceiling, convert to ints.
3. Config under `audio.spectrum` (defaults, clamped, old configs unaffected): `bins` (default 96, clamp 32..160), `tilt_db_per_oct` (3.0), `floor_db` (-90).
4. Audio thread: compute bins ONLY while `state.spectrum_wanted` is true. When `rms < noise_gate`, publish the floor (all zeros) so the picture decays. Assign the result to `state.spectrum_bins` as ONE atomic assignment of an immutable value (tuple or list never mutated afterwards). Measure the extra cost per block with `time.perf_counter()` once in a quick local test and report it in the final report. It must stay well under the block duration.
5. WS message `set_spectrum {enabled: bool}`: per-connection subscription kept in the connection manager (a set of websockets). On disconnect remove it. `state.spectrum_wanted = bool(subscribers)`. Validate input, ignore bad input.
6. Telemetry: add key `spectrum` (list of ints) ONLY when `spectrum_wanted` and `audio_enabled`. Skip the key when the new bins equal the last sent bins (silence must not keep idle tabs awake). Never add it when nobody subscribed, so the existing telemetry payload and tests are unchanged. Also expose `spectrum_cfg` (bins, min/max Hz, floor_db) once in the snapshot so the client can label axes consistently.
7. Tests `test_spectrum.py`: 1 kHz sine -> loudest bin within +-1 bin of the expected 1 kHz position; 100 Hz sine lands in the bass region (checks low-end interpolation); silence -> all zeros; output length equals `bins`; values ints in 0..255; 44.1 kHz input works and the top edge respects Nyquist; NaN or empty input does not crash. Plus a test that telemetry has no `spectrum` key with no subscribers (use whatever pattern existing tests use for telemetry, or test the small helper that builds the payload).
8. VERIFY: all existing tests + new tests.

STOP after Phase 3.

## B.4 PHASE 4: EQ canvas on the Audio tab (STOP when done)

1. Add a card at the TOP of the Audio panel (above `.meters`): heading "Spectrum", then the canvas. Height about 220 px desktop, about 160 px compact/mobile. Use the same card styling as `.meter-box`/`.control-group`.
2. Subscription: when the Audio tab becomes visible AND the page is visible, send `set_spectrum {enabled:true}`. Send `{enabled:false}` when leaving the tab, when the page is hidden, and rely on server cleanup on disconnect. On reconnect, re-send if the tab is still the Audio tab.
3. Drawing (single rAF loop that only runs while the Audio tab is visible; DPR-aware; ResizeObserver):
   - Panel: dark navy-teal gradient (about #0d1a21 to #0a1218, my guess; adjust to look good with `--panel`), faint grid (vertical at 20/50/100/200/500/1k/2k/5k/10k Hz, horizontal every 15 dB), labels in a bottom strip (small, muted, mono font already used by the app) and dB labels at the right.
   - Client smoothing per frame, frame-rate independent: `k = 1 - exp(-dt/tau)` with attack tau about 35 ms and release tau about 180 ms (guesses; tune by eye). Then a light 3-tap spatial smoothing `[1,2,1]/4` across neighbouring bins.
   - Mountain path: smooth curve through the points (quadratic curve through midpoints is enough). Fill with a vertical gradient (about `rgba(148,176,196,0.34)` at the top fading to `0.06` at the bottom), outline about 1.5 px `rgba(205,222,232,0.9)`.
   - Top band strip: three tinted regions for Bass / Mid / High at their configured Hz ranges, colours rose/emerald/sky, low alpha, brightening a little with the live band meter value (`latestMeters`).
   - Hover: a thin vertical line with a tiny tooltip "1.2 kHz  -34 dB" (frequency from the x position, dB from the displayed value). Pointer events, works on touch drag too.
   - Optional toggle chip "Peaks": thin falling peak-hold line (hold about 600 ms, fall slowly). Default OFF (the reference has none). Remember the choice in localStorage with try/catch.
   - Audio off or no data: draw the grid plus a centered muted hint "Audio is off. Turn it on in the top bar." Do not run a hot animation loop for an empty picture.
   - Reduced motion: still show live data (it is information), but skip the peak-fall animation and use a longer release tau.
4. Do not change the meters, envelope controls or any existing Audio behaviour.
5. Tests (Playwright with mocked WS): send synthetic telemetry with a `spectrum` array; assert the canvas is not blank (pixel sampling in the plot area), `set_spectrum true` is sent on entering the Audio tab and `false` on leaving, no console errors, draw loop count (expose a harmless `window.__eqDraws` counter or measure rAF callbacks) stops growing on other tabs.
6. VERIFY: all tests + manual check list for the user: play music, open Audio tab, picture moves; switch tab, loop stops (CPU idle); turn audio off, hint appears.

STOP after Phase 4.

---

## Final report format (after each phase)

Files changed with one line each; test commands and results (counts); what you could NOT test; anything you guessed (list each guess); proposed next step.

## Out of scope for this spec (ask the user before doing any of it)

Dragging heads on the plan canvas to set their position; spread/fan modes (heads aim at offset points around the cursor); presets such as figure-eight sweeps; 16-bit fine pan/tilt; persisting Aim between restarts; recording or exporting the spectrum.
