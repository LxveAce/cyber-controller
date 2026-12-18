"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {fakeDocument, tagged, button} = require("./fake_dom.cjs");
const {createHarness} = require("./workspace/harness.cjs");
const {mount} = require("../src/ui/web/workspace/pages/settings/help/launch.js");

const loaded = {kind: "launchModes", mode: "ask", written: true,
  limits: {ask: "", desktop: "", web: "", terminal: "No interactive console.", server: ""}};
const settled = () => new Promise(resolve => setImmediate(resolve));

function fixture(result, denied = null) {
  const doc = fakeDocument();
  const host = new EventTarget();
  doc.getElementById = id => id === "document" ? host : null;
  const root = doc.createElement("div");
  const harness = createHarness({routes: {"POST /api/work/invoke": {body: loaded}}});
  const saved = [];
  const context = {
    registry: {reason: () => denied}, requests: {},
    async attempt(id, request) {
      if (id === "launch.check") {
        const response = await harness.fetch("/api/work/invoke", {method: "POST"});
        return {state: "done", result: await response.json()};
      }
      saved.push([id, request]);
      return result;
    }
  };
  const view = mount(root, context);
  return {root, context, view, saved, harness, host,
    radio: value => tagged(root, "input").find(node => node.value === value),
    save: button(root, "Save launch mode · WRITES")};
}

test("Help distinguishes the two terminals from the server and keeps changes as drafts", async () => {
  const {root, context, view, saved, radio, save} = fixture({state: "refused"});
  await settled();
  assert.match(root.textContent, /server without opening a browser/);
  assert.match(root.textContent, /standalone serial console/);
  assert.match(root.textContent, /workspace Terminal is a dock/);
  assert.ok(radio("terminal").disabled);
  assert.ok(save.disabled && radio("ask").checked);
  radio("web").fire("change");
  assert.deepEqual(context.requests["launch.save"], {mode: "web", previous: "ask"});
  radio("server").fire("change");
  assert.deepEqual(saved, []);
  save.click();
  await settled();
  assert.deepEqual(saved, [["launch.save", {mode: "server", previous: "ask"}]]);
  assert.match(root.textContent, /cancelled or refused/);
  button(root, "Check launch modes").click();
  await settled();
  assert.ok(radio("ask").checked);
  view.unmount();
  assert.equal(root.textContent, "");
  assert.deepEqual(context.requests, {});
});

test("An unknown save outcome requires rechecking the persisted default", async () => {
  const {view, root, radio, save} = fixture({state: "unknown"});
  await settled();
  radio("desktop").fire("change");
  save.click();
  await settled();
  assert.match(root.textContent, /setting unknown/);
  assert.ok(save.disabled);
  view.unmount();
});

test("A late reply cannot restore access after the document changes", async () => {
  const {view, context, root, radio, save} = fixture();
  view.update({...context, registry: {reason: () => "Local only."}});
  await settled();
  assert.ok(save.disabled && radio("desktop").disabled);
  assert.match(root.textContent, /Local only/);
  assert.doesNotMatch(root.textContent, /Saved default/);
  view.unmount();
});

test("Readers without local access get descriptions without a request", () => {
  const {root, view, harness} = fixture(null, "Local only.");
  assert.match(root.textContent, /--ui web --no-browser/);
  assert.deepEqual(harness.calls, []);
  assert.ok(tagged(root, "button").every(node => node.disabled));
  view.unmount();
});
