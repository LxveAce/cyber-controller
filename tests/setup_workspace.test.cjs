"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {fakeDocument, tagged} = require("./fake_dom.cjs");
const manifest = require("../src/ui/web/workspace/pages/devices/protection/setup.json");
const [command] = manifest.commands;
let mount;
global.WorkspaceRoutes = {
  registerExtension(slug, name, create) {
    assert.equal(slug, manifest.extends);
    assert.equal(name, manifest.name);
    mount = create;
  }
};
require("../src/ui/web/workspace/pages/devices/protection/setup.js");
delete global.WorkspaceRoutes;

function panel(attempt, options = {}) {
  const root = fakeDocument().createElement("div");
  const context = {registry: {commands: [command], reason: () => null}, connected: true,
    invoke: async id => {
      assert.equal(id, "protection.steps");
      return {chips: ["esp32", "esp32s3"], sizes: ["4MB", "8MB"],
        variants: ["fork", "guardian"], steps: "Check the board."};
    },
    madeHere: true, localOnly: true, requests: {}, attempt, ...options};
  const view = mount(root, context);
  const [button] = tagged(root, "button");
  return {root, context, button, view, inputs: tagged(root, "select")};
}

test("offline and non-local documents cannot submit or supply menu requests", () => {
  for (const missing of ["connected", "madeHere", "localOnly"]) {
    const {root, button, context} = panel(assert.fail, {[missing]: false});
    assert.equal(button.disabled, true);
    assert.match(root.textContent, /Reconnect|this computer/);
    assert.deepEqual(context.requests, {});
    button.click();
  }
});

test("edits replace the menu draft and a new revision ignores old replies", async () => {
  const pending = Promise.withResolvers();
  const calls = [];
  const {inputs, context, root, view, button} = panel((id, data) => {
    calls.push([id, data]);
    return pending.promise;
  });
  await Promise.resolve();
  const [chip, flash, layout] = inputs;
  chip.value = "esp32s3";
  flash.value = "8MB";
  layout.value = "guardian";
  layout.fire("change");
  const draft = {chip: "esp32s3", flash_size: "8MB", variant: "guardian"};
  assert.deepEqual(context.requests[command.id], draft);
  button.click();
  button.click();
  assert.deepEqual(calls, [[command.id, draft]]);
  assert.ok(inputs.every(node => node.disabled));
  view.update({...context, connected: false});
  pending.resolve({state: "done", result: {bundleRef: "old", sha256: "a".repeat(64)}});
  await pending.promise;
  assert.doesNotMatch(root.textContent, /old|SHA-256/);
  view.unmount();
  assert.equal(root.children.length, 0);
  assert.deepEqual(context.requests, {});
});

test("unknown outcomes never claim success or cancellation", async () => {
  const {button, root} = panel(async () => ({state: "unknown"}));
  await Promise.resolve();
  button.click();
  await Promise.resolve();
  assert.match(root.textContent, /unknown/);
  assert.doesNotMatch(root.textContent, /saved|cancelled/i);
});
