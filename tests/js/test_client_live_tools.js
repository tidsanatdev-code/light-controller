/*
 * Live tools: MIDI parsing/mapping, Flash holds and Tap tempo messages.
 * Runs the real client functions from static/index.html under Node.
 *
 * Run: node tests/js/test_client_live_tools.js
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

let failures = 0;
function check(name, condition, detail) {
  if (condition) console.log(`PASS ${name}`);
  else {
    failures++;
    console.log(`FAIL ${name} ${detail === undefined ? "" : JSON.stringify(detail)}`);
  }
}

// ---- fakes ----
let sent = [];
const calls = [];
function sendMsg(m) { sent.push(m); return true; }
function setMasterLevel(v) { calls.push(["master", v]); }
function triggerBlackoutAll() { calls.push(["blackout"]); }
function toggleAllWhite() { calls.push(["white"]); }
function looksRelease() { calls.push(["release"]); }
function looksGoIndex(i) { calls.push(["look", i]); }
function storageGet() { return null; }
function storageSet() {}
function midiRender() {}
const document = { getElementById: () => null, querySelectorAll: () => [] };
const timers = [];
function setInterval(fn) { timers.push(fn); return timers.length; }
function clearInterval() {}
function setTimeout() { return 0; }
const state = { trusses: [{ id: "front", label: "Front" }] };

for (const name of ["midiHelpText", "midiParse", "midiKey", "midiKeyLabel", "midiActionFor", "midiRun", "midiOnMessage",
  "flashStart", "flashStop", "flashMark", "tapTempo"]) {
  eval(extractFunction(name).replace(/^function (\w+)/, "globalThis.$1 = function $1"));
}
globalThis.midiUi = { access: null, learning: null, map: {} };
globalThis.midiSave = () => {};
globalThis.flashHolds = new Map();

// ---- MIDI permission help ----
check("help before the browser asks", /Allow/.test(midiHelpText("prompt", false, false).html) && !midiHelpText("prompt", false, false).blocked);
check("help when blocked", midiHelpText("denied", false, false).blocked && /MIDI devices/.test(midiHelpText("denied", false, false).html));
check("no help once granted or connected", midiHelpText("granted", false, false) === null && midiHelpText("prompt", true, false) === null);
check("no help in the app window", midiHelpText("denied", false, true) === null);

// ---- MIDI parsing ----
const cc = midiParse([0xb1, 7, 64]);
check("CC parsed with 1-based channel", cc.kind === "cc" && cc.channel === 2 && cc.number === 7 && cc.value === 64);
check("note on", midiParse([0x90, 36, 100]).on === true);
check("note on velocity 0 is off", midiParse([0x90, 36, 0]).on === false);
check("note off", midiParse([0x80, 36, 50]).on === false);
check("clock ignored", midiParse([0xf8]) === null && midiParse([0xe0, 0, 64]) === null);
check("labels", midiKeyLabel("cc:1:7") === "CC 7 · ch 1" && midiKeyLabel("note:10:36") === "Note 36 · ch 10");

// ---- learn + run ----
midiUi.learning = "blackout";
midiOnMessage({ data: [0x90, 36, 0] });
check("learn waits for a press", midiUi.learning === "blackout");
midiOnMessage({ data: [0x90, 36, 100] });
check("learn binds the pressed note", midiUi.map.blackout === "note:1:36" && midiUi.learning === null);
calls.length = 0;
midiOnMessage({ data: [0x90, 36, 90] });
midiOnMessage({ data: [0x80, 36, 0] });
check("mapped pad fires once per press", calls.length === 1 && calls[0][0] === "blackout", calls);

midiUi.learning = "master";
midiOnMessage({ data: [0xb0, 1, 10] });
midiOnMessage({ data: [0xb0, 1, 127] });
check("CC drives master 0-1", calls.some((c) => c[0] === "master" && c[1] === 1), calls);

midiUi.learning = "look:3";
midiOnMessage({ data: [0x90, 36, 100] });
check("one control maps to one action", midiUi.map["look:3"] === "note:1:36" && !("blackout" in midiUi.map));
calls.length = 0;
midiOnMessage({ data: [0x90, 36, 100] });
check("look pad recalls Look 3", calls.length === 1 && calls[0][0] === "look" && calls[0][1] === 2, calls);

// ---- flash holds ----
midiUi.map = { "flash:front": "note:1:40" };
sent = [];
midiOnMessage({ data: [0x90, 40, 100] });
check("flash pad starts a hold", sent.length === 1 && sent[0].type === "flash" && sent[0].target === "front" && sent[0].on === true, sent);
timers[timers.length - 1]();
check("hold is renewed", sent.length === 2 && sent[1].on === true);
midiOnMessage({ data: [0x80, 40, 0] });
check("release ends the flash", sent[sent.length - 1].on === false && !flashHolds.has("front"));

// ---- tap ----
sent = [];
tapTempo();
check("tap sends tap_tempo", sent.length === 1 && sent[0].type === "tap_tempo");

// ---- source checks ----
check("F key flashes all", /key === "f"\) \{[^}]*flashStart\("\*"\)/.test(html));
check("T key taps", /key === "t"\) \{[^}]*tapTempo\(\)/.test(html));
check("MIDI settings pane", html.includes('id="settingsPane-midi"') && html.includes('"midi", "shortcuts"'));

if (failures) { console.log(`\n${failures} failure(s)`); process.exit(1); }
console.log("\nall passed");
