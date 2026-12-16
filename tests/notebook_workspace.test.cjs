"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/sdr_panel.js");

function sweep(id, receiver_id, time, freq_hz, power_db) {
  const peak = { freq_hz, power_db, width_hz: 100000 };
  return { id, receiver_id, start_hz: 88000000, stop_hz: 108000000, state: "ended",
    rows: [[time, [peak]]], peaks: [peak] };
}

const a = sweep("first", "rtlsdr:one", 200, 99100000, -40);
const b = sweep("second", "hackrf:two", 100, 99200000, -32);
const list = "spectrum?cursor=0&limit=50";
function page(...results) {
  return { rows: results.map(r => ({ ...r, time_utc: r.rows[0]?.[0] ?? null, rows: r.rows.length })) };
}

async function workspace(routes) {
  const doc = fakeDocument(), root = doc.createElement("div"), sticks = doc.createElement("div");
  doc.getElementById = id => ({ "sdr-spectrum-root": root, "sdr-receivers-root": sticks })[id];
  doc.createElementNS = (_, tag) => doc.createElement(tag);
  const calls = [];
  let active = "receivers";
  const data = {
    bands: { rows: [] }, state: { owners: {}, operations: [], local: true },
    "spectrum/first": a, "spectrum/second": b, ...routes,
  };
  const app = mount(doc, {
    visible: name => active === name,
    clearTimeout() {}, setTimeout() {},
    fetch: async (url, options) => {
      const path = url.slice("/api/sdr/".length);
      calls.push([options.method || "GET", path]);
      return { ok: !!data[path], json: async () => data[path] || { message: "Missing sweep." } };
    },
  });
  await app.syncVisibility();
  active = "spectrum";
  await app.syncVisibility();
  async function click(label) {
    button(root, label).click();
    await new Promise(resolve => setImmediate(resolve));
  }
  await click("Saved sweeps");
  const picker = tagged(root, "select").find(s => s.parentNode.textContent.startsWith("Time and receiver"));
  return { root, picker, click, calls, data };
}

test("compare saved peaks by time and receiver without discovery or measurements", async () => {
  const { root, click, picker, calls } = await workspace({ [list]: page(a, b) });
  assert.ok(picker.children[0].textContent.includes(new Date(200000).toLocaleString()));
  assert.match(picker.children[0].textContent, /rtlsdr:one/);
  assert.match(picker.children[1].textContent, /hackrf:two/);
  await click("Open A");
  picker.value = "second";
  await click("Open B");
  assert.deepEqual(calls, ["bands", "state", list, "spectrum/first", "spectrum/second"].map(p => ["GET", p]));
  assert.equal(tagged(root, "rect").length, 2);
  assert.deepEqual(tagged(root, "td").map(cell => cell.textContent), [
    "Frequency (Hz)", "99100000", "99200000", "100000",
    "Relative power (dB)", "-40.0", "-32.0", "8.0",
  ]);
});

test("missing entries and library refresh errors preserve open charts", async () => {
  const { root, click, picker, data } = await workspace({ [list]: { ...page(a, b), dropped: 1 } });
  assert.match(root.textContent, /Unreadable entries skipped: 1/);
  await click("Open A");
  picker.value = "second";
  data["spectrum/second"] = null;
  await click("Open B");
  assert.match(root.textContent, /Could not open B. Missing sweep/);
  assert.match(root.textContent, /99\.100 MHz · -40\.0 dB/);
  assert.equal(tagged(root, "table").length, 0);
  data["spectrum/second"] = b;
  await click("Open B");
  data[list] = null;
  await click("Reload list");
  assert.match(root.textContent, /Missing sweep/);
  assert.equal(tagged(root, "rect").length, 2);
  assert.match(root.textContent, /B minus A/);
});

test("paging keeps the first sweep and an empty measurement clears only its own comparison", async () => {
  const empty = { ...b, id: "empty", state: "failed", rows: [], peaks: [], empty_reason: "No samples." };
  const { root, click, picker } = await workspace({
    [list]: { ...page(a), has_more: true },
    "spectrum?cursor=50&limit=50": page(b, empty), "spectrum/empty": empty,
  });
  await click("Open A");
  await click("Older");
  assert.equal(picker.value, "second");
  await click("Open B");
  assert.match(root.textContent, /B minus A/);
  picker.value = "empty";
  await click("Open B");
  assert.match(root.textContent, /No samples/);
  assert.doesNotMatch(root.textContent, /B minus A/);
  assert.equal(tagged(root, "rect").length, 1);
  await click("Newer");
  assert.equal(picker.value, "first");
});
