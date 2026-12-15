const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/hostradio_panel.js");

function panel(deps = {}) {
  const doc = fakeDocument();
  const root = doc.createElement("div");
  return { root, ...mount(doc, root, { visible: () => false, ...deps }) };
}

const state = {
  local: true, adapters: [{ interface: "wifi0", label: "<img>", bands: ["5"] }],
  wifi: { available: true }, ble: { available: false, reason: "Bluetooth unavailable" },
  deepscan: { available: true, requested: true, plan: "balanced", fallback: "Scanning normally" },
};

test("shows why a requested listener stayed off and keeps adapter labels as text", () => {
  const { root, render } = panel();
  render({ ...state, capabilities: [{ interface: "wifi0", reason: "needs privilege" }] });
  assert.match(root.textContent, /active scan sends probe requests/);
  assert.match(root.textContent, /needs privilege/);
  assert.match(root.textContent, /Requested balanced · Off · Scanning normally/);
  assert.match(root.textContent, /<img>/);
  assert.equal(tagged(root, "img").length, 0);
  assert.ok(button(root, "Start Bluetooth").disabled);
});

test("drop share requires a frame count and a status refresh keeps edits", () => {
  const { root, render } = panel();
  render(state);
  const input = tagged(root, "input")[0];
  input.value = "in progress";
  const listener = { interface: "wifi0", frames_per_s: 12, dropped: 2 };
  const deepscan = { ...state.deepscan, running: true, listeners: [listener] };
  render({ deepscan });
  assert.match(root.textContent, /12 frames\/s · 2 dropped \(share unavailable\)/);
  render({ deepscan: { ...deepscan, listeners: [{ ...listener, frames: 8 }] } });
  assert.match(root.textContent, /8 accepted · 2 dropped \(20\.0%\)/);
  render({ deepscan: { ...deepscan, listeners: [{ ...listener, frames: 0, dropped: 0 }] } });
  assert.match(root.textContent, /0 accepted · 0 dropped \(share unavailable\)/);
  assert.equal(tagged(root, "input")[0].value, "in progress");
});

test("refresh checks adapters only on request and shows the configured TShark source", async () => {
  let current = { ...state, adapters: [], wifi: { available: true, adapters_checked: false } };
  const calls = [];
  const { root, syncVisibility, render } = panel({
    visible: () => true, csrf: () => "test", setTimeout() {}, clearTimeout() {},
    async fetch(url, options) {
      calls.push({ url, options });
      if (options.method === "POST") {
        current = { ...state, tshark_configured: true, capabilities: [{ interface: "wifi0", available: true }] };
        return { ok: true, json: async () => ({ ok: true, count: 1 }) };
      }
      return { ok: true, json: async () => current };
    },
  });
  syncVisibility();
  await new Promise(setImmediate);
  assert.equal(calls.length, 1);
  assert.match(root.textContent, /Refresh to check Wi-Fi adapters/);
  assert.doesNotMatch(root.textContent, /No Wi-Fi adapters found/);
  assert.ok(button(root, "Start deep scan").disabled);
  button(root, "Refresh adapters").click();
  await new Promise(setImmediate);
  assert.equal(calls[1].url, "/api/hostradio/refresh");
  assert.equal(calls[1].options.method, "POST");
  assert.equal(calls[1].options.headers["X-CSRF-Token"], "test");
  assert.equal(calls[2].url, "/api/hostradio/state");
  assert.match(root.textContent, /Ready/);
  assert.match(root.textContent, /uses the configured TShark path/);
  assert.ok(!button(root, "Start deep scan").disabled);
  render({ local: false, capabilities: [], capabilities_reason: "not looked yet" });
  assert.match(root.textContent, /not looked yet/);
  assert.ok(button(root, "Refresh adapters").disabled);
});

test("polls only while visible and sends the selected adapter with CSRF", async () => {
  let visible = false, timer;
  const calls = [];
  const { root, syncVisibility } = panel({
    visible: () => visible, csrf: () => "test",
    setTimeout(fn, ms) { timer = { fn, ms }; },
    clearTimeout() { timer = null; },
    async fetch(url, options) {
      calls.push({ url, options });
      return { ok: true, json: async () => options.method ? { ok: true, count: 3 } : state };
    },
  });
  syncVisibility();
  assert.equal(calls.length, 0);
  visible = true;
  syncVisibility();
  syncVisibility();
  await new Promise(setImmediate);
  assert.equal(calls.length, 1);
  assert.equal(timer.ms, 2000);
  await timer.fn();
  assert.equal(calls[1].url, "/api/hostradio/state?brief=1");
  button(root, "Sweep now").click();
  await new Promise(setImmediate);
  assert.equal(calls[2].url, "/api/hostradio/sweep");
  assert.equal(calls[2].options.headers["X-CSRF-Token"], "test");
  assert.deepEqual(JSON.parse(calls[2].options.body), { adapter: "wifi0" });
  assert.match(root.textContent, /3 observations/);
  assert.equal(calls[3].url, "/api/hostradio/state");
  visible = false;
  syncVisibility();
  assert.equal(timer, null);
});
