"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");

const summary = { networks: 10, open: 1, wpa: 2, wep: 3, other: 4, top_channels: [],
  with_gps: 0, band_24ghz: 10, band_5ghz: 0 };

function fixture() {
  const elements = [];
  const document = {
    addEventListener() {},
    createElement() {
      const element = {
        ownerDocument: document, dataset: {}, value: "sample.csv", options: [],
        closest() {}, hasAttribute() { return false; }, contains() { return true; },
        append() {}, appendChild(child) { return child; }, replaceChildren() {},
        setAttribute() {}, removeAttribute() {}, checkValidity() { return true; },
        get valueAsNumber() { return Number(this.value); },
        addEventListener(type, fn) { this["on" + type] = fn; }
      };
      elements.push(element);
      return element;
    },
    getElementById(id) { return id === "subpanel-map-flock" ? null : this.createElement(); }
  };
  return { document, elements, text: () => elements.map(e => e.textContent).join(" ") };
}

test("Map includes every WiGLE group after analysis", async () => {
  const { document, elements, text } = fixture();
  const source = fs.readFileSync(require.resolve("../src/ui/web/static/map_files.js"), "utf8");
  vm.runInNewContext(source, {
    document, window: {}, fetch: async () => ({ json: () => ({ ok: true, summary, count: 0 }) })
  });
  await elements.find(e => e.textContent === "Analyze WiGLE CSV").onclick();
  assert.match(text(), /Open: 1 .*WPA: 2 .*WEP: 3 .*Other or unknown: 4/);
});
