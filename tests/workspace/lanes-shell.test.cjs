"use strict";

// What the browser test cannot hold: map reads, which need a local map server; a failed page,
// which the browser leaves at once; the frame between a withdrawal's result and its drawing;
// and session storage that refuses a write. The shell runs here under node with a stand-in
// window, as door.test.cjs runs it.

const assert = require("node:assert/strict");
const test = require("node:test");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");

async function shell({route, capabilities}) {
  const nodes = {};
  const listeners = {};
  const waiting = new Map();
  const sent = [];
  const stored = new Map();
  const refuse = new Set();
  let frame, loads = 0;
  function element(tag) {
    const el = {tag, children: [], events: [], dataset: {}, style: {},
      append(...items) { this.children.push(...items); }, prepend() {}, setAttribute() {},
      focus() {}, remove() {}, replaceChildren() {}, addEventListener() {},
      dispatchEvent(event) { el.events.push(event); }, querySelector: () => null,
      querySelectorAll: () => []};
    return el;
  }
  const doc = {body: element("body"), createElement: element, visibilityState: "visible",
    getElementById: id => nodes[id] ||= element(id), querySelector: () => element("div"),
    querySelectorAll: () => [], dispatchEvent() {},
    addEventListener(type, listener) { (listeners[type] ||= []).push(listener); }};
  // A probe reads a board, so it goes as an act with no review. A withdrawal is reviewed.
  const command = id => ({id, label: id === "withdraw" ? "Withdraw owed stop" : id,
    page: route.slug, menuPath: ["View", id], shortcut: null,
    dangerClass: id === "withdraw" ? ["WRITES"] : ["READ"], qualifiers: [],
    confirmation: id === "withdraw" ? "required" : "none",
    outputs: id === "probe" ? [{type: "serial-line", redact: []}] : []});
  const registry = {commands: [], reason: () => "", revision: "fresh",
    resolve: event => command(event.id)};
  const win = {document: doc, navigator: {onLine: true}, addEventListener() {}, location: {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    CCMenus: {load: async request => {
      if (++loads > 1) await request("/api/work/commands", {});
      return registry;
    }, mount: () => ({})},
    CCWorkspacePalette: {mount: () => ({})},
    CCWorkspaceTokens: {symbol: () => element("svg")},
    CCDock: {mount: () => ({find() {}, update() {}, destroy() {}})},
    sessionStorage: {getItem: key => stored.get(key) ?? null,
      setItem(key, value) {
        if (refuse.delete(key)) throw new DOMException("Storage is full.", "QuotaExceededError");
        stored.set(key, value);
      }},
    WorkspaceFrame: {mount(_, adapters) {
      frame = adapters;
      return {update() {}, destroy() {}, refreshSafety() {}, confirmWithdrawal: async () => true,
        compose: () => ({followStart() {}, update() {}, files() {}, destroy() {}})};
    }},
    fetch(url, options) {
      if (url === "/api/work/commands") {
        return Promise.resolve(Response.json({registry: {}, document: {documentId: "doc",
          revision: 3, context: "owed", capabilities: {owed: true}}}));
      }
      if (url !== "/api/work/invoke") return Promise.resolve(Response.json({}));
      const body = JSON.parse(options.body);
      sent.push(body.id);
      if (body.id === "withdraw" && !options.headers["X-Workspace-Decision"]) {
        return Promise.resolve(Response.json({decision: "challenge", consequences: "Write"},
          {status: 428}));
      }
      const result = body.id === "withdraw" ? {status: 200, body: {stop: {...body.request,
        state: "withdrawn"}, owed_stops: []}} : {id: body.id};
      return new Promise(resolve => {
        const queue = waiting.get(body.id) || [];
        queue.push(() => resolve(Response.json({id: body.id, documentId: "doc",
          revision: body.revision, result})));
        waiting.set(body.id, queue);
      });
    }};
  const initial = {route: {...route, refs: {}}, role: "operator", capabilities, csrf: "proof",
    documentId: "doc", scope: route.slug, revision: 3, receiptKey: "session"};
  const app = await boot(win, initial, {...catalog, modules: []});
  const tick = () => new Promise(setImmediate);
  return {app, frame, sent, refuse,
    announced: () => nodes["command-announcement"].textContent,
    // The labels a reload would show as sent with no result seen.
    unseen: () => JSON.parse(stored.get("workspace.unseen") ?? '{"items": []}').items
      .map(entry => entry.label),
    drawn: () => nodes.document.events.filter(event => event.type === "workspace-map")
      .map(event => event.detail.id),
    // What the frame does when a page script throws: drop what is unconfirmed, then say so.
    fail() {
      frame.emit("cancelConfirmation", {});
      for (const listener of listeners.workspacePageFailed || []) {
        listener({type: "workspacePageFailed", detail: {kind: "Error", documentId: "doc"}});
      }
    },
    stop() { frame.emit("cancelConfirmation", {}); },
    async release(id) {
      while (!waiting.get(id)?.length) await tick();
      waiting.get(id).shift()();
    }};
}

const map = () => shell({route: {slug: "map", stage: "analyze"},
  capabilities: {local: true, "placeRead.map.tiles": true, "placeRead.map.trails": true}});

test("a map read of another command does not cancel one already asked", async () => {
  const page = await map();
  const tiles = page.app.attempt("map.tiles", {});
  const trails = page.app.attempt("map.trails", {});
  await page.release("map.trails");
  await page.release("map.tiles");
  assert.deepEqual([(await tiles).state, (await trails).state], ["done", "done"]);
  assert.deepEqual(page.drawn(), ["map.trails", "map.tiles"]);
});

test("a newer map read of the same command replaces the older, which is never drawn", async () => {
  const page = await map();
  const older = page.app.attempt("map.tiles", {});
  const newer = page.app.attempt("map.tiles", {});
  await page.release("map.tiles");
  await page.release("map.tiles");
  assert.deepEqual([(await older).state, (await newer).state], ["stale", "done"]);
  assert.deepEqual(page.drawn(), ["map.tiles"]);
});

test("a failed page drops the reads it still waits for", async () => {
  const page = await shell({route: {slug: "nodes", stage: "devices"}, capabilities: {}});
  const read = page.app.attempt("nodes.refresh", {});
  page.fail();
  await page.release("nodes.refresh");
  assert.equal((await read).state, "refused");
});

test("STOP ALL keeps the reads it finds waiting", async () => {
  const page = await shell({route: {slug: "nodes", stage: "devices"}, capabilities: {}});
  const read = page.app.attempt("nodes.refresh", {});
  page.stop();
  await page.release("nodes.refresh");
  assert.equal((await read).state, "done");
});

const nodesPage = () => shell({route: {slug: "nodes", stage: "devices"}, capabilities: {}});

test("a withdrawal stays owed to the next page until the frame has taken its result",
  async () => {
    const page = await nodesPage();
    const asked = page.frame.requestWithdrawal({port: "COM7", owed_id: 4});
    await page.release("withdraw");
    const result = await asked;
    assert.deepEqual(page.unseen(), ["Withdraw owed stop"], "a reload here shows the line");
    // The frame reads the result and draws it in the same task.
    const {status, body} = result;
    assert.deepEqual([status, body.stop.state], [200, "withdrawn"]);
    assert.deepEqual(page.unseen(), []);
  });

test("a refused write of the record is announced, and the act is still sent", async () => {
  const page = await nodesPage();
  page.refuse.add("workspace.unseen");
  const first = page.app.attempt("probe", {});
  await new Promise(setImmediate);
  assert.equal(page.announced(),
    "The result of probe can only be shown on this page. Stay on it until it ends.");
  assert.deepEqual(page.sent, ["probe"]);
  assert.deepEqual(page.unseen(), []);
  await page.release("probe");
  assert.equal((await first).state, "done");

  const second = page.app.attempt("probe", {});
  await new Promise(setImmediate);
  assert.deepEqual(page.unseen(), ["probe"]);
  await page.release("probe");
  assert.equal((await second).state, "done");
  assert.deepEqual(page.unseen(), []);
});
