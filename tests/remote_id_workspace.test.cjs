"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {fakeDocument, tagged} = require("./fake_dom.cjs");
const routes = require("../src/ui/web/workspace/kit/routes.js");
const manifest = require("../src/ui/web/workspace/kit/routes.json");
const {createRegistry} = require("../src/ui/web/workspace/kit/registry.js");
const panel = require("../src/ui/web/workspace/pages/analyze/offline/remote-id.json");
const [command] = panel.commands;
globalThis.WorkspaceRoutes = routes;
// The page loads its own script before its panels, and the panel reads the shared name check from it.
globalThis.CCOffline = require("../src/ui/web/workspace/pages/analyze/offline.js");
require("../src/ui/web/workspace/pages/analyze/offline/remote-id.js");
delete globalThis.WorkspaceRoutes;

async function open(invoke = assert.fail) {
  const doc = fakeDocument();
  const root = doc.createElement("div");
  const registry = createRegistry({version: 1, revision: "a", commands: panel.commands, disabled: {}},
    {pages: ["offline"], contexts: ["document"], handlers: [command.handler],
      roles: ["viewer", "operator"], capabilities: ["local"]});
  const context = {documentId: "sample", revision: 1, context: "document", registry, invoke,
    requests: {}, capabilities: {local: true}, role: "viewer", host: "browser"};
  const router = routes.createRouter({...manifest, modules: [
    {slug: "offline", page: "offline", panels: [panel]}
  ]});
  const view = await router.mountPage(panel.extends, null, root, context);
  const [file, reveal] = tagged(root, "input");
  const [decode] = tagged(root, "button");
  const select = async sample => {
    file.files = [sample];
    file.fire("change");
    await new Promise(resolve => setImmediate(resolve));
  };
  return {root, file, reveal, decode, select, context, view};
}

function sample(name, data) {
  const blob = new Blob([data]);
  return {name, size: blob.size, arrayBuffer: () => blob.arrayBuffer()};
}

test("a page whose own script did not load keeps the picker closed", async () => {
  const kept = globalThis.CCOffline;
  delete globalThis.CCOffline;
  try {
    const {root, file, reveal, decode, context, view} = await open();
    assert.ok(file.disabled && reveal.disabled && decode.disabled);
    assert.match(root.textContent, /File checks did not load\. Reload this page\./);
    let read = false;
    file.files = [{name: "sample.bin", size: 3, arrayBuffer: async () => { read = true; return new ArrayBuffer(3); }}];
    file.fire("change");
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(!read && decode.disabled && context.requests[command.id] === undefined);
    view.destroy();
  } finally {
    globalThis.CCOffline = kept;
  }
});

test("the extension sends bytes without the filename and starts masked", async () => {
  const sent = [];
  const {select, decode, reveal, context, view} = await open((id, request) => sent.push({id, request}));
  assert.ok(decode.disabled);
  assert.equal(decode.textContent, command.label);
  await select(sample("sample.bin", Uint8Array.of(2, 18, 240)));
  decode.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(sent, [{id: command.id, request: {sample: "0212f0", shared: true}}]);
  reveal.checked = true;
  reveal.fire("change");
  assert.equal(context.requests[command.id].shared, false);
  view.destroy();
  assert.equal(context.requests[command.id], undefined);
});

test("invalid names and sizes fail before a file read, incomplete reads never run", async () => {
  const {select, decode, root} = await open();
  let reads = 0;
  for (const name of ["AUX.txt", "LPT1.bin", "x.exe", "C:stuff.json", "../sample.txt"]) {
    await select({name, size: 1, arrayBuffer() { reads++; }});
    assert.ok(decode.disabled);
    assert.ok(!root.textContent.includes(name));
  }
  await select({name: "large.txt", size: 4097, arrayBuffer() { reads++; }});
  assert.equal(reads, 0);
  await select({...sample("short.bin", "ab"), size: 3});
  assert.ok(decode.disabled);
  assert.match(root.textContent, /Cannot read/);
});

test("a later file, access change or unmount invalidates outstanding work", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const {select, decode, root, context, file, view} = await open(() => pending);
  let read;
  await select({name: "slow.txt", size: 1, arrayBuffer: () => new Promise(resolve => { read = resolve; })});
  await select(sample("next.txt", "abc"));
  read(Uint8Array.of(48));
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.requests[command.id].sample, "abc");
  decode.click();
  view.update({...context, capabilities: {}, revision: 2});
  finish({status: "summarized", shared: true, summary: {Source: "Old result"}});
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(file.disabled && decode.disabled);
  assert.doesNotMatch(root.textContent, /Old result/);
  assert.match(root.textContent, /local workspace/);
  view.destroy();
  assert.equal(root.textContent, "");
});
