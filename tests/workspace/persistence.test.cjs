"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument } = require("../fake_dom.cjs");
const { createHarness } = require("./harness.cjs");
const kit = "../../src/ui/web/workspace/kit/";
const persistence = require(kit + "persistence.js");
const contract = require(kit + "persistence.json");
const routes = require(kit + "routes.js");
const catalog = require(kit + "routes.json");
const tokens = require(kit + "tokens.json");

const state = {
  sessionRef: "S", page: "packets", selection: { file: "F", row: "A", pane: "protocols" },
  layouts: { packets: {
    columns: [{ id: "size", width: 144, hidden: false, pinned: true }],
    ratios: { fields: 0.43 }, dockHeight: 144,
  } },
  theme: "light", density: "touch", filterRefs: ["Q", "Q2"], history: ["R"],
};
const reply = {
  version: 1, revision: 3, state, outdated: false,
  tasks: [{ runId: "R", state: "state unknown" }, { runId: "B", state: "Uncertain write" }],
};

function open(fetch, options = {}) {
  const root = fakeDocument().createElement("div");
  const view = routes.mountComponent(persistence, root, {
    documentId: "workspace", revision: 0, tokens, catalog, fetch, csrf: "fixture",
    width: 900, height: 600, router: routes.createRouter(catalog, { authorize: () => true }),
    ...options,
  });
  return { root, view };
}

test("machine contract and two desktop origins share only the server snapshot", async () => {
  assert.equal(contract.version, persistence.version);
  assert.equal(contract.entry, "CCPersistence.mount");
  assert.deepEqual(contract.commands, []);
  assert.deepEqual(contract.state.sort(), Object.keys(state).sort());
  assert.ok(catalog.kit.includes(contract.slug));
  const requests = [];
  let stored = { ...reply, revision: 0 };
  const port = number => async (path, init) => {
    assert.equal(path, "/api/work/state");
    assert.equal(init.cache, "no-store");
    requests.push([number, init.method]);
    if (init.method === "PUT") {
      assert.equal(init.headers["X-CSRF-Token"], "fixture");
      const body = JSON.parse(init.body);
      assert.deepEqual(body, { version: 1, revision: 0, state });
      stored = { ...stored, ...body, revision: 1 };
    }
    return Response.json(stored);
  };
  const first = open(port(4101)).view;
  await first.load();
  await first.save({ ...state, depth: "Pro", mode: "Simple" });
  first.destroy();
  const { view, root } = open(port(5202));
  const restored = await view.load();
  assert.deepEqual(restored.state, state);
  assert.equal(restored.route.href, "/work/analyze/packets?file=F&filter=Q2&pane=protocols");
  assert.deepEqual(restored.tasks, reply.tasks);
  assert.ok(Object.isFrozen(restored.state.layouts.packets.columns[0]));
  assert.match(root.textContent, /Tasks/);
  assert.deepEqual(requests, [[4101, "GET"], [4101, "PUT"], [5202, "GET"]]);
  view.destroy();
  assert.equal(root.textContent, "");
});

test("restore clamps layout to the current viewport and preserves the saved snapshot", async () => {
  const layout = structuredClone(state.layouts.packets);
  layout.ratios.fields = 10;
  layout.columns[0].width = -10;
  layout.dockHeight = 9000;
  const body = { ...reply, state: { ...state, layouts: { packets: layout } } };
  const fake = createHarness({ routes: { "GET /api/work/state": { body } } });
  const restored = await open(fake.fetch).view.load();
  const fitted = restored.state.layouts.packets;
  const available = 900 - parseInt(tokens.layout["splitter-target"]);
  assert.equal(fitted.ratios.fields, 1 - parseInt(tokens.layout["pane-min"]) / available);
  assert.equal(fitted.columns[0].width, parseInt(tokens.density.touch["control-height"]));
  assert.equal(fitted.dockHeight, 600 - parseInt(tokens.layout["pane-min"]));
  assert.equal(layout.ratios.fields, 10);
});

test("unsupported or unsafe data cannot enter a restore or save", async () => {
  const badStates = [
    { ...state, pendingCommand: "private" }, { ...state, consent: true },
    { ...state, selection: { file: "../private" } }, { ...state, history: [{ armed: true }] },
    { ...state, layouts: { packets: { columns: [{ id: "size", command: "private" }] } } },
  ];
  for (const body of [
    { ...reply, version: 0 }, { ...reply, revision: false },
    { ...reply, tasks: [{ runId: "R", state: "running" }] },
    ...badStates.map(state => ({ ...reply, state })),
  ]) {
    const { root, view } = open(async () => Response.json(body));
    await assert.rejects(view.load());
    assert.doesNotMatch(root.textContent, /private/);
  }
  const fake = createHarness({ routes: { "GET /api/work/state": { body: reply } } });
  const { view } = open(fake.fetch);
  await view.load();
  for (const value of badStates) await assert.rejects(view.save(value));
  assert.deepEqual(fake.calls.map(call => call.key), ["GET /api/work/state"]);
});

test("revision conflict requires a reload and never retries automatically", async () => {
  const fake = createHarness({ routes: {
    "GET /api/work/state": { body: { ...reply, outdated: true } },
    "PUT /api/work/state": { status: 409, body: {} },
  } });
  const { root, view } = open(fake.fetch);
  await view.load();
  assert.match(root.textContent, /older/i);
  await assert.rejects(view.save(state));
  assert.match(root.textContent, /reload/i);
  await assert.rejects(view.save(state));
  assert.equal(fake.calls.length, 2);
});

test("late responses cannot replace a newer document, save or destroyed view", async () => {
  const waiting = [];
  const { view, root } = open(() => new Promise(resolve => waiting.push(resolve)));
  const first = view.load();
  const next = view.load();
  waiting[1](Response.json(reply));
  assert.equal((await next).revision, 3);
  waiting[0](Response.json({ ...reply, revision: 2 }));
  assert.equal(await first, null);
  const write = view.save(state);
  view.update({ documentId: "workspace", revision: 1 });
  waiting[2](Response.json({ ...reply, revision: 4 }));
  assert.equal(await write, null);
  const last = view.load();
  view.destroy();
  waiting[3](Response.json(reply));
  assert.equal(await last, null);
  assert.equal(root.textContent, "");
});
