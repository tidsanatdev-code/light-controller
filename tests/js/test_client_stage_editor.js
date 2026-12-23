/*
 * Stage editor client tests: rotation in the Aim math, rotating a fixed
 * light around its throw, and the live-view floor inverse.
 *
 * Run: node test_client_stage_editor.js
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");

const html = fs.readFileSync(path.join(__dirname, "..", "..", "static", "index.html"), "utf8");

function extractFunction(name) {
  const start = html.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`function ${name} not found`);
  const open = html.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < html.length; i++) {
    if (html[i] === "{") depth++;
    else if (html[i] === "}") {
      depth--;
      if (depth === 0) return html.slice(start, i + 1);
    }
  }
  throw new Error(`unbalanced braces in ${name}`);
}

function extractConst(name) {
  const start = html.indexOf(`const ${name} = {`);
  if (start < 0) throw new Error(`const ${name} not found`);
  const open = html.indexOf("{", start);
  let depth = 0;
  for (let i = open; i < html.length; i++) {
    if (html[i] === "{") depth++;
    else if (html[i] === "}") {
      depth--;
      if (depth === 0) return html.slice(start, i + 1) + ";";
    }
  }
  throw new Error(`unbalanced braces in ${name}`);
}

const names = [
  "aimClamp", "aimNumber", "aimOptionalHeight", "aimHallCfg", "aimStageDims", "aimTargetBounds",
  "aimPodiumUv", "aimOnStage", "aimFloorZ", "aimCalFor", "aimWrapDeg", "aimTrussFor", "aimTrussPlanV",
  "aimPlanFor", "aimInheritedHeight", "aimHeadHeight", "aimBytesRaw", "aimFloorPoint",
  "seWrap", "seUvToM", "seMToUv", "seClampLand", "seLandFor", "seAngleTo", "seFacing", "seSnapAngle",
  "seRotatedLand", "seSetRotation", "seDefaultLand", "fixtureFocus", "getFixtureYNorm",
  "stageFloorPoint", "stageFloorInverse", "hallFloorPoint",
  "stageToScale", "stageBarX", "stageBarU", "getTrussLeftMargin", "getTrussSpanX", "getFixtureScreenX",
  "stageFixedAim", "stageLensHalo", "stageFloorFade", "aimNearPodium", "hallPodium",
  "seFxM", "seIsFree", "seSnapX", "seNextFreeAddr", "seAddrClashes", "seNextLabel", "seOrderLR",
  "stage3dPoint", "stage3dHallFloorY", "stage3dMoverDir", "stage3dPodium", "stage3dDeckRect", "stage3dHit", "stage3dSpill", "stage3dBeam", "stage3dClusterSpots", "stage3dProbeRange", "stage3dFrameInterval", "stage3dAdaptScale"
];
const src = [
  extractConst("AIM_HALL_DEFAULTS"), extractConst("AIM_CONFIG_DEFAULTS"), extractConst("AIM_CAL_DEFAULTS"), extractConst("STAGE3D_ADAPT"),
  "const AIM_PLAN_U_MIN = -6; const AIM_PLAN_U_MAX = 7; const AIM_PLAN_V_MAX = 40;",
  "function isDimmerMode(mode) { return mode === 'DIMMER'; }",
  "function getChannelFootprint(mode) { return mode === 'LEDPAR' ? 8 : mode === 'MOVING' ? 7 : 1; }",
  "const STAGE_VH = 600; const stageFixedAngles = new Map(); const STAGE3D_BEAM_HALF_DEG = 2.5; const STAGE3D_MAX_FPS = 60; const STAGE3D_IDLE_FPS = 12;",
  ...names.map(extractFunction)
].join("\n");

const state = {
  trusses: [{ id: "back", label: "Back", y: 0.1, depth_m: 0.8 }, { id: "foh", label: "FOH", y: 0.5, depth_m: 9 }],
  fixtures: []
};
const stageEdit = { pick: null };
let stageBackdrop = "plain";
function isMoverMode(mode) { return mode === "MOVING"; }

const env = new Function("state", "stageEdit", "isMoverMode", "getStageBackdrop", `
  let stageBackdrop = getStageBackdrop();
  ${src}
  const aimUi = { cfg: { ...AIM_CONFIG_DEFAULTS, hall: { ...AIM_HALL_DEFAULTS, enabled: true } } };
  return { aimUi, ${names.join(", ")}, setBackdrop(v) { stageBackdrop = v; } };
`)(state, stageEdit, isMoverMode, () => stageBackdrop);

let passed = 0;
function test(name, fn) {
  fn();
  passed++;
  console.log(`ok - ${name}`);
}
const near = (a, b, eps, msg) => assert.ok(Math.abs(a - b) <= eps, `${msg}: ${a} vs ${b}`);

const mover = (extra = {}) => ({ id: "m", label: "Beam", mode: "MOVING", truss_id: "back", x: 0.3, ...extra });
const par = (extra = {}) => ({ id: "p", label: "Par", mode: "LEDPAR", truss_id: "foh", x: 0.4, ...extra });

test("rotation 0 keeps the old pan", () => {
  const a = env.aimBytesRaw(mover(), { u: 0.7, v: 0.8 }, 0);
  const b = env.aimBytesRaw(mover({ rotation_deg: 0 }), { u: 0.7, v: 0.8 }, 0);
  assert.deepStrictEqual(a, b);
});

test("rotation shifts pan by its angle", () => {
  const a = env.aimBytesRaw(mover(), { u: 0.7, v: 0.8 }, 0);
  const b = env.aimBytesRaw(mover({ rotation_deg: 30 }), { u: 0.7, v: 0.8 }, 0);
  near(a.pan - b.pan, 30 / (540 / 255), 1e-9, "pan offset");
  near(a.tilt, b.tilt, 1e-9, "tilt");
});

test("rotated head round-trips through aimFloorPoint", () => {
  for (const rot of [-150, -45, 0, 60, 179]) {
    const fx = mover({ rotation_deg: rot });
    const raw = env.aimBytesRaw(fx, { u: 0.55, v: 0.7 }, 0);
    const hit = env.aimFloorPoint(fx, raw.pan, raw.tilt);
    near(hit.u, 0.55, 0.01, `u at ${rot}`);
    near(hit.v, 0.7, 0.01, `v at ${rot}`);
  }
});

test("turning a fixed light keeps its throw", () => {
  const fx = par({ land: { u: 0.4, v: 1.2 } });
  const head = env.seUvToM(env.aimPlanFor(fx).u, env.aimPlanFor(fx).v);
  const before = env.seUvToM(fx.land.u, fx.land.v);
  const dist = Math.hypot(before.xm - head.xm, before.zm - head.zm);
  env.seSetRotation(fx, env.seFacing(fx) + 45);
  const after = env.seUvToM(fx.land.u, fx.land.v);
  near(Math.hypot(after.xm - head.xm, after.zm - head.zm), dist, 0.01, "throw");
  near(env.seFacing(fx), fx.rotation_deg, 0.2, "facing follows land");
});

test("turning a mover changes its mount, not its landing", () => {
  const fx = mover({ land: { u: 0.5, v: 0.5 } });
  env.seSetRotation(fx, 200);
  assert.strictEqual(fx.rotation_deg, -160);
  assert.deepStrictEqual(fx.land, { u: 0.5, v: 0.5 });
});

test("live view click maps back to the floor point", () => {
  for (const backdrop of ["plain", "hall"]) {
    env.setBackdrop(backdrop);
    for (const [u, v] of [[0.2, 0.3], [0.5, 0.9], [0.8, 1.4], [-0.3, 2.0]]) {
      const p = env.stageFloorPoint(u, v, 1200, 600);
      const back = env.stageFloorInverse(p.x, p.y, 1200, 600);
      const again = env.stageFloorPoint(back.u, back.v, 1200, 600);
      near(again.x, p.x, 1.5, `${backdrop} x`);
      near(again.y, p.y, 1.5, `${backdrop} y`);
    }
  }
});

test("hall view to scale: fixed lights lean the same way as in the plan", () => {
  env.setBackdrop("hall");
  const W = 1200;
  const H = 600;
  const truss = state.trusses[1];
  state.fixtures = [];
  const cases = [
    par({ id: "a", x: 0.2, land: { u: -0.3, v: 1.4 } }),   // far left, like a podium light
    par({ id: "b", x: 0.5, land: { u: 0.5, v: 1.0 } }),    // straight back to the stage
    par({ id: "c", x: 0.8, land: { u: 1.1, v: 1.6 } }),    // right
    par({ id: "d", x: 0.7 })                               // default landing
  ];
  state.fixtures = cases;
  for (const fx of cases) {
    const head = env.seUvToM(env.aimPlanFor(fx).u, env.aimPlanFor(fx).v);
    const land = env.seLandFor(fx, false) || env.seDefaultLand(fx);
    const to = env.seUvToM(land.u, land.v);
    const planDx = to.xm - head.xm;
    const cx = env.getFixtureScreenX(fx, W);
    const aim = env.stageFixedAim(fx, cx, truss.y * H, W, H);
    if (Math.abs(planDx) < 0.05) near(aim.angle, 0, 0.03, `${fx.id} straight`);
    else assert.strictEqual(Math.sign(aim.angle), Math.sign(planDx), `${fx.id} leans ${planDx}`);
  }
  // Lights sit at their plan u on the bar, and dragging maps back.
  for (const fx of cases) {
    const x = env.getFixtureScreenX(fx, W);
    near(env.stageBarU(truss, x, W), fx.x, 1e-9, `${fx.id} u round-trip`);
  }
  state.fixtures = [];
  env.setBackdrop("plain");
});

test("3D beams land where the plan says", () => {
  // Moving head: the 3D ray meets the floor at aimFloorPoint's spot.
  for (const rot of [0, 45, -120]) {
    const fx = mover({ rotation_deg: rot });
    const raw = env.aimBytesRaw(fx, { u: 0.65, v: 0.7 }, 0);
    const beam = env.stage3dBeam(fx, raw.pan, raw.tilt);
    const spot = env.aimFloorPoint(fx, raw.pan, raw.tilt);
    const want = env.stage3dPoint(spot.u, spot.v, 0);
    assert.ok(beam.floor, "mover hits the floor");
    near(beam.end.x, want.x, 0.05, `mover x at ${rot}`);
    near(beam.end.z, want.z, 0.05, `mover z at ${rot}`);
    near(beam.end.y, 0, 1e-6, "on the deck");
  }
  // Fixed light: aimed at its stage editor landing, on the hall floor.
  const fx = par({ land: { u: 0.3, v: 1.3 } });
  const beam = env.stage3dBeam(fx, 0, 0);
  const want = env.stage3dPoint(0.3, 1.3, -1);
  near(beam.end.x, want.x, 1e-6, "par x");
  near(beam.end.z, want.z, 1e-6, "par z");
  near(beam.end.y, -1, 1e-6, "hall floor below the deck");
  // Tilted up into the air: no floor, beam still drawn.
  const up = env.stage3dHit({ x: 0, y: 4, z: 3 }, { x: 0, y: 0.5, z: Math.sqrt(0.75) });
  assert.strictEqual(up.floor, false);
});

test("3D beams land on the podium and spill past the deck edge", () => {
  // Default hall: deck 8 x 6 m, 1 m high; podium 1.4 m at x -5.5, z 7.5.
  const pod = env.stage3dPodium();
  near(pod.top, 0.4, 1e-9, "podium top 0.4 m above the deck");
  // Straight down onto the podium top: lands there, not on the floor below.
  const onPod = env.stage3dHit({ x: pod.x, y: 6, z: pod.z }, { x: 0, y: -1, z: 0 });
  assert.strictEqual(onPod.surface, "podium");
  near(onPod.end.y, 0.4, 1e-9, "on the podium top");
  // A fixed light aimed at the podium ends on it.
  const pu = env.aimPodiumUv();
  const fx = par({ land: { u: pu.u, v: pu.v } });
  const beam = env.stage3dBeam(fx, 0, 0);
  assert.strictEqual(beam.surface, "podium");
  near(beam.end.y, 0.4, 1e-6, "podium aim lands on top");
  // Middle of the deck: whole cone fits, no spill.
  const mid = env.stage3dHit({ x: 0, y: 6, z: 3 }, { x: 0, y: -1, z: 0 });
  assert.strictEqual(mid.surface, "deck");
  assert.strictEqual(env.stage3dSpill({ x: 0, y: 6, z: 3 }, { x: 0, y: -1, z: 0 }, mid, 0.5), null);
  // At the front edge: the cone carries on to the hall floor.
  const o = { x: 0, y: 6, z: 5.8 };
  const edge = env.stage3dHit(o, { x: 0, y: -1, z: 0 });
  assert.strictEqual(edge.surface, "deck");
  const spill = env.stage3dSpill(o, { x: 0, y: -1, z: 0 }, edge, 0.5);
  assert.ok(spill, "spills past the edge");
  near(spill.end.y, -1, 1e-9, "spill lands on the hall floor");
  near(spill.len, 7, 1e-9, "spill length to the floor");
  // Past the edge altogether: on the hall floor.
  const off = env.stage3dHit({ x: 0, y: 6, z: 7 }, { x: 0, y: -1, z: 0 });
  assert.strictEqual(off.surface, "floor");
});

test("3D frame rate stays inside the GPU budget", () => {
  near(env.stage3dFrameInterval(30, true), 1000 / 30, 1e-9, "busy: the target");
  near(env.stage3dFrameInterval("max", true), 1000 / 60, 1e-9, "display rate capped at 60");
  near(env.stage3dFrameInterval(240, true), 1000 / 60, 1e-9, "custom high capped at 60");
  near(env.stage3dFrameInterval(30, false), 1000 / 12, 1e-9, "idle haze slows down");
  near(env.stage3dFrameInterval(5, false), 1000 / 5, 1e-9, "a lower target wins");
});

test("3D render scale settles instead of flickering", () => {
  // GPU cost grows with pixels: at full scale a frame takes costMs.
  const run = (costMs, frames = 20000) => {
    const st = { scale: 1 };
    let now = 0;
    let changes = 0;
    let last = 1;
    for (let i = 0; i < frames; i++) {
      const want = 1000 / 30;
      const gpu = costMs * st.scale * st.scale;
      const gap = Math.max(want, Math.ceil(gpu / 16.67) * 16.67);  // 60 Hz vsync
      now += gap;
      env.stage3dAdaptScale(st, now, 3, gap, want);
      if (st.scale !== last) { changes++; last = st.scale; }
    }
    return { st, changes, minutes: now / 60000 };
  };
  const fast = run(20);
  assert.strictEqual(fast.st.scale, 1, "fast GPU keeps full resolution");
  assert.strictEqual(fast.changes, 0);
  for (const cost of [40, 50, 70]) {
    const slow = run(cost);
    assert.ok(slow.st.scale < 1, `slow GPU (${cost} ms) drops resolution`);
    // The old rule flipped ~3 times a second (visible flicker).
    assert.ok(slow.changes / slow.minutes < 2, `${cost} ms: ${slow.changes} changes in ${slow.minutes.toFixed(1)} min`);
  }
});

test("Realistic spots carry the whole rig's light", () => {
  const beam = (x, z, intensity, r = 255) => ({ end: { x, y: 0, z }, intensity, r, g: 0, b: 0 });
  const beams = [];
  for (let i = 0; i < 40; i++) beams.push(beam((i % 10) - 5, Math.floor(i / 10) * 2, 0.5 + (i % 3) * 0.2));
  beams.push(beam(0, 0, 0));  // off: ignored
  const clusters = env.stage3dClusterSpots(beams, 12);
  assert.strictEqual(clusters.length, 12);
  const total = beams.reduce((sum, b) => sum + b.intensity, 0);
  near(clusters.reduce((sum, c) => sum + c.total, 0), total, 1e-9, "light kept");
  for (const c of clusters) near(c.r, 255, 1e-9, "colour averaged");
  // Seeds spread out: no two closer than the minimum while room allows.
  const seeds = clusters.map((c) => c.seed.end);
  let minGap = Infinity;
  for (let i = 0; i < seeds.length; i++) for (let j = i + 1; j < seeds.length; j++) {
    minGap = Math.min(minGap, Math.hypot(seeds[i].x - seeds[j].x, seeds[i].z - seeds[j].z));
  }
  assert.ok(minGap >= 1.6, `seeds ${minGap} m apart`);
  assert.deepStrictEqual(env.stage3dClusterSpots([beam(0, 0, 0)], 12), []);
});

test("bounce probes refresh in slices that cover the whole grid", () => {
  const total = 240;
  const seen = new Array(total).fill(0);
  let cursor = 0;
  for (let frame = 0; frame < 15; frame++) {
    const r = env.stage3dProbeRange(cursor, total, 16);
    assert.ok(r.count > 0 && r.start + r.count <= total, "range inside the grid");
    for (let i = r.start; i < r.start + r.count; i++) seen[i]++;
    cursor = r.next;
  }
  assert.ok(seen.every((n) => n === 1), "every probe once per 15 frames");
  assert.strictEqual(cursor, 0, "wraps to the start");
  const tail = env.stage3dProbeRange(235, total, 16);
  assert.deepStrictEqual([tail.start, tail.count, tail.next], [235, 5, 0], "last slice stops at the end");
});

test("next free address fills the first gap that fits", () => {
  state.fixtures = [
    { id: "a", universe: 1, start_addr: 1, mode: "LEDPAR" },
    { id: "b", universe: 1, start_addr: 12, mode: "LEDPAR" },
    { id: "c", universe: 2, start_addr: 1, mode: "LEDPAR" }
  ];
  assert.strictEqual(env.seNextFreeAddr(1, 1), 9, "1ch fits in 9-11");
  assert.strictEqual(env.seNextFreeAddr(1, 8), 20, "8ch does not fit in 9-11");
  assert.strictEqual(env.seNextFreeAddr(1, 3, [{ universe: 1, start_addr: 9, mode: "DIMMER" }]), 20, "pending copies count");
  assert.strictEqual(env.seNextFreeAddr(3, 8), 1, "empty universe");
  state.fixtures = [];
});

test("address clashes only within a universe", () => {
  state.fixtures = [
    { id: "a", label: "A", universe: 1, start_addr: 1, mode: "LEDPAR" },
    { id: "b", label: "B", universe: 1, start_addr: 8, mode: "LEDPAR" },
    { id: "c", label: "C", universe: 1, start_addr: 16, mode: "LEDPAR" },
    { id: "d", label: "D", universe: 2, start_addr: 1, mode: "LEDPAR" }
  ];
  const clash = env.seAddrClashes();
  assert.deepStrictEqual([...clash.keys()].sort(), ["a", "b"]);
  assert.strictEqual(clash.get("a").label, "B");
  state.fixtures = [];
});

test("copied lights get the next number in their series", () => {
  assert.strictEqual(env.seNextLabel("FOH1 7", ["FOH1 1", "FOH1 7", "FOH1 18", "Back 3"]), "FOH1 19");
  assert.strictEqual(env.seNextLabel("Spot", ["Spot"]), "Spot 1");
});

test("snap finds the centre, a column and the mirror spot", () => {
  state.fixtures = [par({ id: "o", label: "Other", truss_id: "back", x: 0.75 })];
  const W = env.aimStageDims().W;
  const xm = (0.75 - 0.5) * W;
  const skip = new Set(["p"]);
  near(env.seSnapX(0.05, 9, skip, 40).x, 0, 1e-9, "centre");
  near(env.seSnapX(xm + 0.08, 9, skip, 40).x, xm, 1e-9, "column");
  const m = env.seSnapX(-xm - 0.1, 9, skip, 40);
  near(m.x, -xm, 1e-9, "mirror");
  assert.ok(m.guides.some((g) => /mirror of Other/.test(g.text || "")), "mirror guide");
  near(env.seSnapX(1.234, 9, skip, 40).x, 1.2, 1e-9, "grid");
  state.fixtures = [];
});

test("lens halo follows the tilted body, not straight down", () => {
  // Straight down: halo right under the bar, at each body's lens.
  near(env.stageLensHalo("LEDPAR", 0).x, 0, 1e-9, "par x");
  near(env.stageLensHalo("LEDPAR", 0).y, 19, 1e-9, "par y");
  near(env.stageLensHalo("DIMMER", 0).y, 27, 1e-9, "dimmer y");
  near(env.stageLensHalo("MOVING", 0).y, 28, 1e-9, "mover y");
  for (const mode of ["LEDPAR", "DIMMER", "MOVING"]) {
    for (const a of [-1.0, -0.5, 0.4, 1.1]) {
      const h = env.stageLensHalo(mode, a);
      // Leans the same way as the body/beam, and stays on the lens radius.
      assert.strictEqual(Math.sign(h.x), Math.sign(a), `${mode} ${a} side`);
      const pivotY = mode === "MOVING" ? 16 : 0;
      const len = mode === "MOVING" ? 12 : mode === "DIMMER" ? 27 : 19;
      near(Math.atan2(h.x, h.y - pivotY), a, 1e-9, `${mode} ${a} on body axis`);
      near(Math.hypot(h.x, h.y - pivotY), len, 1e-9, `${mode} ${a} radius`);
    }
  }
});

test("patch order runs back bar first, left to right", () => {
  state.fixtures = [
    par({ id: "f2", truss_id: "foh", x: 0.2 }),
    par({ id: "b2", truss_id: "back", x: 0.8 }),
    par({ id: "b1", truss_id: "back", x: 0.1 })
  ];
  assert.deepStrictEqual(env.seOrderLR(state.fixtures).map((f) => f.id), ["b1", "b2", "f2"]);
  state.fixtures = [];
});

console.log(`\n${passed} passed`);
