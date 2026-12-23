/*
 * App-window pop-up and faders page checks.
 *
 * The packaged app runs the page inside pywebview, where window.open() is
 * answered by the default browser and returns null. These tests run the REAL
 * client functions from static/index.html under plain Node and check that:
 *   - openStagePopout uses the native pywebview API when it exists,
 *   - it keeps the old window.open path in a normal browser,
 *   - the faders page only navigates: the native window keeps its size,
 *   - the Stage pop-out has its own frameless title bar wired to its API.
 *
 * Run: node tests/js/test_client_popout.js
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");

const html = fs.readFileSync(path.join(__dirname, "..", "..", "static", "index.html"), "utf8");

function extractFunction(name) {
  let start = html.indexOf(`function ${name}(`);
  if (start < 0) throw new Error(`function ${name} not found`);
  if (start >= 6 && html.slice(start - 6, start) === "async ") start -= 6;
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

function makeWindow(api, openImpl) {
  const calls = { native: [], opened: [], alerts: [] };
  const window = {
    location: { href: "http://127.0.0.1:8123/?page=faders#desk" },
    screenX: 10,
    screenY: 20,
    outerWidth: 1400,
    outerHeight: 900,
    pywebview: api ? { api } : undefined,
    open: (...args) => {
      calls.opened.push(args);
      return openImpl ? openImpl(...args) : null;
    },
  };
  const alert = (message) => calls.alerts.push(String(message));
  return { window, calls, alert };
}

function callOpen(window, alert) {
  const nativeAppApi = () => (window.pywebview && window.pywebview.api) || null;
  const fn = new Function(
    "window",
    "alert",
    "stagePopoutRef",
    "nativeAppApi",
    `${extractFunction("openStagePopout")}\nreturn openStagePopout;`
  )(window, alert, null, nativeAppApi);
  fn();
}

(async () => {
  // 1. Native window: use the API, never window.open, and force stage mode.
  {
    const { window, calls, alert } = makeWindow({
      open_popout: (url) => {
        calls.native.push(url);
        return Promise.resolve({ ok: true });
      },
    });
    callOpen(window, alert);
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.strictEqual(calls.native.length, 1, "native open_popout called once");
    const url = new URL(calls.native[0]);
    assert.strictEqual(url.searchParams.get("popout"), "stage");
    assert.strictEqual(url.searchParams.get("page"), null, "page=faders removed");
    assert.strictEqual(calls.opened.length, 0, "window.open not used in the app");
    assert.deepStrictEqual(calls.alerts, []);
  }

  // 2. Normal browser: keep window.open and pass the pop-out URL.
  {
    const ref = { closed: false, focus() {} };
    const { window, calls, alert } = makeWindow(null, () => ref);
    callOpen(window, alert);
    assert.strictEqual(calls.opened.length, 1, "window.open used in a browser");
    const url = new URL(calls.opened[0][0]);
    assert.strictEqual(url.searchParams.get("popout"), "stage");
    assert.strictEqual(calls.opened[0][1], "qlc_stage_popout");
    assert.deepStrictEqual(calls.alerts, []);
  }

  // 3. A blocked browser pop-up still explains itself.
  {
    const { window, calls, alert } = makeWindow(null, () => null);
    callOpen(window, alert);
    assert.strictEqual(calls.alerts.length, 1);
    assert.ok(calls.alerts[0].includes("Popup blocked"), calls.alerts[0]);
  }

  // 4. A native error is reported rather than silently ignored.
  {
    const { window, calls, alert } = makeWindow({
      open_popout: () => Promise.resolve({ ok: false, error: "no window backend" }),
    });
    callOpen(window, alert);
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.deepStrictEqual(calls.alerts, ["no window backend"]);
  }

  // 5. Entering the faders page only navigates; it never resizes the window.
  {
    const calls = [];
    const window = {
      location: { href: "http://127.0.0.1:8123/#desk" },
      pywebview: {
        api: {
          window_controls: async () => {
            calls.push("controls");
            return { maximized: false };
          },
          set_fullscreen: async () => {
            calls.push("fullscreen");
          },
        },
      },
    };
    const fn = new Function(
      "window",
      "PAGE_FADERS_MODE",
      `${extractFunction("toggleFadersPage")}\nreturn toggleFadersPage;`
    )(window, false);
    fn();
    assert.strictEqual(new URL(window.location.href).searchParams.get("page"), "faders");
    assert.deepStrictEqual(calls, [], "the native window was left alone");
  }

  // 6. Toggling from the faders page returns to the studio page.
  {
    const window = { location: { href: "http://127.0.0.1:8123/?page=faders#desk" } };
    const fn = new Function(
      "window",
      "PAGE_FADERS_MODE",
      `${extractFunction("toggleFadersPage")}\nreturn toggleFadersPage;`
    )(window, true);
    fn();
    assert.strictEqual(new URL(window.location.href).searchParams.get("page"), null);
  }

  // 7. Pop-out "Show in Simple Desk" goes through the native window bridge.
  {
    const calls = [];
    const window = {
      pywebview: {
        api: {
          jump_to_desk: (id) => {
            calls.push(id);
            return Promise.resolve(true);
          },
        },
      },
    };
    const state = { fixtures: [{ id: "fx1" }] };
    const fn = new Function(
      "window",
      "state",
      "IS_POPOUT_MODE",
      "nativeAppApi",
      `${extractFunction("jumpToDeskForFixtureId")}\nreturn jumpToDeskForFixtureId;`
    )(window, state, true, () => window.pywebview.api);
    assert.strictEqual(fn("fx1"), true);
    assert.deepStrictEqual(calls, ["fx1"]);
  }

  // 8. Source wiring: the frameless pop-out has its own title bar, and the
  // faders page has no window-resizing path left at all.
  {
    assert.ok(!html.includes("set_fullscreen"), "the page never resizes the native window");
    for (const gone of ["applyFadersFullscreen", "enterFadersFullscreen", "leaveFadersFullscreen"]) {
      assert.ok(!html.includes(gone), `${gone} should be gone`);
    }
    assert.ok(html.includes('id="popoutBar"'), "pop-out title bar markup exists");
    assert.ok(
      /id="popoutBar"[\s\S]{0,1400}win-close/.test(html),
      "pop-out title bar has the close button"
    );
    assert.ok(
      html.includes('IS_POPOUT_MODE ? ".popout-bar" : ".chrome"'),
      "the window chrome targets the pop-out bar in pop-out mode"
    );
    assert.ok(
      html.includes('.topbar, .chrome, .popout-bar'),
      "the pop-out bar is a drag area"
    );
  }

  // 9. Studio / Esc leaves the faders page without touching the window.
  {
    const window = { location: { href: "http://127.0.0.1:8123/?page=faders#desk" } };
    const fn = new Function(
      "window",
      `${extractFunction("exitFadersPage")}\nreturn exitFadersPage;`
    )(window);
    fn();
    assert.strictEqual(new URL(window.location.href).searchParams.get("page"), null);
  }

  console.log("pop-out and faders page: all client tests passed");
})();
