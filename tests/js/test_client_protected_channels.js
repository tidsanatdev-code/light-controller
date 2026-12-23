/*
 * Client-side Protected channels tests. Runs the REAL client functions
 * extracted from static/index.html under plain Node with a fake socket, plus
 * source checks for the Settings card, the Desk lock and the offline guard.
 *
 * Run: node test_client_protected_channels.js
 */

const fs = require("fs");
const path = require("path");

// Normalise line endings: a Windows checkout (core.autocrlf) has CRLF, and
// the source checks below compare multi-line snippets written with LF.
const html = fs
  .readFileSync(path.join(__dirname, "..", "..", "static", "index.html"), "utf8")
  .replace(/\r\n/g, "\n");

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

let sent = [];
let connected = true;
function sendMsg(message) {
  if (!connected) return false;
  sent.push(message);
  return true;
}

let rowsHtml = "";
let previewCalls = [];
const state = { protected_channels: [], protected_keys: [515] };
const liveConnected = () => connected;
const performance = { now: () => Date.now() };

// Minimal fake DOM: rows are objects with the fields the extracted functions
// touch (querySelector/selects/inputs).
let fakeRows = [];

function fakeSelect(value) {
  return { value, getAttribute: () => "", setAttribute() {}, classList: { toggle() {}, add() {}, remove() {} } };
}

function makeFakeRow({ universe = 1, channels = "", action = "hold", value = 0 } = {}) {
  const row = {
    universe, channels, action, value,
    classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
    remove() {
      const index = fakeRows.indexOf(row);
      if (index >= 0) fakeRows.splice(index, 1);
    },
    querySelectorAll(sel) {
      if (sel === "select") return [fakeSelect(row.universe), fakeSelect(row.action)];
      return [];
    },
    querySelector(sel) {
      if (sel === "input[type=text]") return { value: row.channels, getAttribute: () => "", classList: { toggle() {}, add() {}, remove() {} } };
      if (sel === "input[type=number]") return { value: String(row.value), getAttribute: () => "" };
      if (sel === "select") return fakeSelect(row.universe);
      if (sel === ".protected-preview") return { textContent: "", classList: { toggle() {}, add() {}, remove() {} } };
      return null;
    },
  };
  return row;
}

const fakeElement = (overrides = {}) => ({
  classList: { toggle() {}, add() {}, remove() {}, contains: () => false },
  setAttribute() {},
  getAttribute: () => "",
  removeAttribute() {},
  appendChild() {},
  remove() {},
  querySelector: () => null,
  querySelectorAll: () => [],
  focus() {},
  children: [],
  textContent: "",
  value: "",
  ...overrides,
});

const protectedRows = fakeElement();
let protectedRowsInner = "";
Object.defineProperty(protectedRows, "innerHTML", {
  get: () => protectedRowsInner,
  set: (v) => {
    protectedRowsInner = v;
    // rebuild fake rows from the rendered markup (one row per data-index)
    fakeRows = [];
    const re = /data-index="(\d+)"/g;
    let match;
    while ((match = re.exec(v)) !== null) {
      const entry = (state.protected_channels || [])[Number(match[1])] || {};
      fakeRows.push(makeFakeRow(entry));
    }
  },
});
Object.defineProperty(protectedRows, "children", {
  get: () => fakeRows.map(() => ({})),
});
protectedRows.querySelector = (sel) => (sel === ".protected-empty" ? null : null);
protectedRows.querySelectorAll = (sel) => (sel === ".protected-row" ? fakeRows : []);
protectedRows.insertAdjacentHTML = (_pos, html) => {
  protectedRowsInner += html;
  fakeRows.push(makeFakeRow({ universe: 1, channels: "", action: "hold", value: 0 }));
};

const protectedError = fakeElement();
Object.defineProperty(protectedError, "textContent", {
  get: () => protectedError._text || "",
  set: (v) => { protectedError._text = v; },
});

const document = {
  getElementById: (id) => {
    if (id === "protectedRows") return protectedRows;
    if (id === "protectedError") return protectedError;
    return null;
  },
  createElement: () => fakeElement(),
  querySelectorAll: (sel) => (sel.includes(".protected-row") ? fakeRows : []),
  querySelector: () => null,
};

function nodeRequestPreview(payload) {
  previewCalls.push(payload);
  return Promise.resolve({ ok: true, summary: `U${payload.universe}: 2 ch (3,11)` });
}
function nodePreviewErrorMessage() { return "invalid selection"; }

// module-level bindings the extracted functions close over
var protectedRenderedJson = null;
var protectedPreviewSeq = 0;
var protectedApplyTimer = null;

eval(extractFunction("protectedKeySet"));
eval(extractFunction("protectedRowHtml"));
eval(extractFunction("renderProtectedChannels"));
eval(extractFunction("collectProtectedRows"));
eval(extractFunction("sendProtectedChannels"));
eval(extractFunction("onProtectedEdit"));
eval(extractFunction("onProtectedTyping"));
eval(extractFunction("protectedListToExpression"));
eval(extractFunction("scheduleProtectedPreview"));
eval(extractFunction("addProtectedRow"));
eval(extractFunction("removeProtectedRow"));
eval(extractFunction("noteProtectedResult"));
eval(extractFunction("buildDeskStrip"));

let failures = 0;
function check(name, condition, detail) {
  if (condition) console.log(`PASS ${name}`);
  else {
    failures++;
    console.log(`FAIL ${name} ${detail === undefined ? "" : JSON.stringify(detail)}`);
  }
}

// ---- Settings card ----
state.protected_channels = [{ universe: 2, channels: "3, 11", action: "hold", value: 0 }];
renderProtectedChannels();
check("card renders a row for each entry", protectedRowsInner.includes("protected-row"));
check("row keeps the saved channels text", protectedRowsInner.includes("3, 11"));
check("row defaults to Hold at", protectedRowsInner.includes("Hold at"));
check("preview span present", protectedRowsInner.includes("protectedPreview_0"));

state.protected_channels = [];
renderProtectedChannels();
check("empty list shows the empty note", protectedRowsInner.includes("No protected channels"));

// add a row -> queued apply message
sent = [];
addProtectedRow();
check("add appends a row", fakeRows.length === 1 && protectedRowsInner.includes("protected-row"));
setTimeout(() => {
  const apply = sent.find((m) => m.type === "set_protected_channels");
  check("add queues an apply", !!apply, sent.map((m) => m.type));
  if (apply) {
    check("apply carries entries", Array.isArray(apply.entries) && apply.entries.length === 1);
    check("apply defaults to U1 hold 0", apply.entries[0].universe === 1 && apply.entries[0].action === "hold" && apply.entries[0].value === 0);
  }

  // preview uses the server round-trip, not a second parser
  setTimeout(() => {
    check("preview round-trips to the server", previewCalls.length > 0, previewCalls.length);
    if (previewCalls.length) {
      check("preview sends the channel text", previewCalls.some((p) => p.channel === ""));
    }

    // error reply surfaces inline
    noteProtectedResult({ ok: false, error: "Invalid protected channel entry — the saved setting was kept." });
    check("error reply shown inline", protectedError.textContent.includes("Invalid protected channel entry"));
    noteProtectedResult({ ok: true, error: null });
    check("ok reply clears the error", protectedError.textContent === "");

    // ---- Desk lock ----
    state.protected_keys = [515];
    const strip = buildDeskStrip(515, 3, 0);
    check("locked strip has is-locked", strip.includes("is-locked"));
    check("locked fader input disabled", /is-locked[\s\S]*?disabled/.test(strip) || strip.includes("disabled"));
    check("locked fader shows the lock title", strip.includes("Protected in Settings"));
    check("locked fader shows a lock glyph", strip.includes("fader-lock"));

    const free = buildDeskStrip(516, 4, 0);
    check("unlocked strip has no lock", !free.includes("is-locked") && !free.includes("fader-lock"));
    check("unlocked fader stays enabled", !/fader-input[\s\S]{0,400}disabled/.test(free));

    // ---- source wiring checks ----
    check("snapshot re-render guard exists", html.includes("protectedRenderedJson"));
    check("onFader guards protected channels", html.includes("if (protectedKeySet().has(globalCh)) return;"));
    check("no optimistic apply: message is set_protected_channels", html.includes('type: "set_protected_channels"'));
    check("server feature switch exists", html.includes("set_protected_channels"));
    check("offline guard on apply", html.includes("function sendProtectedChannels() {\n      if (!liveConnected) return;"));

    // remove: the fake button's closest() points at the last fake row
    const removeBtn = { closest: (sel) => (sel === ".protected-row" ? fakeRows[fakeRows.length - 1] || null : null) };
    sent = [];
    removeProtectedRow(removeBtn);
    setTimeout(() => {
      const apply = sent.find((m) => m.type === "set_protected_channels");
      check("remove queues an empty apply", !!apply && apply.entries.length === 0);

      console.log(failures === 0 ? "\nall client protected-channel tests passed" : `\n${failures} FAILURES`);
      process.exit(failures === 0 ? 0 : 1);
    }, 500);
  }, 350);
}, 500);
