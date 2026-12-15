"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/sdr_panel.js");

const receiver = { id: "rtlsdr:one", kind: "rtlsdr", label: "Stick" };
const settle = () => new Promise(resolve => setImmediate(resolve));

async function panel(name, routes, confirm) {
  const doc = fakeDocument(), root = doc.createElement("div");
  doc.getElementById = id => id === "sdr-" + name + "-root" ? root : null;
  doc.createElementNS = (_, tag) => doc.createElement(tag);
  const calls = [];
  let visible = true, timer;
  const data = {
    receivers: { rows: [receiver] },
    state: { available: true, can_delete: true, local: true, active: 0, owners: {}, operations: [] },
    ...routes,
  };
  const app = mount(doc, {
    confirm,
    visible: tab => visible && tab === name,
    csrf: () => "test",
    setTimeout: fn => { timer = fn; },
    clearTimeout: () => { timer = null; },
    fetch: async (url, options) => {
      calls.push({ url, options });
      return { ok: true, json: async () => data[url.slice("/api/sdr/".length)] };
    },
  });
  await app.syncVisibility();
  return { root, calls, data, tick: () => timer(), scheduled: () => !!timer,
    hide() { visible = false; app.syncVisibility(); } };
}

test("jobs advance the record cursor only on the visible decoder tab", async () => {
  const tab = await panel("decoders", {
    decoders: { rows: [{ name: "rtl_433", options: { frequency_hz: { default: 433920000 } } }] },
    jobs: { rows: [{ id: "j", state: "running", decoder: "rtl_433", records: 1, started_at: 1 }] },
    "jobs/j/records?cursor=0&limit=100": { rows: [{ seq: 1, model: "<img>", fields: { temp: 20 } }], next_cursor: 1 },
    "jobs/j/records?cursor=1&limit=100": { rows: [], next_cursor: 1 },
  });
  assert.ok(button(tab.root, "Stop"));
  assert.equal(button(tab.root, "Delete"), undefined);
  await tab.tick();
  assert.match(tab.calls.at(-1).url, /records\?cursor=1&limit=100/);
  assert.match(tab.root.textContent, /<img>/);
  assert.equal(tagged(tab.root, "img").length, 0);
  tab.hide();
  assert.equal(tab.scheduled(), false);
});

test("a finished job needs receiver release and confirmation before deletion", async () => {
  let approved = false;
  const job = { id: "j", receiver_id: receiver.id, decoder: "rtl_433", state: "failed", started_at: 1 };
  const tab = await panel("decoders", {
    decoders: { rows: [] },
    jobs: { rows: [job] },
    state: { can_delete: true, owners: { [receiver.id]: job.id }, operations: [] },
    "jobs/j/records?cursor=0&limit=100": { rows: [{ seq: 1, model: "Sensor" }], next_cursor: 1 },
    "jobs/j/records?cursor=1&limit=100": { rows: [], next_cursor: 1 },
    "jobs/j": { deleted: true },
  }, () => approved);
  assert.equal(button(tab.root, "Delete"), undefined);
  tab.data.state.owners[receiver.id] = null;
  await tab.tick();
  await tab.tick();
  const remove = button(tab.root, "Delete");
  remove.click();
  const deletes = () => tab.calls.filter(c => c.options.method === "DELETE");
  assert.equal(deletes().length, 0);
  assert.match(tab.root.textContent, /Sensor/);
  approved = true;
  tab.data.jobs.rows = [];
  remove.click();
  await settle();
  assert.equal(deletes().length, 1);
  assert.equal(deletes()[0].url, "/api/sdr/jobs/j");
  assert.equal(deletes()[0].options.headers["X-CSRF-Token"], "test");
  assert.doesNotMatch(tab.root.textContent, /Sensor/);
  assert.match(tab.root.textContent, /No decoder jobs/);
});

test("spectrum requires a receiver and replaces old bars on an empty sweep", async () => {
  const bin = { freq_hz: 98100000, power_db: -17.29, width_hz: 100000 };
  const tab = await panel("spectrum", {
    bands: { rows: [{ key: "fm", title: "FM broadcast", low_hz: 88000000, high_hz: 108000000 }] },
    spectrum: { receiver_id: receiver.id, start_hz: 88000000, stop_hz: 108000000,
      state: "ended", rows: [[1, [bin]]], peaks: [bin] },
  });
  const check = button(tab.root, "Check spectrum");
  assert.ok(check.disabled);
  const [select] = tagged(tab.root, "select");
  select.value = receiver.id;
  select.fire("change");
  check.click();
  await settle();
  const post = tab.calls.find(c => c.url === "/api/sdr/spectrum").options;
  assert.equal(post.headers["X-CSRF-Token"], "test");
  assert.equal(JSON.parse(post.body).seconds, 8);
  assert.equal(tagged(tab.root, "rect").length, 1);
  assert.match(tab.root.textContent, /98\.100 MHz · -17\.3 dB/);
  tab.data.spectrum = { ...tab.data.spectrum, rows: [], empty_reason: "No samples." };
  check.click();
  await settle();
  assert.equal(tagged(tab.root, "rect").length, 0);
  assert.match(tab.root.textContent, /No samples/);
});

test("pending correction stays separate while the receiver is busy", async () => {
  const tab = await panel("receivers", {
    programs: { rows: [] },
    receivers: { rows: [{ ...receiver, owner: "other", ppm_applied: 0, ppm_pending: 4 }] },
  });
  assert.match(tab.root.textContent, /Applied 0 ppm · Pending 4 ppm/);
  assert.ok(button(tab.root, "Apply 4 ppm").disabled);
  tab.data.state.owners[receiver.id] = null;
  await tab.tick();
  assert.equal(button(tab.root, "Apply 4 ppm").disabled, false);
});
