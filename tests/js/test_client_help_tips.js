/*
 * Hover help checks: every HELP_TIPS entry points at a real control, has a
 * title and body, and the tooltip is wired up at startup.
 *
 * Run: node test_client_help_tips.js
 */

const fs = require("fs");
const path = require("path");
const assert = require("assert");

const html = fs.readFileSync(path.join(__dirname, "..", "..", "static", "index.html"), "utf8");

const start = html.indexOf("const HELP_TIPS = {");
assert.ok(start > 0, "HELP_TIPS not found");
const end = html.indexOf("\n    };", start);
const HELP_TIPS = new Function(`${html.slice(start, end + 7)}\nreturn HELP_TIPS;`)();

const ids = Object.keys(HELP_TIPS);
assert.ok(ids.length >= 20, "expected help for the main controls");
for (const id of ids) {
  const entry = HELP_TIPS[id];
  assert.ok(html.includes(`id="${id}"`), `HELP_TIPS.${id} has no element`);
  assert.ok(Array.isArray(entry) && entry.length >= 2 && entry.length <= 3, `HELP_TIPS.${id} shape`);
  assert.ok(entry[0].trim() && entry[1].trim(), `HELP_TIPS.${id} needs a title and body`);
  assert.ok(entry[1].length <= 260, `HELP_TIPS.${id} body too long for a tooltip`);
}

// The fields named in the request have help.
for (const id of ["ioRefreshHz", "ioSaveBtn"]) assert.ok(HELP_TIPS[id], `${id} needs help`);

assert.ok(/initTabs\(\);\s*helpTipsInit\(\);/.test(html), "helpTipsInit runs at startup");
assert.ok(html.includes('.lc-tip {'), "tooltip style present");

console.log(`help tips: ${ids.length} entries OK`);
