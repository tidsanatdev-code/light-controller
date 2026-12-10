# Node tab, addendum 2: normal cursor, Blender look, DMX Channel Selector and DMX Output

Applies on top of `NODE_TAB_SPEC.md` (repo root, commit a53754f). Read that file's section 0 and rules
R1 to R12 first. This file only adds to it. Where it says AMENDS, it overrides the older text.

## 0. How to work (read twice)

- Three phases: A (UI look + cursor), B (backend), C (UI for the new nodes). Do ONE phase per run. At
  the end of a phase print the report (section 8) and STOP. Do not start the next phase.
- Investigate before editing. "Known facts" below were read from the repo at a53754f or from the
  litegraph 0.7.18 source. "Hypothesis" means unverified. If a fact does not match the code, stop and
  report the difference instead of working around it.
- Smallest diff that works. No refactors, no renames, no reformatting of code you do not need to touch.
- Never edit `static/vendor/*` (hash-pinned). Never edit the PURE-UI block of `static/index.html`. All
  frontend work stays inside `// NODE-UI-START` ... `// NODE-UI-END` plus the node CSS near `#nodeCanvas`.
- No new dependencies. If you want one, stop and ask.
- Existing behavior must not change: starter graph, `nodes.json`, golden tests, the `output.light` node,
  Color Ramp widget, Hold button, `set_node_param` flow. At the end of every phase this must pass and
  you must report the counts: `python -m unittest test_nodegraph test_manual_channels`
- Do not commit or push unless asked. Do not print or store secrets.
- If something is ambiguous, stop and ask. Do not guess.

## 1. What the user asked, and the calls made for them

User words: change the mouse to a normal one when hovering nodes like Blender; match Blender's node
style; new feature to specify channel and universe of a DMX output like the draft (Light Data node and
DMX channel Selector node both feeding a Light Output node). The selector has `universe` and `channel`
fields. They accept a plain number or a math expression, e.g. `x%2==1` for odd channels, and the user
can also add a limit to the effect.

Calls (these are interpretations, keep them, list them in your report):

- D1. Cursor is the normal arrow everywhere on the node canvas, like Blender.
- D2. Blender look is approximate. The numbers in section 3 are starting values, easy to tune later.
- D3. "Light Data" in the draft is NOT a new node: it is any existing float node (Audio, Value, Math,
  Map Range, Color Ramp Fac, triggers...).
- D4. New node `dmx.select` titled "DMX Channel Selector", category "DMX". No inputs. One output named
  `Target` of a NEW socket type `dmx`. Params: `universe` (expression, variable `u`), `channel`
  (expression, variable `x`), `limit_from` (int 1..512, default 1), `limit_to` (int 1..512, default 512).
  "Limit of the effect" is read as a channel range; an expression can also limit by itself
  (`x%2==1 and x<=16`).
- D5. New node `output.dmx` titled "DMX Output", category "Output". Inputs: `Data` (float 0..1, number
  widget when unlinked, default 0) and `Target` (type `dmx`, no widget). The existing `output.light`
  stays exactly as it is. This node is the draft's "Light Output".
- D6. Expressions are parsed by our own tiny parser, never `eval`. This AMENDS R9, see section 2.
- D7. Raw DMX writes go through the flash limiter by default (R8).
- D8. Raw DMX writes are layered after fixture outputs, manual faders still win after that, and channels
  covered by fixtures with `audio_sync: false` are never written (R11).

## 2. Rules (new or amended)

R9 AMENDED. No `eval`, `exec`, `compile`, `ast`, `importlib`, `__import__` anywhere in `nodegraph.py`,
`app.py` or the frontend (`eval`, `new Function`, `setTimeout(string)`). The ONLY text-to-logic path is
`nodegraph.parse_expression`, a hand-written tokenizer plus recursive-descent parser that produces a tiny
tuple AST, evaluated by a pure function. It is allowed only for params of kind `expr`. A test must scan
`nodegraph.py` and `app.py` with the `ast` module (in the TEST file, not in the product code) and fail on
calls to `eval`, `exec`, `compile`, `__import__` or imports of `ast`, `importlib`.

R13. Raw DMX output is flash limited like fixtures. Each DMX Output node runs its value through
`FlashGuard.apply` with key `("dmx", node_id)`, passing the value as `dimmer` and 1.0 for r, g, b, white.
Config key `nodes.guard_raw_dmx` (default true) can switch this off for non-light channels (pan, tilt,
fog). It is read at startup only, from `config.json`, same as `nodes.max_flash_hz`; no UI control; print
one startup log line when it is false.

R14. No stuck channels. Any channel a DMX Output wrote and no longer writes (Nodes turned off, fault,
node deleted, selection changed, graph replaced) gets one final 0, once. Blackout (R6) must zero raw
channels too, including those above channel 64 which the existing blackout code does not touch.

## 3. Phase A: normal cursor and Blender look (frontend only)

Known facts, litegraph 0.7.18 (unminified source: `npm pack litegraph.js@0.7.18` in a temp dir OUTSIDE the
project, file `package/build/litegraph.js`; do not commit it):

- `processMouseMove` sets inline `canvas.style.cursor` to `"crosshair"` over a node (~line 6605),
  `"se-resize"` over the bottom-right 5px corner or while resizing (~6053, 6603, 6668), and `""` over
  empty canvas (~6634). That is the crosshair the user sees.
- Hooks that exist: `node.onDrawTitleBar(ctx, title_height, size, scale, fgcolor)`,
  `node.onDrawTitleBox`, `node.onDrawTitleText`, `NodeType.title_color/color/bgcolor/shape`,
  `canvas.round_radius`, `canvas.onDrawBackground(ctx, visible_area)`.
- Constants read at draw time: `LiteGraph.NODE_TITLE_HEIGHT`, `NODE_SLOT_HEIGHT`, `NODE_WIDGET_HEIGHT`,
  `NODE_TEXT_SIZE`, `NODE_BOX_OUTLINE_COLOR`, `NODE_DEFAULT_BGCOLOR`, `WIDGET_BGCOLOR`, ...
- A widget that has its own `draw(ctx, node, width, y, height)` is drawn by that function; otherwise the
  built-in drawing runs. Built-in mouse handling for number/combo/toggle works by region and stays as is.
- In this project the canvas runs with `skip_render: true` and `canvas.bgcanvas = el` (single canvas).
  Re-verify the line numbers above, they may be a few lines off.

A1. Cursor (do this first, it is the user's main complaint).

- CSS in the node block, after the existing `#nodeCanvas` rule:
  `#nodeCanvas { cursor: default !important; }`
  `#nodeCanvas[style*="se-resize"] { cursor: nwse-resize !important; }`  (litegraph's resize corner)
  `#nodeCanvas.nc-grab { cursor: grabbing !important; }`
  Order the rules so `.nc-grab` and the resize rule win over the base rule (same specificity, later wins),
  and prove it with computed style.
- JS: a `pointermove`/`pointerdown`/`pointerup`/`pointercancel`/`blur` handler on the canvas that adds
  `nc-grab` while `nodeUi.canvas.dragging_canvas` is true and always removes it afterwards. It must not
  leave the class stuck after the pointer leaves the window.
- Do not change any litegraph behavior, only the cursor.

A2. Style constants. Put ALL numbers and colors in ONE object `NODE_STYLE` at the top of the NODE-UI block
so they can be tuned later without touching logic. Starting values (approximate Blender dark theme, tune
by eye, do NOT claim they are Blender's exact values):

```js
const NODE_STYLE = {
  canvasBg: "#232323", gridMinor: "rgba(255,255,255,0.035)", gridMajor: "rgba(255,255,255,0.07)",
  gridStep: 20, gridMajorEvery: 5,
  body: "#303030", bodyOutline: "#141414", radius: 8,
  titleHeight: 24, slotHeight: 22, widgetHeight: 22, textSize: 12,
  titleText: "#e8e8e8", selectedOutline: "#ed5700", activeOutline: "#ffffff",
  field: "#3d3d3d", fieldText: "#e0e0e0", fieldLabel: "#b4b4b4", sliderFill: "#4772b3", fieldRadius: 5,
  linkWidth: 2.5, socketRadius: 5, socketOutline: "#0d0d0d",
  socket: { float: "#a1a1a1", color: "#c7c729", dmx: "#5fa8ff" },
  header: { Input: "#83314a", Math: "#246283", Color: "#6c696f", Trigger: "#4d4d94",
            Shape: "#a65c1e", Output: "#7a2832", DMX: "#1f7a74" }
};
```

A3. Apply it (inside `nodePatchLiteGraphOnce` / `ensureNodeEditor` / `nodeMakeClass`, by overriding
instance or prototype members from our own code; never edit the vendored file):

- Canvas: background `canvasBg`; procedural grid in `canvas.onDrawBackground` (minor and major lines,
  scaled with zoom, skip when the minor spacing would be under 6 screen pixels).
- Node: rounded body, `body` fill, thin dark outline; header filled with `header[category]` and rounded
  top corners; title text `titleText`; a small collapse chevron drawn in `onDrawTitleBox` (keep litegraph's
  existing click-to-collapse behavior and hit area). Selected node: orange outline (`NODE_BOX_OUTLINE_COLOR`
  or own drawing). Unknown category falls back to the body color, never throws.
- Sockets: filled circles with a dark outline, colored by type. Blender sockets sit half outside the node
  edge: try overriding `getConnectionPos` so inputs sit on the left edge and outputs on the right edge, and
  shift slot label text accordingly. Time box: if labels or hit-testing do not line up after two attempts,
  fall back to the same socket positions as now with bigger outlined circles, and say so in the report.
- Links: width `linkWidth`, colors by type (float gray, color yellow, `dmx` blue), spline mode as now.
- Widgets: give each built-in number, combo and toggle widget a custom `draw` that paints a Blender-style
  field (rounded dark rectangle, label left, value right, a filled slider portion for numbers with a
  min and max, a small down triangle for combo instead of the left/right arrows, a checkbox look for
  toggle). Mouse behavior stays the built-in one. Restyle color, ramp and button widgets only enough to
  match (rounded corners, same field color); do not rewrite their logic.
- Size constants (`LiteGraph.NODE_TITLE_HEIGHT` etc.) are set once in `nodePatchLiteGraphOnce` BEFORE any
  node is created. Check that `fitNodeView`, ramp widget hit areas and the compact layout still work.

A4. Verify.

- If Playwright with Chromium is already installed, drive the page headless: open the Node tab, hover a
  node, assert `getComputedStyle(canvas).cursor === "default"`; hover the corner (`nwse-resize`); drag the
  empty canvas (`grabbing`, then `default` after release). Save `node_style_after.png`.
- If it is not installed, do NOT install it. Static checks only, then print a short manual checklist for
  the user (hover node, hover corner, pan, resize, collapse, link two nodes, edit a ramp, hold a button).
- Existing graphs (starter graph, current `nodes.json`) must load and be fully usable. Node positions are
  not migrated; slight overlap after the size change is acceptable.

Done when (Phase A): cursor is an arrow over nodes and empty canvas, grab while panning, resize only on
the corner; headers are category colored; sockets, links, fields look Blender-like; nothing that worked
before is broken; unit tests unchanged and green.

## 4. Phase B: backend (nodegraph.py, app.py, tests; no UI)

Known facts (a53754f):

- Output updates are `(global_channel, value)` with `global_channel = (universe-1)*512 + addr`, 1-based,
  value 0..255 int. `channel_key(g)` maps it to `(universe, channel)`. `clamp_universe` is 1..4.
- `engine_channel_keys()` in `app.py` only covers fixtures with `audio_sync` true. It feeds
  `release_engine_manual_channels` and the QLC edit-adoption logic.
- Blackout (`/api/blackout/{universe}` and the WS `blackout` message) calls `set_audio_enabled(False,
  blackout=True)` and zeroes only `1..blackout_channel_count(...)` (at least 64) of ONE universe.
- `FlashGuard.apply(fixture_id, now, dimmer, r, g, b, white)` returns the limited dimmer. Its dictionaries
  accept any hashable key.
- `NodeRuntime.set_param` delegates to `CompiledGraph.set_param`. `build_engine_updates` falls back to the
  fixture look when Nodes are off or faulted, and returns `[]` when `state.audio_enabled` is false.
- `compile_graph`, `_normalize_links` and `CompiledGraph.evaluate` hard-code `output.light` and only know
  slot types `float` and `color`.

B0. Investigate (read only), then report in 10 lines or fewer: every place that mentions `output.light`;
how `CompiledGraph.set_param` swaps live values and from which thread it is called versus the 45 Hz loop;
how an invalid `set_node_param` is reported to the browser today (reuse that path); the exact channel
numbering used by `compute_fixture_channels` and `fixture_channels_from_values`; every place blackout or
audio-off zeroing happens. Then write the plan.

B1. Expression engine (write the tests first). In `nodegraph.py`:

- `class ExprError(GraphError)`; `parse_expression(text, var)` with `var` either `"x"` or `"u"`;
  `eval_expression(ast, value) -> float`; `expression_uses_var(ast) -> bool`.
- Input is lowercased and whitespace is ignored. Limits: length at most 120, at most 200 tokens, nesting
  depth at most 24, number literals at most 1e9. Non-ASCII characters are an error, never a crash.
- Grammar, lowest precedence first: `or` `||`; `and` `&&`; `not` `!`; comparison `== != < <= > >=`;
  `+ -`; `* / // %`; unary `- +`; primary: number, the variable, `( expr )`, `abs(e)`, `min(a,b,...)`,
  `max(a,b,...)`. The variable is only the one given as `var`; any other name is an error such as
  `unknown name 'y'`.
- A single `=` is an error: `use == to compare`. `^` and `**` are errors: `use * to multiply; ^ is not
  supported`. Errors carry the 1-based character position.
- Division, `//` or `%` by zero gives 0, never an exception. Any non-finite result counts as 0.
- Truth: a value is true when nonzero.

B2. Selection semantics (pure function `select_channels(universe_text, channel_text, lo, hi)` returning a
sorted tuple of global channels 1..2048):

- Universe: for u in 1..4, keep u when the universe expression selects it.
- Channel: for each kept universe, for x in `lo..hi` (clamped 1..512, swapped if lo > hi), keep x when the
  channel expression selects it.
- "Selects": if the expression does NOT use its variable it is a plain number: it must be a whole number
  (tolerance 1e-9) inside 1..4 (universe) or 1..512 (channel), else `ExprError("must be a whole number
  1 to 512")`, and it selects exactly that number. If it uses the variable, it selects where the value is
  nonzero. Examples: `5` selects channel 5; `2+3` selects 5; `x%2==1` selects the odd channels;
  `x%2==1 and x<=16` selects 1,3,...,15; `x` selects all; `x-5` selects all but 5; `u==2` selects universe 2.
- An empty selection is valid (count 0), not an error.
- Preview helper `preview_selection(universe_text, channel_text, lo, hi) -> dict` returning
  `{"ok", "errors": {"universe": str|None, "channel": str|None}, "count", "summary"}` where summary looks
  like `U1: 256 ch (1,3,5,7,9,11,13,15...)`, at most 3 universes listed, then `+N more`.

B3. Catalog and compile:

- New param kind `expr`: stored as a string, validated by parsing in `_normalize_param` (invalid text
  raises `GraphError` naming node and field). Catalog param entries for `expr` carry `"var": "x"|"u"`.
  Unknown kinds must still raise.
- New slot type `dmx`. `_normalize_links`: `dmx` may only connect to `dmx`. Reject every other mix with a
  clear message. float to color and the color to float rule stay as they are.
- Add `dmx.select` and `output.dmx` exactly as in D4 and D5. Introduce `OUTPUT_TYPES` and use it only in
  the places that must treat both outputs alike (reachability, "at least one output" rules, unlinked-input
  specs). Add `MAX_DMX_OUTPUTS = 8` next to `MAX_LIGHT_OUTPUTS`. Keep `MAX_NODES` and the other limits.
- `output.dmx` `Data` is evaluated ONCE per frame as a global value (no fixture). If anything upstream of
  `Data` depends on a fixture (Current Look, Fixture, per-fixture Random...), compile fails with
  `GraphError("DMX Output 'Data' cannot depend on per-fixture nodes (Current Look, Fixture...). Use Audio,
  Value, Math or Trigger nodes.")`.
- Compute each selector's channel tuple at compile time and again whenever one of its four params changes
  through `set_param`; build the new tuple first and swap it with a single assignment. An invalid `expr`
  value in `set_param` raises and the running value is kept.
- Unlinked `Target` writes nothing and is not an error. Several outputs may share one selector.
- Do NOT add a second evaluation pass. Stateful nodes (Every Nth, Counter, Smooth...) must tick exactly
  once per frame even when they feed both a Light Output and a DMX Output. Add a test for that.

B4. Runtime (`NodeRuntime` / `frame`):

- Frame order: first the release zeros (B5), then the fixture updates, then the raw DMX writes. For raw
  writes iterate DMX Output nodes by ascending node id; the later id wins on a shared channel (dedupe
  before returning). Value to byte is `int(round(clamp(v, 0, 1) * 255))`.
- With `guard_raw_dmx` true, run each output's value through `FlashGuard.apply` (R13) before converting.
- Skip every channel covered by a fixture with `audio_sync: false` (R11). The caller passes the protected
  set into the runtime; recompute it only when the fixtures list object changes (see `_refresh_fixtures`).
- Keep `raw_written: set[int]` on the runtime (not on the compiled graph) so a graph swap releases old
  channels by itself.

B5. Release and blackout (R14, R6):

- `release = raw_written - raw_now` each frame, written as 0 once and removed from `raw_written`.
- Add `NodeRuntime.take_raw_release() -> list[tuple[int, int]]` returning zeros for everything in
  `raw_written` and clearing it. `build_engine_updates` must prepend it in the paths where nodes are not
  driving (disabled, faulted). It returns nothing while `state.audio_enabled` is false.
- `engine_channel_keys()` must also include the channels in `raw_written` and the currently selected raw
  channels, so engine-owned raw channels are not mistaken for manual edits by the QLC adoption logic.
- Blackout: zero `raw_written` channels as well, in BOTH blackout paths and wherever audio is switched
  off by blackout, then clear it. This is the one explicit exception to "do not edit blackout handlers".
  Keep the change as small as possible: one helper used from each place. List every place you touched.

B6. App glue:

- WS message `node_select_preview`: `{type, req, universe, channel, limit_from, limit_to}`; reply
  `{type: "node_select_preview", req, ...preview_selection result}`. Validate types and lengths before
  parsing. Follow the existing try/except pattern of the other node handlers, so a bad message never
  kills the socket. Ignore requests faster than 20 per second per connection.
- Config `nodes.guard_raw_dmx` as in R13, with the same style of parse helper as `parse_max_flash_hz`.

B7. Tests (add to `test_nodegraph.py`; app-level ones may go in `test_manual_channels.py`). Required:
parser accepts and rejects the examples above; `x%2==1` selects exactly 1,3,...,511 in universe 1; `5`,
`2+3`, `2.0`, `0`, `513`, `abc`, `x%2=1`, `x^2`, 121 characters, 25 nested parentheses, a non-ASCII
character, `1/0` and `x%0` behave as specified; universe `u==2` and `x<=16`; fixture-dependent `Data`
fails compile; `dmx` to `float` and `float` to `dmx` links rejected; guard is applied to raw output
(a fast square wave is limited, with `guard_raw_dmx` false it is not); release writes one 0 and then
nothing; selection change releases dropped channels; graph swap releases; disabled and faulted release;
blackout zeroes a raw channel such as universe 2 channel 300; protected `audio_sync: false` channels are
never written; later node id wins; raw writes come after fixture writes; parity test: universe 1 channel N
from a DMX Output equals the key a fixture with `start_addr` N writes for its first channel; stateful node
ticks once; no-eval scan (R9); starter graph and old `nodes.json` still load; per-frame cost of 4 DMX
Outputs each selecting 512 channels stays under 1 ms on top of the existing frame (report the number).

Done when (Phase B): all of B7 passes together with the old tests; report counts and the benchmark.

## 5. Phase C: UI for the new nodes (frontend)

- `dmx` socket: extend `isValidConnection` and the `connect` patch (toast: `DMX Target only connects to
  DMX Target`); register the link color from `NODE_STYLE.socket.dmx`.
- `expr` params get a custom widget `ui_expr`, drawn as a Blender text field (label left, text right,
  red text and a red outline when the shown text is a rejected draft). Click opens `canvas.prompt(...)`
  (verify its signature and what it returns in the 0.7.18 source). Enter commits, Escape cancels.
- Commit rule: the widget never writes an unchecked string into `node.properties.params`. On Enter send
  `node_select_preview` with the draft in place of that field; only when the reply is ok call the existing
  `nodeSetParam(node, key, text)`. If the reply says error, keep the last good value, keep the draft shown
  in red, and show the error text on the node. Time out after 1.5 s: show "cannot verify, check connection"
  and do not commit.
- Add a read-only `ui_info` widget at the bottom of `dmx.select` showing the preview summary, or the
  error in red. Refresh it (debounced 200 ms) on load, after any of its four params changes, and after a
  snapshot arrives. The node's computed size must include it.
- Stretch, only if it is easy: attach an `input` listener to the `<input>` inside the dialog returned by
  `canvas.prompt` and show the live check result there.
- `nodeSanitizeValue`, `nodeEntryDefaults`, `nodeSyncWidgets` must handle kind `expr` (strings). The
  browser never evaluates expressions (R9).
- Add a `NODE_STYLE.header.DMX` header color for the new category; the add-node menu shows it
  automatically from the catalog.

Done when (Phase C): from an empty graph the user can add Audio (or Value) -> DMX Output `Data`, add a
DMX Channel Selector -> DMX Output `Target`, type `x%2==1` in `channel`, see `U1: 256 ch (1,3,5,7...)`,
and see odd channels move in QLC+; typing `x%2=1` shows a red error and keeps the last good value;
reload keeps the graph; the Nodes switch off or blackout zeroes the channels.

## 6. Out of scope (do not build, mention only if you see a need)

Color or multi-channel data into one DMX Output; a channel number coming from another node; per-frame
changing selections; level min/max remap on the output byte (if the user meant that by "limit", they
will say so); undo/redo; any new node besides the two above; a UI switch for flash limits.

## 7. Risks to watch (hypotheses, verify)

- The hit-testing for sockets after moving them to the node edge may drift from the drawing.
- Changing `NODE_TITLE_HEIGHT` and widget heights changes every node size and may clip the ramp editor.
- Fast param typing could send many `set_node_param` messages; the existing batching must still apply.
- The release zero and a fixture write to the same channel in one frame: the fixture value must win.

## 8. Report format (every phase)

1. Files changed, with a one-line reason each.
2. Which facts from this file were confirmed or wrong.
3. What you ran and the exact result (test counts, benchmark, screenshots or the manual checklist).
4. Where you deviated from this file and why.
5. Open questions or anything still uncertain. Then STOP.
