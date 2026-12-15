const { test } = require("node:test");
const assert = require("node:assert/strict");
const { setImmediate } = require("node:timers/promises");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/drive_report_panel.js");

const sessions = [
  { id: "a", name: "<img>", parts: [{ kind: "wigle", index: 0, filename: "first.csv" }] },
  { id: "b", name: "Second" }
];

async function panel(response) {
  const root = fakeDocument().createElement("div");
  const calls = [];
  let visible = false;
  const view = mount(root, {
    visible: () => visible,
    fetch: async (url, { signal }) => {
      calls.push({ url, signal });
      return { ok: true, json: () => url.includes("sessions?") ? { rows: sessions } : response };
    }
  });
  view.syncVisibility();
  assert.equal(calls.length, 0);
  visible = true;
  await view.syncVisibility();
  return { root, calls, hide() { visible = false; view.syncVisibility(); } };
}

test("WiGLE part zero shows salvaged totals and literal findings", async () => {
  const { root, calls } = await panel({
    state: "damaged", message: "Some rows were unreadable.", name: "<img>", part: 0,
    overview: { devices: 1, wifi: 1, bluetooth: 0, ble: 0, bt: 0 },
    rows: 1, damaged_rows: 1, wigle: { networks: 1, with_gps: 1 },
    grade: "C", score: 70, security: [{ mode: "WPA2", count: 1, share: 1 }],
    signal: { bins: [{ label: "Strong", count: 1 }], bands: [] },
    journey: { duration_s: 30 }, findings: ["<script>"]
  });
  const [, part] = tagged(root, "select");
  part.value = "0";
  part.fire("change");
  button(root, "Read report").click();
  await setImmediate();
  assert.equal(calls[1].url, "/api/drive/sessions/a/report?part=0");
  assert.match(root.textContent, /Some rows were unreadable/);
  assert.match(root.textContent, /C \(70\/100\)/);
  assert.equal(tagged(root, "meter")[0].value, 1);
  assert.match(root.textContent, /<script>/);
  assert.equal(tagged(root, "script").length, 0);
});

test("comparison uses whole sessions and flags loss of a band", async () => {
  const { root, calls } = await panel({
    state: "ok", a: "a", b: "b", bands: [{ band: "6", a: 1, b: 0, regression: true }]
  });
  const [, part, other] = tagged(root, "select");
  other.value = "b";
  other.fire("change");
  assert.equal(part.disabled, true);
  button(root, "Compare sessions").click();
  await setImmediate();
  assert.equal(calls[1].url, "/api/drive/compare?a=a&b=b");
  assert.match(root.textContent, /Fewer networks in B on 6 GHz/);
});

test("leaving the report ignores a late result", async () => {
  const { root, calls, hide } = await panel({ state: "empty", message: "No observations." });
  button(root, "Read report").click();
  hide();
  await setImmediate();
  assert.equal(calls[1].signal.aborted, true);
  assert.doesNotMatch(root.textContent, /No observations/);
});
