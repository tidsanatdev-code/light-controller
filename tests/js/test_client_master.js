/*
 * Grand Master slider, live hotkeys and Desk patch labels. Runs the real
 * client functions from static/index.html under Node with fakes.
 *
 * Run: node tests/js/test_client_master.js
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
let liveConnected = true;
function sendMsg(m) { sent.push(m); return true; }
let clock = 1000;
const performance = { now: () => clock };
const timers = [];
function setTimeout(fn) { timers.push(fn); return timers.length; }
function flushTimers() { while (timers.length) timers.shift()(); }
const els = {
  masterLevel: { value: "100", attrs: {}, setAttribute(k, v) { this.attrs[k] = v; } },
  masterLevelText: { textContent: "" },
  topMaster: { cls: new Set(), classList: { toggle(c, on) { on ? els.topMaster.cls.add(c) : els.topMaster.cls.delete(c); } } },
};
const document = { getElementById: (id) => els[id] || null };

let masterDragging = false;
let masterSentAt = 0;
let masterTimer = null;
let masterLevel = 1;
for (const fn of ["masterPercent", "paintMasterUi", "syncMasterUi", "sendMasterNow", "setMasterLevel", "nudgeMaster"]) {
  eval(extractFunction(fn));
}

// ---- master ----
setMasterLevel(0.5);
check("slider paints 50%", els.masterLevelText.textContent === "50%" && els.masterLevel.value === "50" && els.masterLevel.attrs["aria-valuetext"] === "50%");
check("below 100 is marked dimmed", els.topMaster.cls.has("is-dimmed"));
check("send is throttled", sent.length === 0);
setMasterLevel(0.42);
flushTimers();
check("last value is sent once", sent.length === 1 && sent[0].type === "set_master" && sent[0].level === 0.42, sent);

syncMasterUi(0.9);
check("echo right after a change is ignored", els.masterLevelText.textContent === "42%");
clock += 1000;
syncMasterUi(0.9);
check("telemetry from another window applies", els.masterLevelText.textContent === "90%");
masterDragging = true;
syncMasterUi(0.1);
check("never moves under the pointer", els.masterLevelText.textContent === "90%");
masterDragging = false;

sent = [];
nudgeMaster(0.1); nudgeMaster(0.1);
flushTimers();
check("nudge clamps at 100%", masterLevel === 1 && sent[sent.length - 1].level === 1, sent);
check("full clears the dimmed mark", !els.topMaster.cls.has("is-dimmed"));
for (let i = 0; i < 12; i++) nudgeMaster(-0.1);
check("nudge clamps at 0%", masterLevel === 0 && els.masterLevelText.textContent === "0%");

flushTimers();
liveConnected = false;
sent = [];
setMasterLevel(1);
flushTimers();
check("offline does nothing", sent.length === 0 && masterLevel === 0);
liveConnected = true;

// ---- source checks ----
check("Master sits in the top bar before Blackout", html.indexOf('id="topMaster"') > 0 && html.indexOf('id="topMaster"') < html.indexOf('class="top-blackout"'));
check("Master is disabled when offline", html.includes('".top-blackout button, .top-white button, #masterLevel"'));
check("hotkeys B and W wired", /key === "b"\) \{[^}]*triggerBlackoutAll\(\)/.test(html) && /key === "w"\) \{[^}]*toggleAllWhite\(\)/.test(html));
check("shortcut list documents the keys", html.includes("<kbd>B</kbd></dt><dd>Blackout all universes"));
check("master has a help tip", /HELP_TIPS = \{[\s\S]*?\n\s*masterLevel: \["Master"/.test(html));
check("telemetry and snapshot sync master", (html.match(/syncMasterUi\(msg\.master\)/g) || []).length === 2);

// ---- desk patch labels ----
const state = {
  fixtures: [
    { id: "a", label: "Back 1", universe: 2, start_addr: 37, mode: "LEDPAR" },
    { id: "b", label: "Spot L", universe: 1, start_addr: 201, mode: "DIMMER" },
    { id: "c", label: "Overlap", universe: 2, start_addr: 40, mode: "DIMMER" },
  ],
  fixture_profiles: [
    { key: "DIMMER", width: 1, roles: { dimmer: 0 }, channels: ["Dimmer"] },
    { key: "LEDPAR", width: 8, roles: { dimmer: 0, r: 4, g: 5, b: 6, w: 7 }, channels: ["Dimmer", "Shutter", "Colour", "Colour Macro", "Red", "Green", "Blue", "White"] },
    { key: "DRGBW", width: 5, roles: {}, channels: [] },
  ],
};
const BUILTIN_FIXTURE_PROFILES = state.fixture_profiles;
function getChannelFootprint() { return 1; }
let deskPatchCache = { fixtures: null, profiles: null, map: new Map() };
for (const fn of ["fixtureProfiles", "fixtureProfile", "fixtureDeskSpan", "deskPatchChannels"]) eval(extractFunction(fn));

const map = deskPatchChannels();
const first = map.get(512 + 37);
check("first channel of a light", first && first.label === "Back 1" && first.role === "Dimmer" && first.index === 0, first);
check("function names follow the profile", map.get(512 + 41).role === "Red" && map.get(512 + 44).role === "White");
check("1ch dimmer on U1", map.get(201).label === "Spot L" && map.get(201).role === "Dimmer");
check("overlap keeps the first light", map.get(512 + 40).label === "Back 1");
check("unpatched channel has no entry", !map.has(1) && !map.has(512 + 45));
check("cached per fixture list", deskPatchChannels() === map);
check("strip template has the light name slot", html.includes('<span class="fader-fx"></span><span class="fader-role"></span>'));

if (failures) {
  console.log(`\n${failures} failure(s)`);
  process.exit(1);
}
console.log("\nall master/desk checks passed");
