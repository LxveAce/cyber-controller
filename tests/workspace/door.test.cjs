"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const {stopLog} = require("../../src/ui/web/workspace/kit/frame.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");

async function page() {
  const nodes = {}, requests = [], dialogs = [], listeners = {};
  let focused, reloads = 0, log, loads = 0;
  function element(tag) {
    const el = {tag, children: [], append(...items) {this.children.push(...items);},
      setAttribute() {}, focus() { focused = el; }, showModal() {el.open = true;},
      close() {el.open = false; el.onclose?.();}, remove() {}, replaceChildren() {}};
    if (tag === "dialog") dialogs.push(el);
    return el;
  }
  const doc = {body: element("body"), createElement: element,
    getElementById: id => nodes[id] ||= element(id), querySelector: () => element("div"),
    querySelectorAll: () => dialogs.filter(d => d.open),
    addEventListener(type, fn) {listeners[type] = fn;}, dispatchEvent() {}};
  const command = {id: "review", label: "Review", shortcut: "F5", confirmation: "required",
    dangerClass: ["WRITES"], qualifiers: [], outputs: [{redact: ["password"]}]};
  const registry = {commands: [command], reason: () => "", revision: "fresh",
    resolve: e => e.id === "stop" ? {id: "stop", dangerClass: ["STOP"]} : {...command, id: e.id}};
  const win = {document: doc, navigator: {onLine: true}, addEventListener() {},
    location: {reload() {reloads++;}}, CustomEvent: class {},
    CCMenus: {load: async request => { if (++loads > 1) await request("/api/work/commands", {}); return registry; }, mount: () => ({})},
    CCWorkspacePalette: {mount: () => ({})},
    WorkspaceFrame: {mount(doc, adapters) {
      log = stopLog(adapters);
      return {requestStop: () => log.press(), updateOwed() {}};
    }},
    async fetch(url, options) {
      if (url === "/api/work/commands") return Response.json({registry: {}, document: {
        revision: 2, documentId: "doc", capabilities: {}}});
      const body = JSON.parse(options.body);
      requests.push([url, body, options.headers["X-CSRF-Token"]]);
      if (url === "/api/broadcast/intent") {
        return Response.json({results: [{port: "A", status: "sent"}]});
      }
      if (body.id === "stale") return Response.json({error: "stale", stale: true}, {status: 409});
      if (body.id === "busy") return Response.json({error: "Busy."}, {status: 409});
      if (body.id === "evicted") return new Response("Gone", {status: 409});
      if (body.id === "broken") throw Error("lost");
      return Response.json({decision: "challenge", consequences: "Write"}, {status: 428});
    }};
  const app = await boot(win, {route: {slug: "nodes", stage: "devices", refs: {}},
    capabilities: {}, csrf: "proof", documentId: "doc", scope: "nodes", revision: 3},
    {...catalog, modules: []});
  return {app, win, nodes, dialogs, requests, log, listeners,
    loads: () => loads, focus: () => focused, reloads: () => reloads};
}

test("stop reaches the receipt log offline and during review", async () => {
  const p = await page();
  const pending = p.app.invoke("review", {});
  await new Promise(setImmediate);
  p.win.navigator.onLine = false;
  await p.app.invoke("stop-all");
  assert.deepEqual(p.requests.at(-1), ["/api/broadcast/intent", {verb: "stop_all"}, "proof"]);
  assert.equal(p.log.presses[0].rows[0].outcome, "Sent");
  assert.equal(p.dialogs[0].open, false);
  await pending;
});

test("review masks withheld input and focuses Cancel", async () => {
  const p = await page();
  const pending = p.app.invoke("review", {password: "hidden-example", port: "A"});
  await new Promise(setImmediate);
  const text = p.dialogs[0].children.map(node => node.textContent).join(" ");
  assert.doesNotMatch(text, /hidden-example/);
  assert.match(text, /withheld/);
  assert.equal(p.focus().textContent, "Cancel");
  p.focus().onclick();
  await pending;
  assert.equal(p.requests.length, 1);
});

test("stale command refreshes once without replay", async () => {
  const p = await page();
  await p.app.invoke("stale");
  assert.equal(p.loads(), 2);
  assert.equal(p.reloads(), 0);
  assert.equal(p.requests.length, 1);
});

test("a refusal with no JSON is not replayed", async () => {
  const p = await page();
  await p.app.invoke("evicted");
  assert.match(p.nodes["command-announcement"].textContent, /Refused/);
  assert.equal(p.reloads(), 0);
  assert.equal(p.requests.length, 1);
});

test("keyboard delivery, offline refusal and interrupted state", async () => {
  const p = await page();
  p.listeners.keydown({key: "F5", target: {}, preventDefault() {}});
  await new Promise(setImmediate);
  p.focus().onclick();
  assert.equal(p.requests.length, 1);
  p.win.navigator.onLine = false;
  await p.app.invoke("broken");
  assert.equal(p.requests.length, 1);
  p.win.navigator.onLine = true;
  await p.app.invoke("broken");
  assert.match(p.nodes["command-announcement"].textContent, /State unknown/);
});

test("service conflict is not stale and offline target stop is sent", async () => {
  const p = await page();
  await p.app.invoke("busy");
  assert.match(p.nodes["command-announcement"].textContent, /Refused.*Busy/);
  assert.equal(p.loads(), 1);
  p.win.navigator.onLine = false;
  await p.app.invoke("stop");
  assert.equal(p.requests.at(-1)[1].id, "stop");
  assert.equal(p.reloads(), 0);
});
