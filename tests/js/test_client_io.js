/*
 * Input/Output tab: patch edits on the draft (no DOM).
 *
 * Runs the real ioPatch / ioDefaultOutput / ioUsedBy helpers from
 * static/index.html under plain Node and checks that:
 *   - picking a plugin gives QLC+-like defaults (Art-Net universe u-1),
 *   - a dongle moved to another universe leaves its old one,
 *   - clearing an input turns passthrough off,
 *   - the output text names the USB device and its serial.
 *
 * Run: node tests/js/test_client_io.js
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

const names = ["ioDefaultUniverse", "ioEntry", "ioUsbDevice", "ioUsedBy", "ioDefaultOutput", "ioDefaultInput", "ioPatch", "ioOutputText"];
const src = `
  const IO_UNIVERSES = 4;
  const IO_PLUGIN_NAMES = { none: "None", qlc: "QLC+ 5 bridge", artnet: "Art-Net", sacn: "E1.31 (sACN)", dmx_usb: "DMX USB" };
  const ioUi = { draft: null, devices: null };
  let rendered = 0;
  function ioRender() { rendered++; }
  function ioSetStatus() {}
  ${names.map(extractFunction).join("\n")}
  return { ioUi, ioPatch, ioOutputText, ioDefaultUniverse, rendered: () => rendered };
`;
const io = new Function(src)();
io.ioUi.draft = [1, 2, 3, 4].map(io.ioDefaultUniverse);
io.ioUi.devices = { usb: { devices: [{ port: "COM4", name: "FT232R USB UART", serial: "AB0KT9HX" }] } };

io.ioPatch(2, "output", "artnet", "");
assert.deepStrictEqual(io.ioUi.draft[1].output, { plugin: "artnet", enabled: true, ip: "255.255.255.255", universe: 1 });
io.ioPatch(3, "output", "sacn", "");
assert.strictEqual(io.ioUi.draft[2].output.universe, 3);

io.ioPatch(1, "output", "dmx_usb", "COM4");
assert.strictEqual(io.ioUi.draft[0].output.port, "COM4");
assert.strictEqual(io.ioUi.draft[0].output.mode, "open", "FT232R defaults to Open TX");
io.ioUi.devices.usb.devices.push({ port: "COM7", name: "DMX USB PRO", serial: "EN1" });
io.ioPatch(3, "output", "dmx_usb", "COM7");
assert.strictEqual(io.ioUi.draft[2].output.mode, "open", "Open TX is the default for every dongle");
io.ioPatch(3, "output", "none", "");
io.ioPatch(4, "output", "dmx_usb", "COM4");
assert.strictEqual(io.ioUi.draft[0].output.plugin, "none", "dongle left universe 1");
assert.strictEqual(io.ioUi.draft[3].output.port, "COM4");
assert.deepStrictEqual(io.ioOutputText(io.ioUi.draft[3].output), ["FT232R USB UART (S/N: AB0KT9HX)", "COM4 · Open TX"]);

io.ioPatch(2, "input", "artnet", "");
assert.deepStrictEqual(io.ioUi.draft[1].input, { plugin: "artnet", universe: 1 });
io.ioUi.draft[1].passthrough = true;
io.ioPatch(2, "input", "none", "");
assert.strictEqual(io.ioUi.draft[1].passthrough, false);
assert.ok(io.rendered() > 0);

console.log("test_client_io: ok");
