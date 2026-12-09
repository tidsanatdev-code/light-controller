# Node tab: build spec for Light Controller

Audience: Opencode (a coding agent). Read this whole file before doing anything.
Project: Python app (`app.py`, FastAPI) with a single-file web UI (`static/index.html`).
The user runs it on Windows (`python .\app.py`, Python 3.14). QLC+ and audio devices are
NOT available while tests run, so tests must never need them.

## 0. How to work

1. Work ONE phase at a time (section 10). After a phase: run the tests, write a short report,
   then STOP and wait for approval. Never start the next phase on your own.
2. Before editing anything, read the code you will touch. Do not invent functions, files or
   library APIs. If this spec and the code disagree, stop and tell me, do not guess.
3. Smallest change that does the job. Do not refactor, rename or reformat unrelated code.
   Exactly two refactors are allowed, both described in section 4.3: (a) move the "build engine
   updates" lines of `dmx_loop` into a function `build_engine_updates`, and (b) extract
   `current_look_values` from `compute_fixture_channels`. Behaviour with Nodes OFF must be unchanged.
   Do not touch: Stage, Audio, Scenes and Desk UI code, the QLC+ bridge (polling, adoption,
   hold logic), the blackout handlers, the service worker logic, existing test expectations.
4. No new Python dependencies (httpx and TestClient are NOT available; test route functions by
   calling them directly, like the existing service-worker tests do). No build step (no npm
   install in the project, no bundler).
5. If something is ambiguous or a step looks wrong, stop and ask. A question is cheaper than a
   wrong guess.
6. Write tests first for pure logic (the engine), with expected values written as literals BEFORE the
   code exists (never derive an expected value by running the code under test). Tests must run with
   `python -m unittest test_nodegraph` (stdlib only: no soundcard, fastapi or QLC+ needed) and
   `python -m unittest test_manual_channels` (existing; it imports `app`, so soundcard, numpy, fastapi
   and uvicorn must be installed, as they already are on the user's machine; no audio device or QLC+
   is needed). Both must pass.

## 1. What we are building

A new tab called "Node", placed between Desk and Settings. It is a Blender-style node editor
(like shader or geometry nodes). The user wires nodes together to change how the lights
behave while the show is running. Typical uses: flash on the beat, strobe while a button is
held, ping-pong between left and right, chases, colour changes with a Color Ramp, bursts when
the bass returns after a quiet part.

The graph RUNS IN PYTHON (inside the DMX loop). The browser is only the editor. The lights
must keep working if the browser tab is closed or in the background.

## 2. Rules that must never break

R1. Position: the tab sits between Desk and Settings. Tab id `node`, label "Node".
    TAB_ORDER becomes `["stage","audio","scenes","desk","node","settings"]`, so the number
    keys are 1-6 (Settings becomes 6). Update the Shortcuts text in Settings ("1 - 6").
R2. Signal flow when Nodes are ON: audio -> node graph -> manual faders -> QLC+.
    When OFF: audio -> existing "current look" -> manual faders -> QLC+ (exactly as today).
R3. Nodes are OFF when the app starts. They turn on only when the user switches them on, or if
    config.json says `"nodes": {"enable_on_start": true}`. The on/off switch itself is NOT
    saved. `enable_on_start` is read ONLY at startup, never inside `apply_config_dict` (uploads call
    that with `initial=False`). Uploading a config while running must not change the running state.
R4. First run (no nodes.json): the starter graph is `Current Look -> Light Output (target
    all)` with all five outputs connected. With Nodes ON and the starter graph, the DMX
    output must be byte-identical to today's output (golden test, section 10 Phase 1).
R5. Faders stay AFTER the nodes: `apply_manual_channels(...)` is unchanged, so a moved fader
    still overrides the nodes on that channel.
R6. Blackout always wins. Node output is produced only inside the existing
    `if state.audio_enabled:` branch of `dmx_loop`. Do not edit the blackout handlers. Do not
    flip the node on/off switch from blackout. After output is restored, the node show returns.
R7. Faults: if the graph fails to evaluate (exception, or too slow), fall back to the current
    look for that frame, show the error in the Node tab, and keep using the current look until
    the next successful graph apply or the next on/off toggle (latched fault, no flapping).
R8. Flash safety: flashing is limited to `nodes.max_flash_hz` (default 3.0) per second. See
    section 8. The limit can only be raised or disabled by editing config.json and RESTARTING.
    It is read at startup only. A config upload must not change it: `apply_uploaded_config` keeps
    the running `nodes` section and ignores any `nodes` key in the uploaded file. No UI control
    changes it. Print one log line at startup if the limit is above 3 or disabled.
R9. No user code is ever executed. No `eval`, `exec`, `compile`, no expression strings, no
    dynamic imports. Graph JSON comes from the browser, so treat it as untrusted: strict
    validation, unknown node types rejected, every number clamped and checked finite.
R10. A fixture that no Light Output node targets is DARK (dimmer 0) while Nodes are ON. Do not
    leave it holding its last value.
R11. Fixtures with `audio_sync: false` are never written by nodes (same as today).
R12. Node output goes through the existing `qlc.set_channels(...)` path unchanged, in the same
    `frame_lock` block as today. Do not bypass its pacing. Do not mark node-generated channels
    as manual channels.

## 3. Files and architecture

New files:
- `nodegraph.py`  pure engine. Must NOT import `app`. No network, no soundcard, no fastapi.
                   Only stdlib. File I/O only in two small helpers (`load_graph_file`,
                   `save_graph_file`) that take a path argument. It contains: the catalog,
                   `compile_graph`, `CompiledGraph`, `FlashGuard`, `RAMP_PRESETS`, and a
                   `NodeRuntime` class that owns everything the app needs (enabled flag, fault,
                   compiled graph, `graph_rev`, guard, last frame time, debounced save, `flush()`).
                   `RigState` holds one `NodeRuntime`; app.py stays thin.
- `test_nodegraph.py`  tests for the engine and `NodeRuntime`, with a fake clock and a seeded RNG.
- `nodes.json`   the user graph: the graph JSON of section 4.1 itself (its `version` field is the
                   schema version, currently 1). Written atomically (write `nodes.json.tmp` then
                   `os.replace`). Do NOT create it at startup; write it only after the first successful
                   change. If the file is corrupt: copy it to `nodes.json.bak`, load the starter graph,
                   and show an error banner in the Node tab.
- `static/vendor/litegraph.min.js`, `static/vendor/litegraph.css`, `static/vendor/LICENSE-litegraph.txt`
                   plus `static/vendor/README.txt` (version, source, SHA-256, date).

Changed files (keep diffs small):
- `app.py`: glue only (section 4.3). Plus a vendor-file route (section 9.1).
- `static/index.html`: tab button, tab panel, CSS, JS (Phase 3).
- `test_manual_channels.py`: a few tests for the glue only.

app.py facts verified against the current repo (re-check before editing):
- `dmx_loop()` builds `updates` from `compute_fixture_channels(fx, idx, phase)` for fixtures
  with `audio_sync`, then `apply_manual_channels`, `drop_held_channels`, then
  `qlc.set_channels(updates)` inside `async with qlc.frame_lock`. DMX_FRAME_SEC = 0.022.
- `RigState.engine_channel_keys()` calls `compute_fixture_channels` to learn which channels the
  engine drives. Keep it working (the node engine drives the same channel set per fixture).
- Fixture modes and widths: `FIXTURE_CHANNEL_WIDTHS = {"RGB": 3, "DRGBW": 5, "MOVING": 7}`.
  Channel layouts (from `compute_fixture_channels`): RGB = r,g,b (each multiplied by dim);
  DRGBW = dim,r,g,b,w; MOVING = pan,tilt,dim,r,g,b,w. Global channel = (universe-1)*512 + addr.
- `DEFAULT_CONFIG` is deep-merged with config.json (`deep_merge`), so a missing `nodes` key is fine.
- There is NO static file mount. Only `/` and `/sw.js` are served. See section 9.1.
- `ui_hub.broadcast(...)`, `get_full_snapshot()`, and the `mtype` branches in `dashboard_ws`
  are the existing message patterns. Follow them.

## 4. Data model, messages, glue

### 4.1 Graph JSON (the only format; server is the source of truth)

```
{"version": 1,
 "nodes": [ {"id": 1, "type": "input.audio", "x": 40, "y": 60, "params": {}} , ... ],
 "links": [ {"from": [1, 4], "to": [5, 0]} , ... ]}      // [node_id, slot_index]
```
- Slot types: `float` and `color` (color = 3 floats r,g,b, each 0..1).
  A float output may feed a color input (becomes grey r=g=b). A color output may NOT feed a
  float input (reject; use Separate RGB). Anything else is a type error.
- Each input accepts at most one link. Outputs may fan out.
- Unlinked input: use `params[<input key>]` if present, else the catalog default. An input and a
  param never share a key: where a node needs an editable unlinked value, it is the input's own
  `params[<input key>]` (for example the `rate` value of Strobe's `Rate` input). The catalog marks
  such inputs `"widget": true` so the UI shows a number box for them.
  EXCEPTION: `output.light` inputs have no defaults; unlinked means "do not touch" (section 6).
- Limits: 128 nodes, 512 links, ids are ints 1..100000. Graph JSON over 256 KB is rejected.
- No cycles. On a cycle, reject the graph with an error naming the nodes.

### 4.2 Messages (WebSocket `/ws`)

`graph_rev` is a runtime counter, +1 on every successful `set_node_graph` (not on param changes).

UI -> server:
- `{"type":"set_node_graph","graph":{...}}`  structural edits (add, delete, link, move). Saved to disk
  immediately on success.
- `{"type":"set_node_param","id":3,"key":"decay","value":0.2}`  live knob changes. Validate and clamp;
  update BOTH the stored graph JSON and the compiled node in place (no recompile, no `graph_rev` change);
  save to disk debounced (1 s). The sender gets nothing back on success.
- `{"type":"set_nodes_enabled","enabled":true}`
- `{"type":"get_node_graph"}`  asks for the current graph.
- `{"type":"node_button","id":7,"down":true}`  (Phase 2). Held buttons are released when a graph is
  replaced and when the last client disconnects (use `ui_hub`'s client list).
Server -> UI:
- `{"type":"node_graph_result","ok":true|false,"error":"...","graph_rev":N}` to the SENDER only, for
  `set_node_graph` and for an invalid `set_node_param`.
- On a successful `set_node_graph`, to every OTHER client: `{"type":"node_graph_changed","graph_rev":N}`.
  On a successful `set_node_param`, to every other client: `{"type":"node_param","id","key","value"}`.
- `{"type":"node_graph","graph":{...},"graph_rev":N}` in reply to `get_node_graph`.
- `get_full_snapshot()` gains `"nodes": {"enabled", "fault", "guard_active", "graph", "graph_rev",
  "catalog", "max_flash_hz"}`, used for the initial load. The catalog (node types, slots, params,
  defaults, ramp presets) is defined once in `nodegraph.py`; the UI builds its node types from it so the
  two cannot drift.
- Telemetry gains only small fields: `nodes_enabled`, `nodes_fault` (string or null), `nodes_guard`
  (bool). Never send the graph in telemetry. Never broadcast the full snapshot for a node edit.
Robustness: every new branch in `dashboard_ws` wraps its work in its own `try/except`. The outer handler
closes the socket on any exception, so a bad graph must NEVER reach it. On `GraphError` or any bad field,
reply `node_graph_result` with `ok:false` and a clear message. A rejected graph never replaces the running one.

### 4.3 app.py glue

- `DEFAULT_CONFIG["nodes"] = {"enable_on_start": False, "max_flash_hz": 3.0}`.
- `RigState.__init__` creates `self.nodes = NodeRuntime(...)`: loads `nodes.json` (or the starter
  graph), compiles, and applies `enable_on_start`. This is the only place `enable_on_start` is read.
  Add `self.beat_count: int = 0` to `RigState`.
- `apply_uploaded_config` keeps the running `nodes` config section: after the `deep_merge`, set
  `merged["nodes"] = copy.deepcopy(self.config.get("nodes", DEFAULT_CONFIG["nodes"]))`, so an upload
  neither resets nor changes it, and the value written to disk is the running one. (Today an uploaded
  file without a `nodes` key would silently reset it.) `persist_runtime_to_config` needs no change: it
  mutates `self.config` in place, which keeps the `nodes` section.
- Allowed refactor (a): replace these lines in `dmx_loop`
  ```
  updates = []
  if state.audio_enabled:
      for idx, fx in enumerate(state.fixtures): ... updates.extend(compute_fixture_channels(...))
  ```
  with `updates = build_engine_updates(now, phase)`. Everything after it (`apply_manual_channels`, held
  channels, `qlc.set_channels`) stays exactly as it is, inside the same `frame_lock` block.
  `build_engine_updates(now, phase) -> list[tuple[int,int]]`:
  1. If not `state.audio_enabled`: return `[]` (blackout and audio-off behave exactly as today).
  2. If `state.nodes` is enabled, has a compiled graph and no fault: try `state.nodes.frame(ctx)`.
     On any exception: latch the fault (`state.nodes.fault = str(exc)`), print `[Nodes] Fault: ...` once,
     and FALL THROUGH to step 3 in the same call, so the lights never freeze.
  3. Otherwise run the existing per-fixture loop with `compute_fixture_channels` and return its list.
  It always returns a FRESH list, because `apply_manual_channels` mutates it in place. Tests call
  `build_engine_updates` directly (the `dmx_loop` `while True` is not testable).
  `ctx` is built by `NodeRuntime`, not by app.py: `now` is passed in; `dt` is `now - last_frame_now`
  clamped to 0..0.25 (0 on the first frame); `look` is `lambda fx, idx: current_look_values(fx, idx, phase)`.
- Allowed refactor (b): extract the maths of `compute_fixture_channels` into
  `current_look_values(fx, index, phase)` in app.py (it reads the global `state`). It returns floats
  `dimmer, r, g, b, white, pan, tilt` where dimmer = dim/255, white = w/255, pan = pan_byte/255,
  tilt = tilt_byte/255 (the pan/tilt bytes after the existing `int()` truncation and clamping), and r/g/b
  are the unrounded `r_mix, g_mix, b_mix`. `compute_fixture_channels` keeps its signature and output and
  calls the same shared code. BEFORE refactoring, copy the current `compute_fixture_channels` verbatim into
  `test_manual_channels.py` as `_legacy_compute_fixture_channels` (golden reference).
- `nodegraph.py` owns `fixture_channels_from_values(fx, values)` (semantic values to DMX channels per
  mode). It uses `round(x * 255)` for dimmer, r, g, b, white, pan and tilt. This reproduces the old bytes
  exactly because dimmer, white, pan and tilt arrive as exact `int/255`. For RGB mode use the already
  rounded dimmer byte: `round(r * dim_byte)`. Unknown modes use the DRGBW layout (as the old code does).
  Global channel = `(universe - 1) * 512 + addr` (reuse the existing helper, do not rewrite it).
- Audio thread: ONE added line, `state.beat_count += 1`, placed immediately after `onset = True`
  (before the `if DEBUG_KICK:` block, so it counts in all modes). Nothing else in the audio thread changes.
  (Phase 2.)
- Lifespan: call `state.nodes.flush()` right after the `yield` in `lifespan`, before the tasks are cancelled,
  so a pending debounced save is not lost.

## 5. Engine semantics (`nodegraph.py`)

- `compile_graph(graph_json, catalog) -> CompiledGraph` validates everything (types, params,
  limits, cycles) and returns a topologically ordered plan. Raises `GraphError` with a clear message.
- `CompiledGraph.frame(ctx) -> list[(global_channel, value)]`. Time comes ONLY from `ctx`
  (`ctx.now` monotonic seconds, `ctx.dt` clamped to 0..0.25), never from the wall clock, so
  tests can use a fake clock. RNG is `ctx.rng` (a `random.Random`), seedable in tests.
- `ctx` also carries: `bass, mid, high, beat, presence`, `beat_count`, `fixtures`, `look(fx, index)`
  callback, `buttons` dict, `max_flash_hz`, `resumed`. `ctx.fixtures` is a list of `(index, fx)` pairs, where
  `index` is the fixture's position in `state.fixtures` (the same index `compute_fixture_channels` gets) and
  `fx` is the existing fixture dict (keys: id, label, universe, start_addr, mode, truss_id, x, y,
  audio_sync). Fixture dicts have NO `index` key. Rebuild the pair list whenever `state.fixtures` is a
  different list object than last frame (`replace_fixtures` swaps it), and drop per-fixture state for
  fixture ids that no longer exist.
- `ctx.resumed` is True on the first frame after the output was paused: the gap since the previous frame
  is over 0.5 s (blackout, audio off, Nodes switched off) or the graph was just applied. On a resumed frame,
  every edge-detecting node and Beat Hit only refreshes its remembered input (and the remembered
  `beat_count`) and outputs 0, so nothing fires falsely. The audio thread keeps counting beats while output
  is paused, which is why this is needed.
- `frame()` returns a NEW list on every call (the caller mutates it).
- Evaluation is per fixture ("fields", like Blender). Nodes that do not depend on the fixture
  (no Fixture or Current Look or per-fixture Random upstream) are evaluated ONCE per frame and
  cached; the rest once per fixture. Memoise per (node, fixture-or-None) per frame so a node
  with several consumers advances its state exactly once.
- Stateful nodes keep state in the compiled graph, keyed by node id (and fixture id when
  fixture-dependent). State is reset when the graph is replaced.
- Only nodes reachable from a Light Output are evaluated.
- Output step: start every audio_sync fixture at the base values (dimmer 0, color white, white 0,
  pan 0.5, tilt 0.5). Apply Light Output nodes in ascending node id. Each one writes ONLY its
  connected inputs for the fixtures it targets, so later outputs layer over earlier ones.
  Then map to channels per mode. Clamp every value to 0..1 and every byte to 0..255.
- Sanitise every float result: NaN or inf becomes 0; clamp to +/-1e6.
- Time budget: if a frame takes more than 8 ms for 10 frames in a row, raise a fault
  ("graph too slow"). Add a `perf_counter` measurement only inside `frame`.
- Speed matters: `frame` runs on the asyncio event loop 45 times a second, next to the DMX send.
  Compile the graph into a flat ordered list of small step objects or closures. In the hot path do
  no string building, no JSON, no catalog lookups, and no per-frame allocation beyond the output list.
  Phase 2 includes a benchmark (see Phase 2 tests). Report the measured numbers.

## 6. Node catalog

Catalog entry shape (defined in Python, sent to UI):
`{"type","title","category","inputs":[{"key","name","type","default","widget":bool}],"outputs":[{"key","name","type"}],"params":[{"key","kind","min","max","default","options"}]}`
Param kinds: `float, int, bool, enum, color, ramp`.

Input defaults (used when an input is unlinked and has no `params` value). Float inputs default to 0.0
except: Fac = 0.5 (ramp, mix, color.mix); Max (clamp) = 1.0; From Max, To Max (map_range) = 1.0;
Mix B = 1.0; Strobe Rate = 2.0; Timer Rate = 2.0; Every Nth and Counter inputs = 0. Color inputs default to
black, except color.mix B = white. `trigger.drop` Level, when unlinked, uses the live Bass value
(the catalog marks it `"default_from": "bass"`).

Trigger semantics (one rule for everything): a signal is "high" when it is above 0.5. A "trigger" is a
RISING EDGE: the input was 0.5 or below at the previous evaluation and is above 0.5 now. Flash, Every Nth,
Counter, Random and every Reset input act on rising edges. Strobe's Enable and Switch-like inputs are
levels. A pulse output is 1 for exactly one frame, then 0.

### Phase 1 (stateless core)
| type | inputs | outputs | params | behaviour |
|---|---|---|---|---|
| `input.current_look` | none | Dimmer, Color, White, Pan, Tilt | none | the existing sound-reactive look for this fixture |
| `input.audio` | none | Bass, Mid, High, Beat, Presence (floats 0..1) | none | live audio values. (Beat Hit is added in Phase 2.) |
| `input.value` | none | Value | value (float) | a constant knob |
| `input.color` | none | Color | color | a constant colour |
| `math.math` | A, B | Result | op (enum), clamp (bool) | ops: add, sub, mul, div, min, max, mod, pow, gt, lt, abs, invert (1-A), sine (0.5+0.5*sin(2*pi*A)), floor, fract. div/mod by 0 give 0; pow of a negative base gives 0 |
| `math.clamp` | Value, Min, Max | Result | none | clamp |
| `math.map_range` | Value, From Min, From Max, To Min, To Max | Result | clamp (bool) | linear remap; From Min == From Max gives To Min |
| `math.mix` | Fac, A, B | Result | none | A*(1-Fac) + B*Fac, Fac clamped 0..1 |
| `color.mix` | Fac, A, B (colors) | Color | blend (enum: mix, add, multiply, screen) | per channel |
| `color.ramp` | Fac | Color, Alpha | stops, interpolation, color_mode, hue_interp | see section 7 |
| `output.light` | Dimmer, Color, White, Pan, Tilt | none | target (enum) | see below |

`output.light` target enum: `all, washes (mode != MOVING), heads (mode == MOVING), left (x < 0.5),
right (x >= 0.5), even (index even), odd`. Unconnected inputs do not touch the value (layering).
At most 8 Light Output nodes. A graph with none is valid and leaves all fixtures dark.

### Phase 2 (time, triggers, shapes, safety). All trigger outputs are float 0 or 1.
| type | inputs | outputs | params | behaviour |
|---|---|---|---|---|
| `input.audio` (extend) | | adds Beat Hit | | 1 for the frame in which `ctx.beat_count` increased, else 0. Never double counts, never misses |
| `input.time` | none | Seconds | none | seconds since the graph was applied |
| `input.fixture` | none | Index, Count, Position X, Position Norm, Even | none | Position X = fixture `x`; Norm = index/(count-1), 0 if one fixture; Even = 1 if index even |
| `trigger.threshold` | Value | Out | threshold, hysteresis | 1 above threshold, 0 below threshold minus hysteresis ("Louder Than") |
| `trigger.every_nth` | Trigger, Reset | Pulse | n (1..32) | pulse on every Nth rising edge |
| `trigger.counter` | Trigger, Reset | Count | none | counts rising edges |
| `trigger.timer` | Rate (Hz, widget, 0.05..10) | Pulse | none | metronome pulse, phase locked to `ctx.now` |
| `trigger.random` | Trigger | Value | per_fixture (bool) | new random 0..1 on each trigger |
| `trigger.drop` | Level (unlinked = live Bass) | Pulse | quiet_level 0.15, quiet_time 1.0, return_level 0.5 | pulse when Level goes above return_level after at least quiet_time below quiet_level |
| `shape.flash` | Trigger | Value | peak 1.0, decay 0.02..2.0 s, curve (linear, exp) | jumps to peak on a rising edge, decays to 0. An edge arriving sooner than 1/max_flash_hz after the last accepted one is ignored (no limit if the guard is disabled) |
| `shape.strobe` | Enable, Rate (Hz, widget) | Out | duty 0.1..0.9 | square wave while Enable is high; the rate is clamped to the flash limit (no clamp if the guard is disabled); phase restarts on enable; Out is 0 when not enabled |
| `shape.wave` | Phase | Out | shape (sine, triangle, saw, square) | phase in cycles, output 0..1 |
| `shape.smooth` | Value | Out | attack, release (s) | slew-limited follower (lag) |
| `color.combine_hsv` | H, S, V | Color | none | H in cycles (wraps) |
| `color.combine_rgb` | R, G, B | Color | none | |
| `color.separate_rgb` | Color | R, G, B | none | |
| `color.hue_shift` | Color, Shift | Color | none | rotates hue by Shift cycles |
| `input.button` | none | Value | mode (hold, toggle) | driven by the on-canvas button (Phase 3 UI) |

Total after Phase 2: about 28 node types. Do not add more without asking.

## 7. Color Ramp (modelled on Blender's Color Ramp)

Node `color.ramp`: input `Fac` (float, default 0.5); outputs `Color` and `Alpha`.
Params:
- `stops`: list of `{"pos": 0..1, "color": [r,g,b] 0..1, "alpha": 0..1}`, 2 to 32 stops.
- `interpolation`: `linear`, `ease` (smoothstep t*t*(3-2t)), `constant`.
- `color_mode`: `rgb` or `hsv`.
- `hue_interp`: `near`, `far`, `cw`, `ccw` (used only when color_mode is hsv).
Rules:
- Stable-sort stops by pos at compile time. Clamp Fac to 0..1.
- Fac below the first stop gives the first stop. Above the last gives the last.
- Two stops at the same pos make a hard edge: at Fac >= pos the later stop wins.
- `constant`: output the stop at or to the left of Fac.
- `hsv`: interpolate H, S, V. Hue path: near = shortest way round, far = longest way, cw = increasing
  hue, ccw = decreasing hue (wrap at 1.0). If one end has saturation 0, take its hue from the other
  end (our choice, avoids odd sweeps). Convert back to RGB.
- Alpha is interpolated linearly regardless of mode.
Built-in presets live in Python as `RAMP_PRESETS` in `nodegraph.py` (they are sent in the catalog; the UI
menu and the recipes both use them). All use `interpolation: linear`, `color_mode: rgb`, alpha 1:
- Rainbow: red (1,0,0) at 0; yellow (1,1,0) at 1/6; green (0,1,0) at 2/6; cyan (0,1,1) at 3/6; blue (0,0,1) at 4/6;
  magenta (1,0,1) at 5/6; red (1,0,0) at 1.
- Fire: black (0,0,0) at 0; red (1,0,0) at 0.4; orange (1,0.5,0) at 0.7; yellow (1,1,0) at 0.9; white (1,1,1) at 1.
- Ice: deep blue (0,0,0.3) at 0; cyan (0,0.8,1) at 0.5; white (1,1,1) at 1.
- Sunset: purple (0.3,0,0.5) at 0; red-pink (1,0.1,0.3) at 0.4; orange (1,0.5,0) at 0.75; pale yellow (1,0.9,0.4) at 1.
- Red to Blue: red (1,0,0) at 0; blue (0,0,1) at 1.
- Black to White: black at 0; white at 1.
Usage recipes (also used as examples):
- Fixture.Position X -> Fac: a rainbow across the rig.
- Time -> Math (mod 1) -> Fac: colours cycle over time.
- Audio.Bass -> Fac: colour follows the bass.
Tests. Write these expected values into the test file as literals first (they come from the formulas above,
not from running the code):
- Red-to-Blue, linear, rgb: Fac 0 gives (1,0,0); 0.25 gives (0.75,0,0.25); 0.5 gives (0.5,0,0.5);
  0.75 gives (0.25,0,0.75); 1 gives (0,0,1); Fac -1 gives (1,0,0); Fac 2 gives (0,0,1).
- Same ramp with `ease`: Fac 0.25 gives (0.84375, 0, 0.15625); Fac 0.5 gives (0.5,0,0.5).
- Same ramp with `constant`: Fac 0.99 gives (1,0,0); Fac 1 gives (0,0,1).
- Hard edge: stops red at 0.5 and blue at 0.5 (plus black at 0 and white at 1): Fac 0.49 is on the
  black-to-red segment, Fac 0.5 is exactly blue.
- Unsorted input stops give the same result as sorted ones.
- hsv between red (hue 0) and blue (hue 0.6667) at Fac 0.5: `near` gives magenta (1,0,1); `far` gives green
  (0,1,0); `cw` gives green (0,1,0); `ccw` gives magenta (1,0,1). (Use a tolerance of 1e-3.)
- hsv with a grey end (white to red): hue comes from the red end all the way, so Fac 0.5 gives (1,0.5,0.5).
- 32 stops accepted; 33 stops rejected; 1 stop rejected; a stop with pos 1.5 or a NaN colour rejected.

## 8. Flash safety (Phase 1 for the guard, Phase 2 for the Flash and Strobe clamps)

- `nodes.max_flash_hz` (default 3.0), read once at startup (R8). Parse it with a dedicated function, NOT
  `finite_float` (which would turn None into the default): a number above 0 is the limit; `0`, `null` or
  `false` disables the guard (`flash_limit = None`); a negative number or text falls back to 3.0 with a
  `[Nodes]` warning. Everything that divides by the limit must handle `None` (treat it as "no limit").
  `shape.strobe` clamps its rate to it and `shape.flash` ignores triggers that come too soon (Phase 2).
- The guard ships in Phase 1 because Phase 1 already has nodes that can flash fast (for example
  Audio.Beat into Math gt into Dimmer reaches about 8 per second).
- `FlashGuard` per fixture runs after node evaluation, on luminance
  L = dimmer * max(r, g, b, white) in 0..1 (for RGB-mode fixtures, use max(r,g,b) after dimming).
  A "flash" is a rise of at least 0.4 in L within 0.1 s. If more than `max_flash_hz` flashes
  happen within a rolling 1 s, the guard is active: the output dimmer is replaced by its 1 s moving
  average until the count has stayed at or below the limit for 1 s. Set `guard_active` for the UI.
- Known limit, state it in the UI help text: the guard watches brightness only. Saturated colour
  alternation at constant brightness is not detected.
- Log once at startup (not on every frame, not on config upload) if the limit is above 3 or disabled:
  `[Nodes] Flash limit is 12.0 per second (default 3.0)` or `[Nodes] Flash limit is disabled`.
- Tests: a 10 Hz square wave into Dimmer becomes steady; a 2 Hz flash passes untouched; the guard
  releases after the flashing stops.

## 9. UI (Phase 3)

### 9.1 Serving the editor library
The app has no static mount, so `/static/vendor/...` would 404. Add ONE route
`GET /vendor/{name}` that serves only these exact names from `static/vendor/`:
`litegraph.min.js` (served with `media_type="text/javascript"`) and `litegraph.css` (`"text/css"`); set the
media type explicitly because Windows `mimetypes` can mislabel `.js`. Anything else returns 404. No path
traversal. Test it by calling the route function directly with names like `../app.py`, `..\\app.py`,
`%2e%2e%2fapp.py` and an empty name (no TestClient, no httpx). The service worker already caches `.js`
and `.css` files with stale-while-revalidate and its build id hashes only `index.html` and `sw.js`, so the
vendor files are pinned by version and never change; when testing, hard-refresh.
Get the files (version pinned, MIT): `npm pack litegraph.js@0.7.18` and copy
`package/build/litegraph.min.js`, `package/css/litegraph.css`, `package/LICENSE`; or download from
`https://cdn.jsdelivr.net/npm/litegraph.js@0.7.18/build/litegraph.min.js`. Check the SHA-256:
- litegraph.min.js `6a6bd1480057107b8dc12b40730b88afb01729ebcbf0555cd67f5a229f381589` (491365 bytes)
- litegraph.css `565cee8d54e7dfd16295f0ec7b19f910a739c0f42d5263198e3416a38a6006b3` (12820 bytes)
- LICENSE `1b38cc30fe774bcc77538ab99eb460f4e1c8a47c4fddc6e991ee3b5cc2a96bb9`
If a hash differs, stop and tell me.

### 9.2 litegraph facts (verified on 0.7.18 in headless Chromium; verify anything else yourself)
- Load with plain `<script src="/vendor/litegraph.min.js">` (global `LiteGraph`, `LGraph`,
  `LGraphCanvas`). No ES modules.
- It registers about 150 built-in node types. Call `LiteGraph.clearRegisteredTypes()` first, then
  register ONLY our types from the server catalog.
- NEVER call `graph.start()` or `graph.runStep()`. The browser graph must never execute anything.
- `canvas.stopRendering()` and `canvas.startRendering()` exist: stop rendering when the Node tab is
  hidden (like the Stage loop), start when shown. Resize the canvas on tab show, window resize
  (ResizeObserver) and with devicePixelRatio.
- Custom widgets: `node.addCustomWidget({name, type, value, draw(ctx,node,width,y,H),
  mouse(event,pos,node), computeSize(width)})`. Mouse events arrive as `mousedown`, `mousemove`,
  `mouseup` with `pos` local to the node. Verified working.
- `graph.serialize()` does NOT include custom widget values. We use our own JSON (section 4.1)
  built from node.properties and widgets, so this does not matter.
- litegraph.css is namespaced under `.litegraph`; it does not clash with app CSS.

### 9.3 Tab and layout
- Tab button + panel `#tab-node` (`data-tab-panel="node"`, same ARIA pattern as the others), an icon
  symbol `i-node`. Update `TAB_ORDER` and the Settings shortcut text. In `activateTab`, on `node`:
  resize, start rendering, refresh state. Otherwise stop rendering.
- Header row: Nodes ON/OFF switch (button with `aria-pressed`), status pill (`OFF`, `ON`,
  `FAULT: <message>`, `LIMITING` when guard active), Examples menu, Import JSON, Export JSON,
  Revert to running graph, Fit view (also Home key). Use existing CSS variables and the dark theme.
- Canvas fills the rest of the panel. Works in `body.layout-compact` (height under 420 px) and at
  narrow widths. Pop-out and fullscreen-faders modes are unaffected.
- Slot colours: float grey, color yellow. Reject color -> float links with a short toast.
- Add nodes: right-click menu grouped by catalog category, double-click search box, Delete key.
- Live edits: structural changes send `set_node_graph` debounced 400 ms. Knob and widget changes
  send `set_node_param` at most 20 per second. On `ok:false` show the error in a red bar and keep the
  editor content marked "not applied". The "Revert" button reloads the running graph.
- Snapshots arrive often (blackout, preset load, config upload). The editor must IGNORE the graph in a
  snapshot when its `graph_rev` equals the one already loaded, so an edit in progress is never
  clobbered. If the version differs (another browser tab edited it), show "Graph changed elsewhere.
  Reload" and do not overwrite silently. On first connect, load the graph normally.
- Color Ramp widget: gradient bar with draggable stop markers; click empty bar adds a stop at that
  position with the interpolated colour; selected stop shows a colour swatch (native
  `<input type="color">` created on demand, removed after), numeric pos and alpha, and a delete
  button (or Delete key, minimum 2 stops); dropdowns for interpolation, colour mode, hue interpolation;
  preset menu.
- `input.button`: an on-canvas button; hold mode sends `node_button` down on pointer down and up on
  pointer up, pointer leave and window blur.
- Accessibility: header controls are real buttons, keyboard reachable, visible focus. The canvas
  itself is mouse-first; say so in the help text.
- Integration traps in the existing `index.html` (check each against the code before editing):
  - `initTabs` runs `activateTab` before any snapshot or catalog has arrived, and also in pop-out and
    faders-only modes. Create the editor lazily (first time the Node tab is shown AND the catalog exists).
    Never call `stopRendering`/`startRendering` on a missing editor. Do not create it at all in
    `MODE_LOCKED` modes.
  - The snapshot handler merges the message into one `state` object (`state = {...state, ...msg}`), which
    would overwrite anything stored there. Keep node editor data in its own variable (for example `nodeUi`)
    and read `msg.nodes` separately in the handler.
  - The Settings shortcut list is markup (`<kbd>1</kbd> - <kbd>5</kbd>`); change it to 6.
  - Keep all node code in its own clearly marked block (`// NODE-UI-START` ... `// NODE-UI-END`). Do NOT
    put it inside the existing `// PURE-UI-START` ... `// PURE-UI-END` block, which must stay DOM-free.
  - The tab bar already handles Home and End (roving focus). Fit-view on Home must only act when the node
    canvas has focus, and the tab bar handler must only act when a tab button has focus. Check the existing
    handler and do not break it.
  - Telemetry arrives at 30 Hz. Update the status pill and badges only when the value actually changed.

## 10. Phases, tests and gates

### Phase 1: engine core and glue (no UI)
Build: `nodegraph.py` (compile, validate, evaluate, catalog, Phase 1 nodes, Color Ramp and presets, output
mapping, `FlashGuard`, `max_flash_hz` parsing, `NodeRuntime`, load/save with debounced save and `flush`),
the two allowed refactors (`build_engine_updates`, `current_look_values`), app.py glue (section 4.3), config
key, `nodes.json`, ALL server-side WS messages except `node_button` (`set_node_graph`, `set_node_param`,
`set_nodes_enabled`, `get_node_graph` and the replies and broadcasts of section 4.2), and the snapshot and
telemetry fields. The `GET /vendor/{name}` route and all `index.html` work are NOT part of this phase.
Tests (must pass):
1. Golden, in `test_manual_channels.py` (it imports `app`, so it can test the real refactor). Use
   synthetic fixtures for modes RGB, DRGBW and MOVING (config.json has no RGB fixture) and temporarily set
   the needed `app.state` attributes, restoring them afterwards. On a grid of state values (bass, mid,
   high, beat, presence, audio_mode full and bass_pulse, several fixture indexes, phases) assert:
   (a) the refactored `compute_fixture_channels` equals `_legacy_compute_fixture_channels`, and
   (b) `Current Look -> Light Output` run through `nodegraph` with `look=current_look_values` gives the
   same `(channel, value)` list.
   Compare after clamping both to 0..255, because `qlc.set_channels` clamps. Use sane config values
   (colour floors 0..1); do not test absurd config values here.
2. Every Phase 1 node: normal case, edge case, NaN/inf input, divide by zero.
3. Color Ramp tests from section 7.
4. Validation: unknown type, bad param, wrong slot type, color->float link, two links into one input, cycle,
   129 nodes, oversized JSON, bad ids. Each rejected with a clear message; the previous graph keeps running.
5. Layering: two Light Outputs, later one overrides only its connected inputs on its targets.
6. R10 and R11: untargeted fixture is dark; `audio_sync: false` fixture is never written.
7. App glue (in `test_manual_channels.py`, calling `build_engine_updates` directly): off by default;
   `enable_on_start` honoured at construction only; uploading a config changes neither the switch nor
   `max_flash_hz` and keeps the running `nodes` section (also when the uploaded file has no `nodes` key, or
   a different one); blackout (audio off) returns `[]` even with Nodes ON; a node fault falls back to the
   current look in the SAME call (non-empty updates), latches, and clears on the next successful
   `set_node_graph` or on-off toggle; the returned list is fresh each call.
8. FlashGuard (section 8) and `max_flash_hz` parsing (number, 0, null, false, negative, text).
9. Messages: invalid `set_node_graph` and invalid `set_node_param` reply `ok:false` and never raise out of the
   handler; `set_node_param` updates the stored graph and the compiled node; `graph_rev` rules; the debounced
   save writes once for a burst of param changes, `flush()` writes a pending save, structural saves are immediate;
   corrupt `nodes.json` is backed up and replaced by the starter graph.
Gate: all tests pass, `python -m unittest test_nodegraph test_manual_channels`. Report and STOP.

### Phase 2: time, triggers, shapes, safety (no UI)
Build: all Phase 2 nodes, `state.beat_count` plus the one-line audio-thread change, the Flash and Strobe
clamps, ctx `buttons`, the `node_button` message handler and releasing held buttons when a graph is replaced
or the last client disconnects, the startup log line (if not already done in Phase 1).
Tests: every node with a fake clock (e.g. Flash peak then decay at known times; Every Nth with N=4 over 9
hits; Timer rate; Drop Detect quiet then return; Strobe rate clamp; Wave shapes; Smooth attack and release;
Random seeded and per_fixture), Beat Hit counts exactly once per `beat_count` increase, FlashGuard tests from
section 8, `ctx.resumed` behaviour (no false Beat Hit or edge after a pause), button release rules, and the recipes in
section 11 as behaviour tests.
Benchmark (report the numbers, do not just assert): evaluate Recipe 4 (Chase) and Recipe 7 on 4, 16 and
32 fixtures, 1000 frames each. Target: under 3 ms per frame at 32 fixtures on the dev machine. If it is
slower, optimise (flat plan, global-node caching) before reporting.
Gate: tests pass, report, STOP.

### Phase 3: Node tab UI
Build: sections 9.1 to 9.3. Catalog-driven node registration.
Verify: run the app, open the tab, add nodes from every category, wire a Beat Flash, toggle Nodes on and off,
reload the page (graph persists, switch is off), try an invalid link and a cycle, check the narrow and
compact layouts, check tabs 1-6 and arrow keys, hard refresh to defeat the service-worker cache. If you can
run Playwright, add a headless smoke test that loads the tab with no console errors. Otherwise give me this
checklist to run by hand and say plainly that it was not run.
Gate: report and STOP.

### Phase 4: examples and live feedback
Build: the Examples menu (the recipes in section 11 as ready-made graphs, each loadable, each covered by a
test that evaluates it), optional live value badges (fixture 0 values, at most 10 Hz, only while the Node tab is
visible and only for subscribed clients), Export/Import polish.
Gate: report and STOP.

## 11. Recipes (examples, and behaviour tests)

All recipes start from the starter graph (Light Output #1: Current Look to all five inputs, target all) and
add a SECOND Light Output on top that connects only what it changes. Colour and everything not connected on
the second output stays as the starter set it. `max(A, B)` means a Math node with op `max`.

1. Beat Flash on washes: `Audio.Beat Hit -> Flash(decay 0.15)`; `Math max(A = Current Look.Dimmer, B = Flash)`
   -> Light Output #2 (washes).Dimmer
2. Strobe while held: `Button(hold) -> Strobe.Enable`; `Math max(A = Current Look.Dimmer, B = Strobe)` ->
   Light Output #2 (all).Dimmer
3. Ping-pong: `Time * 0.5 + Fixture.Even * 0.5` (two Math nodes) `-> Wave(sine) -> Light Output #2 (all).Dimmer`
4. Chase: `Time * 0.8 - Fixture.Position Norm` (Math nodes) `-> Wave(triangle) -> Light Output #2 (all).Dimmer`
5. Drop burst: `Drop Detect (Level unlinked = Bass) -> Flash(decay 0.4)`; `Math max(A = Current Look.Dimmer,
   B = Flash)` -> Light Output #2 (all).Dimmer
6. Sparkle: `Timer(8 Hz) -> Random(per fixture) -> Threshold(0.8) -> Flash(0.08) -> Light Output #2 (all).Dimmer`
   (the guard and `max_flash_hz` tame this at default settings; the test must expect that)
7. Colour step: `Audio.Beat Hit -> Every Nth(4) -> Counter -> Math mod 6 -> Math div 6 -> Color Ramp(Rainbow) ->
   Light Output #2 (all).Color`
8. Rainbow across the rig: `Fixture.Position X -> Color Ramp(Rainbow) -> Light Output #2 (all).Color`

## 12. Out of scope (ask before adding)

Undo/redo, node groups, subgraphs, MIDI/OSC input, sequencing/timelines, 3D preview, touch-friendly
editing, running the graph in the browser, any user-written code or expression nodes, any node not listed here.

## 13. Final report format (after every phase)

Files changed with one line each, tests run and their result, what you could not test, any place where you
had to deviate from this spec and why, and anything you are unsure about.
