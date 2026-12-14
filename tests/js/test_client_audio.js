/*
 * Client-side Audio tab tests. Runs the REAL helpers extracted from
 * static/index.html under plain Node: the wash-dimmer formula used by the
 * Output scope must match app.py's wash look, and the Response preview must
 * react to the envelope settings in the right direction.
 *
 * Run: node tests/js/test_client_audio.js
 */

const fs = require("fs");
const path = require("path");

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

// eslint-disable-next-line no-new-func
const lib = new Function(
  ["audClamp", "audShapeCurve", "audWashLevel", "audSimulate"].map(extractFunction).join("\n") +
  "\nreturn { audClamp, audShapeCurve, audWashLevel, audSimulate };"
)();

// eslint-disable-next-line no-new-func
const eq = new Function(
  "const EQ_SHAPES = [\"sharp\", \"soft\", \"smooth\"];\n" +
  ["eqShapeOf", "eqShapeTiming", "eqBlur"].map(extractFunction).join("\n") +
  "\nreturn { eqShapeOf, eqShapeTiming, eqBlur };"
)();

let failures = 0;
function check(name, ok) {
  if (!ok) {
    failures++;
    console.error(`FAIL: ${name}`);
  }
}
const near = (a, b, eps = 1e-9) => Math.abs(a - b) < eps;

// Mirrors app.py fixture look: low + lift * (high - low), times presence.
const base = { min_brightness: 0.30, max_brightness: 0.72, kick_boost: 0.35, audio_mode: "full" };
check("full mode formula", near(lib.audWashLevel(0.5, 0.8, 1, base), 0.30 + Math.min(1, 0.5 * 0.45 + 0.8 * 0.35) * 0.42));
check("bass_pulse formula", near(
  lib.audWashLevel(0.5, 0.8, 1, { ...base, audio_mode: "bass_pulse" }),
  0.30 + Math.min(1, 0.8 * 0.35 * 1.6 + 0.5 * 0.25) * 0.42
));
check("presence scales output", near(lib.audWashLevel(0.5, 0.8, 0.5, base), lib.audWashLevel(0.5, 0.8, 1, base) * 0.5));
check("silence sits at base glow", near(lib.audWashLevel(0, 0, 1, base), 0.30));
check("max is at least base + 5%", near(lib.audWashLevel(1, 1, 1, { ...base, min_brightness: 0.6, max_brightness: 0.2 }), 0.6 + 0.8 * 0.05));

// Spectrum shape: sharp is raw and instant, smooth spreads more than soft.
check("unknown shape falls back to soft", eq.eqShapeOf("blobby") === "soft" && eq.eqShapeOf(null) === "soft");
check("sharp has no easing", eq.eqShapeTiming("sharp", false).attackTau === 0 && eq.eqShapeTiming("sharp", false).releaseTau === 0);
check("smooth falls slower than soft", eq.eqShapeTiming("smooth", false).releaseTau > eq.eqShapeTiming("soft", false).releaseTau);
{
  const spike = [0, 0, 0, 1, 0, 0, 0];
  const out = (shape) => eq.eqBlur(spike, new Array(spike.length).fill(0), shape);
  check("sharp keeps raw bins", out("sharp").join() === spike.join());
  check("soft is the 1-2-1 blur", near(out("soft")[3], 0.5) && near(out("soft")[2], 0.25) && near(out("soft")[1], 0));
  check("smooth spreads two bins", near(out("smooth")[3], 6 / 16) && near(out("smooth")[1], 1 / 16));
}

// Curves match shape_envelope_curve.
check("cubic curve", near(lib.audShapeCurve(0.5, "cubic"), Math.pow(0.5, 1.85)));
check("log curve", near(lib.audShapeCurve(0.5, "log"), 1 - Math.pow(0.5, 2.2)));
check("exp curve is identity", near(lib.audShapeCurve(0.5, "exp"), 0.5));

// Response preview moves the right way.
const balanced = { ...base, attack_rate: 0.32, decay: 0.88, beat_decay: 0.84, peak_hold_ms: 90, decay_curve: "exp" };
const range = (cfg) => {
  const sim = lib.audSimulate(cfg);
  return { lo: Math.min(...sim.map(p => p.v)), hi: Math.max(...sim.map(p => p.v)), kicks: sim.filter(p => p.k).length, n: sim.length };
};
const r0 = range(balanced);
check("simulates about 2 s of blocks", r0.n > 80 && r0.n < 100);
check("four kicks at 120 BPM in 2 s", r0.kicks === 4);
check("stays inside base..max", r0.lo >= 0.30 - 1e-9 && r0.hi <= 0.72 + 1e-9);
check("more kick lift = higher peaks", range({ ...balanced, kick_boost: 0.8 }).hi > r0.hi);
check("longer decay = higher floor", range({ ...balanced, decay: 0.97 }).lo > r0.lo);
check("higher base glow = higher floor", range({ ...balanced, min_brightness: 0.5 }).lo > r0.lo);

// Every control the server config uses is still on the page.
for (const id of ["rngAttack", "rngDecay", "rngPeakHold", "selDecayCurve", "selAudioMode", "rngMinGlow",
  "rngMaxBright", "rngBeatDecay", "rngKickLift", "rngSens", "mlScenes", "mlBeatTracker", "mlBeatSource",
  "mlClassifier", "eqCanvas", "eqPeaks", "audScope", "audShape", "envelopePresets"]) {
  check(`#${id} present`, html.includes(`id="${id}"`));
}

if (failures) {
  console.error(`${failures} client audio test(s) failed`);
  process.exit(1);
}
console.log("all client audio tests passed");
