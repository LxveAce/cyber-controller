"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {fakeDocument, tagged, button} = require("./fake_dom.cjs");
let mount;
global.WorkspaceRoutes = {registerExtension(page, name, render) { mount = render; }};
global.CCGrid = {mount() { return {load() {}, destroy() {}}; }};
require("../src/ui/web/workspace/pages/capture/capture-packets/wire-capture.js");

test("unknown owners do not use up the last recording or offer removal", async () => {
  const doc = fakeDocument();
  doc.body = {dataset: {}};
  const create = doc.createElement;
  doc.createElement = tag => Object.assign(create(tag), {dataset: {}, selectedOptions: []});
  const root = doc.createElement("div");
  root.closest = () => root;
  const view = mount(root, {requests: {}, registry: {reason() {}}, async invoke() { return true; }});
  await new Promise(resolve => setImmediate(resolve));
  const [adapter, saved] = tagged(root, "select");
  adapter.value = "local";
  const ack = tagged(root, "input").find(node => node.type === "checkbox");
  ack.checked = true;
  saved.value = "unknown";
  const row = {runId: saved.value, created: 1, files: ["frames-1.pcap"], recovered: true};
  const render = ownerUnknown => root.fire("result", {detail: {kind: "liveCapture",
    state: "idle", rows: [], fields: [], runLimit: 1, saved: [{...row, ownerUnknown}]}});
  render(true);
  assert.match(root.textContent, /0 of 1 recordings/);
  assert.match(saved.textContent, /recovered/i);
  assert.match(saved.textContent, /owner unknown/i);
  assert.match(root.textContent, /captures\/live\/unknown/);
  assert.equal(button(root, "Start capture").disabled, false);
  assert.equal(button(root, "Remove recording").disabled, true);
  assert.equal(button(root, "Analyze frames-1.pcap"), undefined);
  render(false);
  assert.match(root.textContent, /1 of 1 recordings/);
  assert.equal(button(root, "Start capture").disabled, true);
  assert.equal(button(root, "Remove recording").disabled, false);
  assert.ok(button(root, "Analyze frames-1.pcap"));
  view.unmount();
});
