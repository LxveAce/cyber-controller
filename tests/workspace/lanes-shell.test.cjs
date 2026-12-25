"use strict";

// Read tickets where the browser test cannot hold a reply: map reads, which need a local map
// server, and a failed page, which the browser leaves at once. The shell runs here under node
// with a stand-in window, as door.test.cjs runs it.

const assert = require("node:assert/strict");
const test = require("node:test");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");

async function shell({route, capabilities}) {
  const nodes = {};
  const listeners = {};
  const waiting = new Map();
  let frame;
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
  const command = id => ({id, label: id, page: route.slug, menuPath: ["View", id],
    shortcut: null, dangerClass: ["READ"], qualifiers: [], confirmation: "none", outputs: []});
  const registry = {commands: [], reason: () => "", revision: "fresh",
    resolve: event => command(event.id)};
  const win = {document: doc, navigator: {onLine: true}, addEventListener() {}, location: {},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    CCMenus: {load: async () => registry, mount: () => ({})},
    CCWorkspacePalette: {mount: () => ({})},
    CCWorkspaceTokens: {symbol: () => element("svg")},
    CCDock: {mount: () => ({find() {}, update() {}, destroy() {}})},
    sessionStorage: {getItem: () => null, setItem() {}},
    WorkspaceFrame: {mount(_, adapters) {
      frame = adapters;
      return {update() {}, destroy() {}, refreshSafety() {},
        compose: () => ({followStart() {}, update() {}, files() {}, destroy() {}})};
    }},
    fetch(url, options) {
      if (url !== "/api/work/invoke") return Promise.resolve(Response.json({}));
      const body = JSON.parse(options.body);
      return new Promise(resolve => {
        const queue = waiting.get(body.id) || [];
        queue.push(() => resolve(Response.json({id: body.id, documentId: "doc",
          revision: body.revision, result: {id: body.id}})));
        waiting.set(body.id, queue);
      });
    }};
  const initial = {route: {...route, refs: {}}, role: "operator", capabilities, csrf: "proof",
    documentId: "doc", scope: route.slug, revision: 3};
  const app = await boot(win, initial, {...catalog, modules: []});
  const tick = () => new Promise(setImmediate);
  return {app,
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
