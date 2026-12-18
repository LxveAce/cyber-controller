"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {createHarness} = require("./workspace/harness.cjs");
const routes = require("../src/ui/web/workspace/kit/routes.js");
const catalog = require("../src/ui/web/workspace/kit/routes.json");
const wifi = require("../src/ui/web/workspace/pages/settings/preferences/wifi.json");

global.WorkspaceRoutes = routes;
require("../src/ui/web/workspace/pages/settings/preferences/wifi.js");
delete global.WorkspaceRoutes;

async function mount(attempt) {
  const doc = new EventTarget();
  const win = doc.defaultView = new EventTarget();
  const nodes = [];
  doc.createElement = tag => {
    const node = {ownerDocument: doc, tag, append() {}, setAttribute() {}, remove() {}, focus() {}};
    nodes.push(node);
    return node;
  };
  const router = routes.createRouter({...catalog, modules: [
    {slug: "preferences", page: "preferences", panels: [wifi]}
  ]});
  const context = {requests: {}, documentId: "local", revision: 1, registry: {reason: () => ""}, attempt};
  const view = await router.mountPage("preferences", null, doc.createElement("main"), context);
  const buttons = nodes.filter(n => n.tag === "button");
  const [read, open, probe] = buttons;
  assert.deepEqual(buttons.map(b => b.type), ["button", "button", "button"]);
  return {view, context, win, read, open, probe, choice: nodes.find(n => n.tag === "select"),
    text: () => nodes.map(n => n.textContent).join(" ")};
}

test("offline setup returns to a local read only, even when focus precedes the reply", async () => {
  const harness = createHarness({routes: {
    "POST /preferences.wifiStatus": {body: {local: {network: "<guest>", saved: [], host: "offline"}}}
  }});
  let finish;
  const ui = await mount(async (id, data) => {
    assert.deepEqual(data, {});
    if (id === "preferences.wifiSetup") return new Promise(resolve => { finish = resolve; });
    const response = await harness.fetch("/" + id, {method: "POST"});
    return {state: "done", result: await response.json()};
  });
  assert.equal(harness.calls.length, 0);
  const pending = ui.open.onclick();
  ui.win.dispatchEvent(new Event("focus"));
  finish({state: "done", result: {requested: true}});
  await pending;
  await new Promise(resolve => setImmediate(resolve));
  assert.match(ui.text(), /<guest>.*None.*Offline/);
  ui.win.dispatchEvent(new Event("focus"));
  assert.deepEqual(harness.calls.map(c => c.key), ["POST /preferences.wifiStatus"]);
  ui.view.destroy();
  assert.deepEqual(ui.context.requests, {});
});

test("edits invalidate the displayed service result and update the palette", async () => {
  const ui = await mount(async (id, request) => {
    assert.equal(id, "preferences.wifiCheck");
    assert.deepEqual(request, {service: "wdgwars"});
    return {state: "done", result: {local: {host: "addressed"}, state: "rejected",
      label: "WDG Wars", service: "wdgwars", status: 403}};
  });
  ui.choice.value = "wdgwars";
  ui.choice.onchange();
  await ui.probe.onclick();
  assert.match(ui.text(), /WDG Wars.*rejected.*HTTP 403/);
  ui.choice.value = "wardrift";
  ui.choice.onchange();
  assert.doesNotMatch(ui.text(), /HTTP 403/);
  assert.deepEqual(ui.context.requests["preferences.wifiCheck"], {service: "wardrift"});
  ui.view.destroy();
});

test("access changes clear private results, reject late replies and release focus listeners", async () => {
  let finish;
  const ui = await mount(() => new Promise(resolve => { finish = resolve; }));
  const pending = ui.read.onclick();
  ui.view.update({...ui.context, revision: 2, registry: {reason: () => "Access denied"}});
  finish({state: "done", result: {local: {network: "previous"}}});
  await pending;
  assert.doesNotMatch(ui.text(), /previous/);
  assert.match(ui.text(), /Access denied/);
  assert.ok([ui.read, ui.open, ui.probe, ui.choice].every(n => n.disabled));
  ui.view.destroy();
  assert.equal(ui.read.onclick, null);
  assert.equal(ui.choice.onchange, null);
});
