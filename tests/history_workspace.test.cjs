"use strict";

const assert = require("node:assert/strict");
const {test} = require("node:test");
const {setImmediate: settled} = require("node:timers/promises");
const {button, fakeDocument} = require("./fake_dom.cjs");
const routes = require("../src/ui/web/workspace/kit/routes.js");
const manifest = require("../src/ui/web/workspace/pages/analyze/evidence/history.json");
const bindings = require("../src/ui/web/workspace/handlers/route_history.json");

let mount;
global.WorkspaceRoutes = {registerExtension(slug, name, render) {
  assert.equal(slug, manifest.extends);
  assert.equal(name, manifest.name);
  routes.registerExtension(slug, name, render);
  mount = render;
}};
require("../src/ui/web/workspace/pages/analyze/evidence/history.js");
delete global.WorkspaceRoutes;

function harness(invoke) {
  const root = fakeDocument().createElement("div");
  const context = {requests: {}, registry: {reason: () => null}, invoke, revision: 1};
  const panel = mount(root, context);
  return {root, context, panel};
}

function sample(page = 1) {
  return {page, pages: 2, revision: "sample", running: true, retained: 6, alerts: 6,
    dropped: 3, history_dropped: 0, logged: 4, log_errors: 1, low_space: 1, errors: [],
    active: 4, flagged: 5, flagged_active: 3, as_of: 1800000000,
    rows: Array.from({length: page === 1 ? 5 : 1}, (_, index) => ({
      number: (page === 1 ? 6 : 1) - index, category: page === 1 ? "Camera" : "Tile",
      time_utc: 1800000000 - index, confidence: "medium", transport: "ble"
    }))};
}

test("discovery keeps export reviewed and local and the pager read-only", () => {
  assert.equal(manifest.extends, "evidence");
  assert.equal(manifest.name, "history");
  assert.equal(bindings.bindings.length, 4);
  for (const entry of bindings.bindings) {
    const command = manifest.commands.find(item => item.id === entry.id);
    const save = entry.id === "reconHistory.export";
    assert.equal(entry.scope, "evidence");
    assert.equal(command.handler, entry.handler);
    assert.deepEqual(command.dangerClass, entry.classes);
    assert.deepEqual(entry.classes, [save ? "SHARES" : "READ"]);
    assert.equal(command.confirmation, save ? "required" : "none");
    assert.equal(command.prerequisites[0].capability, "local");
    if (save) assert.deepEqual(command.roles, ["operator"]);
  }
});

test("Page Down and Page Up use the retained set and leave document shortcuts alone", async () => {
  const calls = [];
  const {root, panel} = harness(async (id, request) => {
    calls.push([id, request]);
    return sample(id === "reconHistory.older" ? 2 : 1);
  });
  await settled();
  assert.match(root.textContent, /Camera/);
  assert.equal(button(root, "Newer alerts").disabled, true);
  assert.equal(root.fire("keydown", {key: "PageDown", ctrlKey: true}).prevented, false);
  assert.ok(root.fire("keydown", {key: "PageDown"}).prevented);
  await settled();
  assert.match(root.textContent, /Tile/);
  assert.equal(button(root, "Older alerts").disabled, true);
  assert.equal(root.fire("keydown", {key: "PageDown"}).prevented, false);
  assert.ok(root.fire("keydown", {key: "PageUp"}).prevented);
  await settled();
  assert.deepEqual(calls, [["reconHistory.refresh", {}],
    ["reconHistory.older", {page: 1, record: "sample"}],
    ["reconHistory.newer", {page: 2, record: "sample"}]]);
  panel.unmount();
  assert.equal(root.textContent, "");
});

test("a denied revision and a closed page discard late replies", async () => {
  let finish;
  const {root, context, panel} = harness(() => new Promise(resolve => { finish = resolve; }));
  panel.update({...context, revision: 2, registry: {reason: () => "Access denied."}});
  finish(sample());
  await settled();
  assert.match(root.textContent, /Access denied/);
  assert.doesNotMatch(root.textContent, /Camera/);
  panel.update({...context, revision: 3});
  panel.unmount();
  finish(sample());
  await settled();
  assert.equal(root.textContent, "");
});

test("an empty read disables paging and export", async () => {
  const {root} = harness(async id => id === "reconHistory.refresh" ?
    {...sample(), rows: [], retained: 0, alerts: 0, pages: 1} : null);
  await settled();
  assert.match(root.textContent, /No retained alerts/);
  assert.ok(button(root, "Older alerts").disabled);
  assert.ok(button(root, "Export redacted JSON · SHARES").disabled);
});

test("a refused page keeps the previous counts marked stale until refresh", async () => {
  const {root, context, panel} = harness(async id => id === "reconHistory.refresh" ? sample() : null);
  await settled();
  button(root, "Older alerts").click();
  await settled();
  assert.match(root.textContent, /may be stale/);
  assert.match(root.textContent, /6 retained/);
  button(root, "Refresh history").click();
  await settled();
  assert.doesNotMatch(root.textContent, /stale/);
  panel.unmount();
  assert.equal(context.requests["reconHistory.export"], undefined);
});
