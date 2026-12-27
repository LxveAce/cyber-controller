"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");
const {fakeDocument, tagged, button} = require("../fake_dom.cjs");
const {status} = require("./workspace-route.cjs");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const {createGrid} = require("../../src/ui/web/workspace/kit/grid.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");
const {current, stopLog} = require("../../src/ui/web/workspace/kit/frame.js");
const {createRegistry} = require("../../src/ui/web/workspace/kit/registry.js");

const renderTick = () => new Promise(setImmediate);
const lease = "a".repeat(32);
const invoke = "/api/work/invoke";
const maps = "/api/work/maps/";

async function desk({local = true, map = false, hasTable = false} = {}) {
  const doc = fakeDocument();
  const events = new EventTarget();
  doc.addEventListener = events.addEventListener.bind(events);
  doc.dispatchEvent = events.dispatchEvent.bind(events);
  const nodes = {};
  doc.body = doc.createElement("body");
  doc.body.dataset = {};
  doc.head = doc.createElement("head");
  doc.scripts = [];
  doc.visibilityState = "visible";
  doc.hasFocus = () => true;
  doc.querySelector = () => doc.createElement("div");
  doc.querySelectorAll = () => tagged(doc.body, "dialog").filter(d => d.open);
  doc.getElementById = id => nodes[id] ||= doc.createElement("div");
  const host = doc.getElementById("document");
  host.querySelector = () => null;
  host.dataset = {};
  host.dispatchEvent = event => host.fire(event.type, event);
  host.removeEventListener = (type, fn) => {
    host.listeners[type] = host.listeners[type].filter(listener => listener !== fn);
  };
  const create = doc.createElement;
  doc.createElement = tag => {
    const node = create(tag);
    node.querySelector = () => null;
    node.prepend = node.insertBefore = child => node.append(child);
    if (tag === "dialog") node.close = value => {
      node.open = false;
      node.returnValue = value;
      node.onclose?.();
    };
    return node;
  };
  const page = map ? "map" : "wifi";
  const commands = ["pan", "other", "foreign", "external", "save", "rows", "spoof"].map(id => {
    const reviewed = ["save", "spoof"].includes(id);
    return {id, label: id, page: id === "foreign" ? "map" : page, handler: id,
      menuPath: ["View", id], shortcut: null, dangerClass: [reviewed ? "WRITES" : "READ"],
      qualifiers: [], prerequisites: [], roles: ["operator"], hosts: ["browser"],
      context: ["document"], requestSchema: {}, confirmation: reviewed ? "required" : "none",
      outputs: [{type: "geo", redact: []}]};
  });
  const registry = createRegistry({version: 1, revision: "current", commands, disabled: {}},
    {pages: ["wifi", "map"], handlers: commands.map(item => item.id), roles: ["operator"],
      capabilities: [], contexts: ["document"]}, {serverChecks: true});
  const initial = {route: {slug: page, stage: map ? "analyze" : "scan", refs: map ? {pane: "files"} : {}},
    role: "operator", host: "browser", context: "document", documentId: "here", revision: 8,
    scope: map ? "map-files" : page, csrf: "proof", hasTable, rowKey: "id", columns: [{id: "id"}],
    capabilities: {local, "placeRead.pan": true, "placeRead.other": true,
      "placeRead.foreign": true, "placeRead.spoof": true}};
  const requests = [];
  const grids = [];
  let snapshot, log;
  const held = new Map();
  doc.defaultView = new EventTarget();
  const win = {CCTheme: require("../../src/ui/web/workspace/kit/theme.js"),
    document: doc, location: {}, addEventListener() {}, navigator: {onLine: true}, setTimeout() {}, clearTimeout() {},
    CustomEvent: class {constructor(type, {detail}) {Object.assign(this, {type, detail});}},
    CCMenus: {load: async () => registry, mount(node, context) {snapshot = context; return {destroy() {}};}},
    CCWorkspaceTokens: {symbol: () => doc.createElement("svg")},
    CCDock: {mount: () => ({setStatus() {}, destroy() {}})},
    CCGrid: {mount(node, options) {
      const grid = createGrid(options);
      grid.root = doc.createElement("section");
      node.append(grid.root);
      grid.ready = grid.load();
      grids.push(grid);
      return grid;
    }},
    CCContext: {mount: () => ({destroy() {}})},
    CCWorkspacePalette: {mount: () => ({destroy() {}})},
    CCNoticeAudio: {mount: () => ({accept() {}, destroy() {}})},
    WorkspaceFrame: {current, mount(doc, adapters) {
      log = stopLog(adapters);
      return {setStatus() {}, destroy() {}, compose: () => ({followStart() {}, update() {}, destroy() {}}), requestStop() {
        adapters.emit("cancelConfirmation");
        return log.press();
      }};
    }},
    async fetch(url, options) {
      if (url === "/api/work/status") return Response.json(status());
      const data = options.body ? JSON.parse(options.body) : {};
      requests.push({url, options, data});
      if (url === "/api/work/query") {
        return Response.json({revision: data.revision, valid: true, matched: 2, total: 2,
          page: [{id: 0}, {id: 1}], nextCursor: null});
      }
      if (url === "/api/broadcast/intent") {
        return Response.json({results: [{port: "demo", status: "sent"}]});
      }
      if (url === maps + "close") return new Response(null, {status: 204});
      if (url === maps + "projection") return Response.json({count: 3});
      if (url === maps + "raster") return new Response("bad");
      if (url === maps + "interactive") return Response.json({view: data.view, tiles: [lease]});
      assert.equal(url, invoke);
      if (held.has(data.id)) return new Promise(resolve => held.set(data.id, resolve));
      if (data.id === "save" && !options.headers["X-Workspace-Decision"]) {
        return Response.json({decision: "approved", consequences: "Write."}, {status: 428});
      }
      const result = data.id === "rows" ? {page: [{id: "a"}, {id: "b"}], total: 2} :
        {evidence: data.id, count: 2};
      return Response.json({...data, result});
    }
  };
  const app = await boot(win, initial, {...catalog, modules: []});
  return {app, doc, win, host, nodes, requests, grids, snapshot, log, places: snapshot.places,
    hold: id => held.set(id, null),
    release(id, extra = {}, status = 200) {
      held.get(id)(Response.json({documentId: "here", revision: 8, id, result: {id}, ...extra}, {status}));
      held.delete(id);
    }};
}

test("offline delivery needs a local document, same page and installed READ", async () => {
  const p = await desk();
  p.win.location.hostname = "127.0.0.1";
  p.win.navigator.onLine = false;
  for (const id of ["foreign", "spoof", "external", "save"]) {
    assert.equal((await p.app.attempt(id)).state, "refused");
  }
  assert.equal(p.requests.length, 0);
  assert.deepEqual(await p.snapshot.invoke("pan"), {evidence: "pan", count: 2});
  const [{url, options, data}] = p.requests;
  assert.equal(url, invoke);
  assert.equal(options.headers["X-CSRF-Token"], "proof");
  assert.equal(options.headers["X-Workspace-Document"], "here");
  assert.equal(data.registryRevision, "current");
  assert.equal(options.mode, "same-origin");
  assert.equal(options.redirect, "error");
  assert.equal(options.referrerPolicy, undefined);
  const remote = await desk({local: false});
  remote.win.location.hostname = "localhost";
  remote.win.navigator.onLine = false;
  assert.equal((await remote.app.attempt("pan")).state, "refused");
  assert.equal(remote.requests.length, 0);
});

test("loopback does not authorize unrelated offline map work or a late confirmation", async () => {
  const p = await desk({map: true});
  p.win.location.hostname = "localhost";
  const pending = p.app.attempt("save");
  await renderTick();
  p.win.navigator.onLine = false;
  await p.app.invoke("pan");
  button(p.doc.body, "Confirm").onclick();
  assert.equal((await pending).state, "refused");
  for (const id of ["external", "save"]) {
    assert.equal((await p.app.attempt(id)).state, "refused");
  }
  assert.deepEqual(p.requests.map(req => req.data.id), ["save", "pan"]);
  p.app.destroy();
});

test("linked selection uses a visible key, keeps the result grid and releases listeners", async () => {
  const p = await desk();
  const rows = [], results = [];
  const off = p.places.onSelection(event => rows.push(event));
  p.places.onResult(event => results.push(event));
  const output = await p.snapshot.emit("invoke", {id: "rows", request: {}, documentId: "here",
    revision: 8, registryRevision: "current"});
  const raw = tagged(p.host, "pre")[0];
  const [grid] = p.grids;
  await grid.ready;
  const selection = {documentId: "here", revision: 8, key: "a"};
  await grid.select(0);
  assert.deepEqual(rows, [selection]);
  for (const wrong of [{documentId: "there"}, {revision: 7}, {key: "hidden"}]) {
    assert.equal(p.places.select({...selection, ...wrong}), false);
  }
  assert.equal(p.places.select({...selection, key: "b"}), true);
  assert.deepEqual(grid.state().keys, ["b"]);
  assert.deepEqual(rows, [selection, {...selection, key: "b"}]);
  p.nodes["command-announcement"].textContent = "Kept";
  const text = raw.textContent;
  const status = p.nodes["document-status"].textContent;
  const result = await p.app.invoke("pan");
  assert.equal(p.grids.length, 1);
  assert.ok(tagged(p.host, "section").includes(grid.root));
  assert.deepEqual(grid.state().keys, ["b"]);
  assert.equal(raw.textContent, text);
  assert.equal(p.snapshot.document.result, output);
  assert.equal(p.nodes["command-announcement"].textContent, "Kept");
  assert.equal(p.nodes["document-status"].textContent, status);
  assert.deepEqual(results, [{documentId: "here", revision: 8, id: "pan", result}]);
  off();
  await grid.select(0);
  assert.equal(rows.length, 2);
  p.app.destroy();
  assert.equal(p.places.select(selection), false);
  assert.equal(p.host.children.length, 0);
  assert.equal(p.requests.at(-1).url, maps + "close");
});

test("only a single key on the current result page reaches the map", async () => {
  const p = await desk();
  const show = () => p.snapshot.emit("invoke", {id: "rows", request: {}, documentId: "here",
    revision: 8, registryRevision: "current"});
  await show();
  const [grid] = p.grids;
  await grid.ready;
  await grid.load({sort: [{id: "id", direction: "desc"}]});
  const rows = [];
  p.places.onSelection(event => rows.push(event.key));
  assert.equal(p.places.select({documentId: "here", revision: 8, key: "a"}), true);
  assert.deepEqual(grid.state().keys, ["a"]);
  await grid.select(0, {toggle: true});
  assert.deepEqual(grid.state().keys, ["a", "b"]);
  await show();
  await grid.select(0);
  assert.deepEqual(rows, ["a"]);
  p.app.destroy();
});

test("the query grid links numeric keys and preserves selection counts", async () => {
  const p = await desk({hasTable: true});
  const [grid] = p.grids;
  await grid.ready;
  const rows = [];
  p.places.onSelection(event => rows.push(event));
  const first = {documentId: "here", revision: 8, key: 0};
  await grid.select(0);
  assert.deepEqual(rows, [first]);
  assert.equal(p.places.select({...first, key: 1}), true);
  assert.deepEqual(p.snapshot.grid.state().keys, [1]);
  assert.match(p.nodes["document-status"].textContent, /1 selected/);
  assert.equal(p.places.select({...first, key: "1"}), false);
  p.app.destroy();
});

test("hiding the page closes even a map that only read a local resource", async () => {
  const p = await desk({map: true});
  await p.places.resource("projection", lease);
  p.doc.visibilityState = "hidden";
  p.doc.dispatchEvent(new Event("visibilitychange"));
  assert.equal(p.requests[0].options.signal.aborted, true);
  assert.equal(p.requests.at(-1).url, maps + "close");
  p.app.destroy();
  assert.equal(p.requests.filter(request => request.url === maps + "close").length, 1);
});

test("a pan leaves a pending review intact and never confirms it", async () => {
  const p = await desk();
  const save = p.app.invoke("save");
  await renderTick();
  assert.equal(p.doc.activeElement.textContent, "Cancel");
  await p.app.invoke("pan");
  assert.equal(p.requests.length, 2);
  assert.equal(p.doc.activeElement.textContent, "Cancel");
  button(p.doc.body, "Confirm").onclick();
  assert.equal((await save).evidence, "save");
  assert.equal(p.requests.at(-1).options.headers["X-Workspace-Decision"], "approved");
});

test("STOP ALL interrupts a pan and review even when disconnected", async () => {
  const p = await desk();
  const save = p.app.invoke("save");
  await renderTick();
  p.win.navigator.onLine = false;
  p.hold("pan");
  const pan = p.app.attempt("pan");
  await p.app.invoke("stop-all");
  assert.equal(p.log.presses[0].rows[0].outcome, "Sent");
  assert.equal(await save, undefined);
  p.release("pan");
  assert.equal((await pan).state, "stale");
  assert.equal(p.requests.filter(req => req.data.id === "save").length, 1);
});

test("only the latest matching revision reaches a map, including during detach", async () => {
  const p = await desk();
  const received = [];
  p.places.onResult(event => received.push(event.id));
  p.hold("pan");
  const older = p.app.attempt("pan");
  await p.app.invoke("other");
  p.release("pan");
  assert.equal((await older).state, "done");
  for (const [extra, status, state] of [[{revision: 9}, 200, "stale"], [{}, 403, "refused"],
    [{interrupted: true}, 503, "unknown"], [{documentId: "another"}, 200, "refused"]]) {
    p.hold("pan");
    const result = p.app.attempt("pan");
    p.release("pan", extra, status);
    assert.equal((await result).state, state);
  }
  p.hold("pan");
  const late = p.app.attempt("pan");
  p.app.destroy();
  p.release("pan");
  assert.equal((await late).state, "stale");
  assert.deepEqual(received, ["other", "pan"]);
});

test("fixed assets are loaded once and only the focused interactive POST sends an origin", async () => {
  const p = await desk({map: true});
  const scripts = [];
  p.doc.head.append = node => {scripts.push(node.src); node.onload();};
  await Promise.all([p.places.load(), p.places.load()]);
  assert.deepEqual(scripts, [maps + "assets/place-fallback.js", maps + "assets/place-gl.js",
    "/work/assets/pages/analyze/map/wire-place-view.js"]);
  assert.deepEqual(await p.places.resource("projection", lease), {count: 3});
  await assert.rejects(p.places.resource("https://invalid", lease));
  await assert.rejects(p.places.resource("raster", lease));
  assert.equal(p.requests[0].options.headers["X-Map-Lease"], lease);
  const batch = {foreground: true, manual: true, view: 1};
  p.win.navigator.onLine = false;
  await assert.rejects(p.places.interactive(batch));
  p.win.navigator.onLine = true;
  p.doc.visibilityState = "hidden";
  await assert.rejects(p.places.interactive(batch));
  p.doc.visibilityState = "visible";
  await assert.rejects(p.places.interactive({...batch, manual: false}));
  await p.places.interactive(batch);
  const sending = p.requests.filter(req => req.options.referrerPolicy);
  assert.equal(sending.length, 1);
  assert.equal(sending[0].url, maps + "interactive");
  assert.equal(sending[0].options.method, "POST");
  assert.equal(sending[0].options.headers["X-CSRF-Token"], "proof");
  assert.equal(sending[0].options.referrerPolicy, "origin");
  const split = await desk();
  await assert.rejects(split.places.interactive(batch));
  assert.equal(split.requests.length, 0);
});

test("the disconnected Map shell filters a recording and clears it after a revision change", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--disable-webgl", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_place_host"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [], calls = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  async function exchange(request) {
    if (request) app.stdin.write(JSON.stringify(request) + "\n");
    const line = await lines.next();
    assert.ok(!line.done);
    return JSON.parse(line.value);
  }
  const origin = "http://localhost";
  const address = await exchange();
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  page.setDefaultTimeout(12000);
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname + url.search;
    if (url.origin !== origin || path === maps + "interactive") {
      errors.push("Unexpected destination");
      return route.abort();
    }
    const reply = await exchange({path, method: req.method(), data: req.postData(),
      headers: req.headers()});
    if (path === invoke || path === maps + "projection") {
      calls.push({path, status: reply.status, event: req.postDataJSON()});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + address);
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  const panel = page.getByRole("heading", {name: "Offline map", exact: true}).locator("..");
  const open = panel.getByRole("button", {name: "Show selected records", exact: true});
  const layer = panel.getByRole("combobox", {name: "Layer"});
  await open.waitFor();
  assert.equal(calls.some(c => c.event?.id === "places.view"), false);
  const coverage = page.getByRole("heading", {name: "Local coverage", exact: true}).locator("..");
  await coverage.getByText("Ready to check saved measurements.").waitFor();
  await coverage.getByRole("button", {name: "Check coverage", exact: true}).click();
  await coverage.getByText(/0 cells .* 0 measurements/).waitFor();
  const raw = page.locator("#work-raw");
  const original = await raw.textContent();
  assert.equal(JSON.parse(original).kind, "localCoverage");
  for (const [kind, count] of [["mesh", 3], ["wifi", 4]]) {
    await layer.selectOption(kind);
    await open.click();
    await panel.getByText(new RegExp(count + " placed")).waitFor();
    assert.equal(await panel.getByRole("button", {name: /^Record \d+$/}).count(), count);
    assert.equal(calls.at(-1).path, maps + "projection");
    assert.equal(calls.at(-1).status, 200);
  }
  await panel.getByRole("button", {name: "Record 1", exact: true}).click();
  await panel.getByText(/wifi .* receiver .* placed/).waitFor();
  const pan = page.waitForResponse(response => response.url() === origin + invoke &&
    response.request().postDataJSON().request.action === "view");
  await panel.getByRole("button", {name: "Zoom in", exact: true}).click();
  assert.equal((await pan).status(), 200);
  assert.equal(await raw.textContent(), original);
  await exchange("revise");
  await open.click();
  await panel.getByText(/View unavailable or changed/).waitFor();
  assert.equal(await panel.getByRole("button", {name: /^Record \d+$/}).count(), 0);
  assert.deepEqual(calls.filter(c => c.event?.request.action === "open")
    .map(c => [c.event.request.kind, c.status]), [["mesh", 200], ["wifi", 200], ["wifi", 403]]);
});
