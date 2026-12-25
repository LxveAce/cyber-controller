"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {fakeDocument, tagged} = require("./fake_dom.cjs");
const {createHarness} = require("./workspace/harness.cjs");
const {createRegistry} = require("../src/ui/web/workspace/kit/registry.js");
const routes = require("../src/ui/web/workspace/kit/routes.js");
const catalog = require("../src/ui/web/workspace/kit/routes.json");
const panel = require("../src/ui/web/workspace/pages/analyze/offline/inspect.json");
const [command] = panel.commands;
globalThis.WorkspaceRoutes = routes;
// The page loads its own script before its panels, and the panel reads the shared name check from it.
globalThis.CCOffline = require("../src/ui/web/workspace/pages/analyze/offline.js");
require("../src/ui/web/workspace/pages/analyze/offline/inspect.js");
delete globalThis.WorkspaceRoutes;

const settle = () => new Promise(resolve => setImmediate(resolve));

async function mount(invoke = assert.fail) {
  const registry = createRegistry({version: 1, revision: "test", commands: panel.commands, disabled: {}},
    {pages: ["offline"], contexts: ["document"], handlers: [command.handler],
      roles: ["operator", "viewer"], capabilities: ["local"]});
  const context = {registry, invoke, requests: {}, host: "browser", context: "document",
    documentId: "capture", revision: 1, role: "viewer", capabilities: {local: true}};
  const root = fakeDocument().createElement("main");
  const router = routes.createRouter({...catalog, modules: [
    {slug: "offline", page: "offline", panels: [panel]}
  ]});
  const view = await router.mountPage("offline", null, root, context);
  const [file] = tagged(root, "input");
  const [choose, inspect] = tagged(root, "button");
  async function select(name, blob) {
    file.files = [{name, size: blob.size, arrayBuffer: () => blob.arrayBuffer()}];
    file.fire("change");
    await settle();
  }
  return {root, view, context, file, choose, inspect, select};
}

test("a page whose own script did not load keeps the picker closed", async () => {
  const kept = globalThis.CCOffline;
  delete globalThis.CCOffline;
  try {
    const {root, view, context, file, choose, inspect, select} = await mount();
    assert.ok(file.disabled && choose.disabled && inspect.disabled);
    assert.match(root.textContent, /File checks did not load\. Reload this page\./);
    let read = false;
    file.files = [{name: "sample.cap", size: 3, arrayBuffer: async () => { read = true; return new ArrayBuffer(3); }}];
    file.fire("change");
    await settle();
    assert.ok(!read && inspect.disabled && context.requests[command.id] === undefined);
    view.destroy();
  } finally {
    globalThis.CCOffline = kept;
  }
});

test("the picker and menu share only the current bytes and selection number", async () => {
  const harness = createHarness({routes: {"POST /api/work/invoke": {body: {
    kind: "captureInspection", status: "summarized", size: 3, summary: {Channels: null, Packets: 0}
  }}}});
  const {root, view, context, file, choose, inspect, select} = await mount(async (id, request) => {
    assert.equal(id, command.id);
    assert.equal(request, context.requests[id]);
    const reply = await harness.fetch("/api/work/invoke", {method: "POST"});
    return {...await reply.json(), selection: request.selection};
  });
  let opened = false;
  file.addEventListener("click", () => { opened = true; });
  choose.click();
  assert.ok(opened && inspect.disabled);
  await select("private.cap", new Blob([Uint8Array.of(0, 128, 255)]));
  const request = context.requests[command.id];
  assert.deepEqual(Object.keys(request).sort(), ["data", "selection"]);
  assert.equal(request.data, "AID/");
  assert.equal(inspect.textContent, command.label);
  inspect.click();
  await settle();
  assert.equal(harness.calls.length, 1);
  assert.match(root.textContent, /3 bytesChannelsUnknownPackets0/);
  assert.doesNotMatch(root.textContent, /private|AID/);
  await select("next.pcapng", new Blob(["xyz"]));
  assert.notEqual(request.selection, context.requests[command.id].selection);
  assert.doesNotMatch(root.textContent, /3 bytes/);
  view.destroy();
  assert.equal(context.requests[command.id], undefined);
  assert.equal(root.textContent, "");
});

test("remote names, devices, unsupported files and size limits fail before reads", async () => {
  const {root, inspect, select, context} = await mount();
  let reads = 0;
  for (const name of ["https://invalid.example/a.cap", "\\\\share\\x.pcap", "C:a.pcap", "NUL.cap",
    "COM1.pcapng", "LPT² .json", "x\u202epcap.cap", "private.exe"]) {
    await select(name, {size: 1, arrayBuffer() { reads++; }});
    assert.ok(inspect.disabled && !root.textContent.includes(name));
  }
  for (const size of [0, 46081]) await select("capture.cap", {size, arrayBuffer() { reads++; }});
  assert.equal(reads, 0);
  await select("short.cap", {size: 2, arrayBuffer: () => new ArrayBuffer(1)});
  assert.match(root.textContent, /whole file/);
  assert.equal(context.requests[command.id], undefined);
});

test("a changed file or document discards stale reads and replies", async () => {
  let read, reply;
  const {view, root, inspect, choose, select, context} = await mount(() => new Promise(resolve => {
    reply = resolve;
  }));
  await select("slow.cap", {size: 1, arrayBuffer: () => new Promise(resolve => { read = resolve; })});
  await select("ready.cap", new Blob(["a"]));
  read(new ArrayBuffer(1));
  await settle();
  assert.equal(context.requests[command.id].data, "YQ==");
  const {selection} = context.requests[command.id];
  inspect.click();
  view.update({...context, revision: 2, capabilities: {local: false}});
  reply({kind: "captureInspection", selection, status: "summarized", summary: {Format: "Old result"}});
  await settle();
  assert.ok(choose.disabled && inspect.disabled);
  assert.match(root.textContent, /on this computer/);
  assert.doesNotMatch(root.textContent, /Old result/);
  assert.equal(context.requests[command.id], undefined);
});
