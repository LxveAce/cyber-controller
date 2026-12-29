"use strict";

// What the browser test cannot hold: map reads, which need a local map server; a failed page,
// which the browser leaves at once; the frame between a withdrawal's result and its drawing;
// and session storage that refuses a write. The shell runs here under node with a stand-in
// window, as door.test.cjs runs it.

const assert = require("node:assert/strict");
const test = require("node:test");
const {status} = require("./workspace-route.cjs");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const {current, stopLog} = require("../../src/ui/web/workspace/kit/frame.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");

async function shell({route, capabilities, newer = false, frameStatus = () => {}, dockStatus = () => {},
  readStatus = () => Response.json(status()), statusFailed = assert.fail}) {
  const nodes = {};
  const listeners = {};
  const waiting = new Map();
  const sent = [];
  const stored = new Map();
  const refuse = new Set();
  const windowListeners = {};
  let frame, log, loads = 0;
  function element(tag) {
    const el = {tag, children: [], events: [], dataset: {}, style: {},
      append(...items) { this.children.push(...items); }, prepend() {}, setAttribute() {},
      focus() {}, remove() {}, replaceChildren() {}, addEventListener() {},
      dispatchEvent(event) { el.events.push(event); }, querySelector: () => null,
      querySelectorAll: () => []};
    return el;
  }
  const doc = {head: element("head"), body: element("body"), createElement: element, visibilityState: "visible",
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
  doc.defaultView = new EventTarget();
  const win = {CCTheme: require("../../src/ui/web/workspace/kit/theme.js"),
    document: doc, navigator: {onLine: true}, location: {},
    setTimeout() {}, clearTimeout() {},
    addEventListener(type, listener) { (windowListeners[type] ||= []).push(listener); },
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    CCMenus: {load: async request => {
      if (++loads > 1) {
        if (newer) return require("../../src/ui/web/workspace/kit/menus.js").load(request);
        await request("/api/work/commands", {});
      }
      return registry;
    }, mount: () => ({update() {}, destroy() {}})},
    CCWorkspacePalette: {mount: () => ({update() {}, destroy() {}})},
    CCWorkspaceTokens: {symbol: () => element("svg")},
    CCDock: {mount: () => ({setStatus: dockStatus, find() {}, update() {}, destroy() {}})},
    sessionStorage: {getItem: key => stored.get(key) ?? null,
      setItem(key, value) {
        if (refuse.delete(key)) throw new DOMException("Storage is full.", "QuotaExceededError");
        stored.set(key, value);
      }},
    // The frame's own stop log runs a withdrawal and keeps its drawn text.
    CCNoticeAudio: {mount: () => ({accept() {}, destroy() {}})},
    WorkspaceFrame: {current, mount(_, adapters) {
      frame = adapters;
      log = stopLog(adapters);
      return {setStatus: frameStatus, statusFailed,
        update() {}, destroy() {}, refreshSafety() {}, confirmWithdrawal: async () => true,
        compose: () => ({followStart() {}, update() {}, files() {}, destroy() {}})};
    }},
    fetch(url, options) {
      if (url === "/api/work/status") return Promise.resolve(readStatus());
      if (url === "/api/work/outcomes/seen") {
        return Promise.resolve(Response.json({seen: JSON.parse(options.body).requestIds}));
      }
      if (url === "/api/work/commands") {
        return Promise.resolve(Response.json({registry: newer ? {version: 999} : {}, document: {documentId: "doc",
          revision: 3, context: "owed", capabilities: {owed: true}}}));
      }
      if (url !== "/api/work/invoke") return Promise.resolve(Response.json({}));
      const body = JSON.parse(options.body);
      sent.push(body.id);
      if (body.id === "inventory.owners") {
        return Promise.resolve(Response.json({id: body.id, documentId: "doc",
          revision: body.revision + 1, result: {devices: []}}));
      }
      if (body.id === "withdraw" && !options.headers["X-Workspace-Decision"]) {
        return Promise.resolve(Response.json({decision: "challenge", consequences: "Write"},
          {status: 428}));
      }
      const result = body.id === "withdraw" ? {status: 200, body: {stop: {...body.request,
        state: "withdrawn"}, owed_stops: []}} : {id: body.id};
      return new Promise(resolve => {
        const queue = waiting.get(body.id) || [];
        queue.push(refused => resolve(refused
          ? Response.json({error: "Refused here.", refused: true}, {status: 403})
          : Response.json({id: body.id, documentId: "doc", revision: body.revision, result,
            requestId: options.headers["X-Workspace-Request"]})));
        waiting.set(body.id, queue);
      });
    }};
  const initial = {route: {...route, refs: {}}, role: "operator", capabilities, csrf: "proof",
    documentId: "doc", scope: route.slug, revision: 3, receiptKey: "session"};
  const app = await boot(win, initial, {...catalog, modules: []});
  const tick = () => new Promise(setImmediate);
  return {app, frame, log, sent, refuse,
    // What the browser does first when the page goes away.
    leave() {
      for (const listener of windowListeners.pagehide || []) listener({type: "pagehide"});
    },
    announced: () => nodes["command-announcement"].textContent,
    // The labels a reload would show as sent with no result seen.
    unseen: () => JSON.parse(stored.get("workspace.unseen") ?? '{"items": []}').items
      .map(entry => entry.label),
    mapped: () => nodes.document.events.filter(event => event.type === "workspace-map")
      .map(event => event.detail.id),
    // What the frame does when a page script throws: drop what is unconfirmed, then say so.
    fail() {
      frame.emit("cancelConfirmation", {});
      for (const listener of listeners.workspacePageFailed || []) {
        listener({type: "workspacePageFailed", detail: {kind: "Error", documentId: "doc"}});
      }
    },
    stop() { frame.emit("cancelConfirmation", {}); },
    async release(id, refused = false) {
      while (!waiting.get(id)?.length) await tick();
      waiting.get(id).shift()(refused);
    }};
}

const map = () => shell({route: {slug: "map", stage: "analyze"},
  capabilities: {local: true, "placeRead.map.tiles": true, "placeRead.map.trails": true}});

test("boot requires status delivery to both the frame and dock", async () => {
  const route = {slug: "map", stage: "analyze"};
  for (const missing of ["frameStatus", "dockStatus"]) {
    await assert.rejects(shell({route, capabilities: {}, [missing]: null}), /setStatus/);
  }
});

test("a denied status read clears the dock immediately, but a temporary failure keeps the jobs", async () => {
  const first = Promise.withResolvers();
  const failures = [];
  const reading = {...status(), operator: true};
  reading.jobs.value.push({kind: "backup", label: "Backup"});
  let dock, code = 200;
  const page = await shell({route: {slug: "firmware", stage: "devices"}, capabilities: {},
    readStatus: () => Response.json(code === 200 ? reading : {}, {status: code}),
    statusFailed(reason, denied) { failures.push([reason, denied]); },
    dockStatus(next) { dock = next; first.resolve(); }});
  await first.promise;
  assert.equal(dock.jobs.value[0].label, "Backup");
  code = 503;
  await page.frame.refreshStatus();
  assert.equal(dock.jobs.value[0].label, "Backup");
  for (const denied of [401, 403]) {
    code = denied;
    await page.frame.refreshStatus();
    assert.deepEqual(failures.at(-1), ["Status read failed (HTTP " + denied + ").", true]);
    assert.equal(dock.jobs, undefined);
    assert.equal(dock.operator, null);
    assert.equal(dock.instance, reading.instance);
    assert.equal(dock.revision, reading.revision);
    code = 200;
    await page.frame.refreshStatus();
    assert.equal(dock.jobs.value[0].label, "Backup");
  }
});

test("a viewer signing back in at the same revision gets the Log access message", async () => {
  const first = Promise.withResolvers();
  const restricted = {value: null, at: null, unknown_because: "Local operator access required."};
  const viewer = {...status(), operator: false, log: restricted, alerts: restricted};
  let dock, code = 200;
  const page = await shell({route: {slug: "firmware", stage: "devices"}, capabilities: {},
    readStatus: () => Response.json(code === 200 ? viewer : {}, {status: code}),
    statusFailed(reason, denied) { assert.equal(denied, true); },
    dockStatus(next) { dock = next; first.resolve(); }});
  await first.promise;
  assert.deepEqual(dock.log, restricted);
  code = 401;
  await page.frame.refreshStatus();
  assert.equal(dock.log, undefined);
  code = 200;
  await page.frame.refreshStatus();
  assert.deepEqual(dock.log, restricted);
  assert.deepEqual(dock.alerts, restricted);
  assert.equal(dock.operator, false);
});

test("a map read of another command does not cancel one already asked", async () => {
  const page = await map();
  const tiles = page.app.attempt("map.tiles", {});
  const trails = page.app.attempt("map.trails", {});
  await page.release("map.trails");
  await page.release("map.tiles");
  assert.deepEqual([(await tiles).state, (await trails).state], ["done", "done"]);
  assert.deepEqual(page.mapped(), ["map.trails", "map.tiles"]);
});

test("a newer map read of the same command replaces the older, which is never drawn", async () => {
  const page = await map();
  const older = page.app.attempt("map.tiles", {});
  const newer = page.app.attempt("map.tiles", {});
  await page.release("map.tiles");
  await page.release("map.tiles");
  assert.deepEqual([(await older).state, (await newer).state], ["stale", "done"]);
  assert.deepEqual(page.mapped(), ["map.tiles"]);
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

test("a newer command list during an inventory refresh explains the unknown result", async () => {
  const page = await shell({route: {slug: "inventory", stage: "devices"}, capabilities: {}, newer: true});
  assert.equal((await page.app.attempt("inventory.owners")).state, "unknown");
  assert.equal(page.announced(), "This page is older than the app. Reload it.");
});

test("a newer command list keeps the withdrawal warning and asks for a reload", async () => {
  const page = await shell({route: {slug: "nodes", stage: "devices"}, capabilities: {}, newer: true});
  const stop = {port: "COM7", owed_id: 4, state: "owed"};
  page.log.updateOwed([stop]);
  await page.log.withdraw(stop);
  assert.equal(page.log.withdrawal, "Withdrawal unavailable. Check the board and Stop results. " +
    "This page is older than the app. Reload it.");
  assert.deepEqual(page.sent, []);
});

const nodesPage = () => shell({route: {slug: "nodes", stage: "devices"}, capabilities: {}});

test("a quiet retry leaves a newer refusal with the same words in place", async () => {
  const page = await nodesPage();
  const id = "preferences.bleStorage";
  const first = page.app.attempt(id);
  await page.release(id, true);
  assert.equal((await first).state, "refused");
  const retry = page.app.attempt(id);
  const other = page.app.attempt("nodes.refresh");
  await page.release("nodes.refresh", true);
  assert.equal((await other).state, "refused");
  await page.release(id);
  assert.equal((await retry).state, "done");
  assert.equal(page.announced(), "Refused. Refused here.");
});

const settled = () => new Promise(resolve => setTimeout(resolve, 10));

test("a withdrawal stays owed to the next page until the frame says it was shown",
  async () => {
    const page = await nodesPage();
    const asked = page.frame.requestWithdrawal({port: "COM7", owed_id: 4});
    await page.release("withdraw");
    const result = await asked;
    assert.deepEqual([result.status, result.body.stop.state], [200, "withdrawn"]);
    assert.deepEqual(page.unseen(), ["Withdraw owed stop"], "a reload here shows the line");
    result.shown();
    assert.deepEqual(page.unseen(), []);
  });

for (const leaving of [false, true]) {
  const how = leaving ? "on a page going away keeps" : "drawn on a live page clears";
  test("the frame's withdrawal " + how + " its entry", async () => {
    const page = await nodesPage();
    page.log.updateOwed([{port: "COM7", owed_id: 4, state: "owed"}]);
    const withdrawal = page.log.withdraw({port: "COM7", owed_id: 4});
    while (!page.sent.includes("withdraw")) await settled();
    if (leaving) page.leave();
    await page.release("withdraw");
    await withdrawal;
    assert.equal(page.log.withdrawal, "Withdrawn for COM7.");
    assert.deepEqual(page.unseen(), leaving ? ["Withdraw owed stop"] : []);
  });
}

for (const refused of [false, true]) {
  const how = refused ? "refused" : "done";
  test("an act " + how + " after its page began to go away keeps its entry", async () => {
      const page = await nodesPage();
      const outcome = page.app.attempt("probe", {});
      await settled();
      page.leave();
      await page.release("probe", refused);
      await outcome;
      assert.deepEqual(page.unseen(), ["probe"]);
    });
}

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
