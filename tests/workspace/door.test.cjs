"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {status} = require("./workspace-route.cjs");
const {boot} = require("../../src/ui/web/workspace/kit/routes.js");
const {current, stopLog} = require("../../src/ui/web/workspace/kit/frame.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");

async function page({menus} = {}) {
  const nodes = {}, requests = [], dialogs = [], listeners = {};
  // Requests a test holds back, by command ID, "confirmed" for the send after the review.
  const holding = new Set(), waiting = new Map();
  let focused, reloads = 0, log, loads = 0, frame;
  function element(tag) {
    const el = {tag, children: [], append(...items) {this.children.push(...items);},
      setAttribute() {}, focus() { focused = el; }, showModal() {el.open = true;},
      close(value) {
        el.open = false;
        if (value !== undefined) el.returnValue = value;
        el.onclose?.();
      },
      remove() {}, replaceChildren() {}, dispatchEvent(event) {(el.events ||= []).push(event);},
      dataset: {}, style: {}, prepend() {}, addEventListener() {}, querySelector: () => null,
      querySelectorAll: () => []};
    if (tag === "dialog") dialogs.push(el);
    return el;
  }
  const doc = {head: element("head"), body: element("body"), createElement: element,
    getElementById: id => nodes[id] ||= element(id), querySelector: () => element("div"),
    querySelectorAll: () => dialogs.filter(d => d.open),
    addEventListener(type, fn) {listeners[type] = fn;}, dispatchEvent() {}};
  const command = {id: "review", label: "Review", shortcut: "F5", confirmation: "required",
    dangerClass: ["WRITES"], qualifiers: [], outputs: [{redact: ["password"]}]};
  const kinds = {stop: ["STOP", "none"], look: ["READ", "none"], glance: ["READ", "none"]};
  const registry = {commands: [command], reason: () => "", revision: "fresh",
    resolve: e => {
      if (e.id === "unlisted") throw Error("Unknown command");
      return kinds[e.id] ? {...command, id: e.id, dangerClass: [kinds[e.id][0]],
        confirmation: kinds[e.id][1]} : {...command, id: e.id};
    }};
  doc.defaultView = new EventTarget();
  const win = {CCTheme: require("../../src/ui/web/workspace/kit/theme.js"),
    document: doc, navigator: {onLine: true}, setTimeout() {}, clearTimeout() {}, addEventListener() {},
    location: {reload() {reloads++;}},
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
    CCMenus: {load: async request => {
      if (menus === "reject") throw Error("Command list refused");
      if (++loads > 1) {
        if (menus instanceof Error) throw menus;
        await request("/api/work/commands", {});
      }
      return registry;
    }, mount: () => ({})},
    CCWorkspacePalette: {mount: () => ({})},
    CCWorkspaceTokens: {symbol: () => element("svg")},
    CCDock: {mount: () => ({setStatus() {}, find() {}, update() {}, destroy() {}})},
    sessionStorage: {getItem: () => null, setItem() {}},
    // As the real frame does, STOP ALL first drops what is still waiting for a review.
    CCNoticeAudio: {mount: () => ({accept() {}, destroy() {}})},
    WorkspaceFrame: {current, mount(doc, adapters) {
      log = stopLog(adapters);
      return frame = {setStatus() {}, updateOwed() {}, update() {}, destroy() {},
        reads: 0, refreshSafety() {this.reads++;},
        compose: () => ({followStart() {}, update() {}, files() {}, destroy() {}}), requestStop() {
        adapters.emit("cancelConfirmation");
        return log.press();
      }};
    }},
    async fetch(url, options) {
      if (url === "/api/work/status") return Response.json(status());
      if (url === "/api/work/commands") return Response.json({registry: {}, document: {
        revision: 2, documentId: "doc", capabilities: {}}});
      const body = JSON.parse(options.body);
      requests.push([url, body, options.headers["X-CSRF-Token"]]);
      if (url === "/api/broadcast/intent") {
        return Response.json({results: [{port: "A", status: "sent"}]});
      }
      const key = body.id + (options.headers["X-Workspace-Decision"] ? " confirmed" : "");
      if (holding.has(key)) {
        return new Promise(resolve => waiting.set(key, (reply, status = 200) =>
          resolve(Response.json(reply, {status}))));
      }
      if (body.id === "stale") return Response.json({error: "stale", stale: true}, {status: 409});
      if (body.id === "busy") return Response.json({error: "Busy."}, {status: 409});
      if (body.id === "evicted") return new Response("Gone", {status: 409});
      if (body.id === "closed") return Response.json({error: "This page was closed because " +
        "newer pages were opened. Reopen it to continue.", refused: true, reopen: true}, {status: 409});
      if (["broken", "glance"].includes(body.id) || key === "lost confirmed") throw Error("lost");
      return Response.json({decision: "challenge", consequences: "Write"}, {status: 428});
    }};
  const initial = {route: {slug: "nodes", stage: "devices", refs: {}},
    capabilities: {}, csrf: "proof", documentId: "doc", scope: "nodes", revision: 3};
  const app = await boot(win, initial, {...catalog, modules: []}).catch(error => error);
  const tick = () => new Promise(setImmediate);
  return {app, win, nodes, dialogs, requests, log, listeners, frame, tick,
    loads: () => loads, focus: () => focused, reloads: () => reloads,
    hold: key => holding.add(key),
    async release(key, reply, status) {
      while (!waiting.has(key)) await tick();
      waiting.get(key)(reply, status);
    },
    // Confirm the open review with its own Confirm button.
    async confirm() {
      while (!dialogs.some(d => d.open)) await tick();
      dialogs.find(d => d.open).children.find(node => node.textContent === "Confirm").onclick();
    }};
}

// The reply of a command that ran, as the door sends it.
const ran = (id, result) => ({id, documentId: "doc", revision: 3, result});

test("only a non-READ settlement supersedes the lamp, including refusal and lost replies", async () => {
  const p = await page();
  p.hold("look");
  const read = p.app.attempt("look");
  await p.release("look", ran("look", {}));
  assert.equal((await read).state, "done");
  assert.equal(p.frame.reads, 0);
  p.hold("stop");
  for (const [reply, code, expected] of [
    [ran("stop", {}), 200, "done"], [{refused: true}, 403, "refused"], [{}, 502, "unknown"]
  ]) {
    const before = p.frame.reads;
    const pending = p.app.attempt("stop");
    await p.tick();
    assert.equal(p.frame.reads, before);
    await p.release("stop", reply, code);
    assert.equal((await pending).state, expected);
    assert.equal(p.frame.reads, before + 1);
  }
  assert.equal((await p.app.attempt("broken")).state, "refused");
  assert.equal(p.frame.reads, 4);
});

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

test("keyboard delivery, offline refusal and a request lost before its review", async () => {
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
  assert.match(p.nodes["command-announcement"].textContent, /Not sent\. Check the connection/);
});

test("offline, a command still goes to the app on this computer and only there", async () => {
  const p = await page();
  p.win.navigator.onLine = false;
  p.win.location.hostname = "203.0.113.5";
  assert.deepEqual(await p.app.attempt("look", {}),
    {state: "refused", reason: "Offline. Command was not sent."});
  assert.equal(p.nodes["command-announcement"].textContent, "Offline. Command was not sent.");
  assert.equal(p.requests.length, 0);
  for (const [sent, hostname] of ["127.0.0.1", "localhost", "[::1]"].entries()) {
    p.win.location.hostname = hostname;
    await p.app.attempt("look", {});
    assert.equal(p.requests.length, sent + 1, hostname);
    assert.notEqual(p.nodes["command-announcement"].textContent, "Offline. Command was not sent.");
  }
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

test("a confirmed send's reply is shown and returned after STOP ALL or another command", async () => {
  for (const between of ["stop-all", "look"]) {
    const p = await page();
    p.hold("review confirmed");
    const pending = p.app.invoke("review", {});
    await p.confirm();
    while (p.requests.length < 2) await p.tick();
    await p.app.invoke(between, {});
    await p.release("review confirmed", ran("review", {sent: 1, port: "A"}));
    assert.deepEqual(await pending, {sent: 1, port: "A"}, between);
    assert.deepEqual(p.nodes.document.events.at(-1).detail, {sent: 1, port: "A"});
    assert.doesNotMatch(p.nodes["command-announcement"].textContent, /Refused|unknown/);
    if (between === "stop-all") {
      assert.deepEqual(p.requests.at(-1), ["/api/broadcast/intent", {verb: "stop_all"}, "proof"]);
    }
  }
});

test("a stop's reply is kept when another command is pressed before it arrives", async () => {
  const p = await page();
  p.hold("stop");
  const pending = p.app.invoke("stop", {});
  while (!p.requests.length) await p.tick();
  p.app.invoke("look", {});
  await p.release("stop", ran("stop", {state: "stopping"}));
  assert.deepEqual(await pending, {state: "stopping"});
});

test("a lost reply after the review is unknown, never refused", async () => {
  const p = await page();
  const pending = p.app.attempt("lost", {});
  await p.confirm();
  assert.deepEqual(await pending, {state: "unknown"});
  assert.equal(p.nodes["command-announcement"].textContent,
    "Interrupted. State unknown. Check the log before trying again.");
  // A reviewed command cannot run before its review, so a lost request for the review is not sent.
  assert.deepEqual(await p.app.attempt("broken", {}),
    {state: "refused", reason: "Not sent. Check the connection."});
  assert.equal(p.nodes["command-announcement"].textContent, "Not sent. Check the connection.");
});

test("after the review, only the door's refusal is refused and any other failure is unknown", async () => {
  const p = await page();
  const answers = [
    ["changed", {error: "Your workspace changed.", refused: true}, 409, "refused",
      "Refused. Your workspace changed."],
    ["closing", {error: "The application is closing.", refused: true}, 503, "refused",
      "Refused. The application is closing."],
    ["cut", {error: "Interrupted. State unknown.", interrupted: true}, 503, "unknown", null],
    ["proxy", {}, 502, "unknown", null],
    ["gateway", {error: "Gateway timeout"}, 504, "unknown", null],
    ["upstream", {error: "Bad gateway"}, 502, "unknown", null],
    ["conflict", {error: "Busy."}, 409, "unknown", null]];
  for (const [id, reply, status, state, said] of answers) {
    p.hold(id + " confirmed");
    const pending = p.app.attempt(id, {});
    await p.confirm();
    await p.release(id + " confirmed", reply, status);
    assert.deepEqual(await pending, said ? {state, reason: reply.error} : {state}, id);
    assert.equal(p.nodes["command-announcement"].textContent,
      said ?? "Interrupted. State unknown. Check the log before trying again.");
  }
});

test("a refusal that says why returns the same words, and a silent one returns none", async () => {
  const p = await page();
  const said = () => p.nodes["command-announcement"].textContent;
  p.hold("stop");
  for (const [reply, status, reason] of [
    [{error: "Survey already ended.", refused: true}, 409, "Survey already ended."],
    [{refused: true}, 403, "Command unavailable."]]) {
    const asked = p.requests.length;
    const stopped = p.app.attempt("stop", {});
    while (p.requests.length === asked) await p.tick();
    await p.release("stop", reply, status);
    assert.deepEqual(await stopped, {state: "refused", reason});
    assert.equal(said(), "Refused. " + reason);
  }
  assert.deepEqual(await p.app.attempt("unlisted", {}),
    {state: "refused", reason: "Check the command inputs and reopen the menu."});
  assert.equal(said(), "Check the command inputs and reopen the menu.");
  p.hold("review");
  const first = p.app.attempt("review", {});
  while (!p.requests.some(([, body]) => body.id === "review")) await p.tick();
  const waiting = "Still waiting for Review. Reload the page if no result comes.";
  assert.deepEqual(await p.app.attempt("second", {}), {state: "refused", reason: waiting});
  assert.equal(said(), waiting);
  await p.release("review", {decision: "challenge", consequences: "Write"}, 428);
  while (!p.dialogs.some(d => d.open)) await p.tick();
  p.dialogs.find(d => d.open).children.find(node => node.textContent === "Cancel").onclick();
  assert.deepEqual(await first, {state: "refused"});
  const sent = p.requests.length;
  const offline = p.app.attempt("write", {});
  while (!p.dialogs.some(d => d.open)) await p.tick();
  p.win.navigator.onLine = false;
  await p.confirm();
  assert.deepEqual(await offline, {state: "refused", reason: "Offline. Command was not sent."});
  assert.equal(said(), "Offline. Command was not sent.");
  assert.equal(p.requests.length, sent + 1);
});

test("a read that did not run gives the words announced for it", async () => {
  const p = await page();
  const said = () => p.nodes["command-announcement"].textContent;
  assert.deepEqual(await p.app.attempt("glance", {}),
    {state: "refused", reason: "Interrupted. State unknown."});
  assert.equal(said(), "Interrupted. State unknown.");
  p.hold("look");
  const read = p.app.attempt("look", {});
  await p.release("look", {error: "The app is restarting.", interrupted: true}, 503);
  assert.deepEqual(await read, {state: "refused", reason: "The app is restarting."});
  assert.equal(said(), "The app is restarting.");
});

test("a stale command's refusal gives the last reason announced", async () => {
  const older = Object.assign(Error("This page is older than the app."), {older: true});
  for (const [menus, reason] of [
    [undefined, "The page changed. Check the updated selection and try again."],
    [Error("down"), "Could not refresh the command list."],
    [older, "This page is older than the app."]]) {
    const p = await page({menus});
    assert.deepEqual(await p.app.attempt("stale", {}), {state: "refused", reason});
    assert.equal(p.nodes["command-announcement"].textContent, "Refused. " + reason);
  }
});

test("a review asked for before STOP ALL is never opened after it", async () => {
  const p = await page();
  p.hold("review");
  const pending = p.app.attempt("review", {});
  while (!p.requests.length) await p.tick();
  await p.app.invoke("stop-all");
  await p.release("review", {decision: "challenge", consequences: "Write"});
  assert.deepEqual(await pending, {state: "refused"});
  assert.equal(p.dialogs.length, 0);
  assert.equal(p.requests.filter(([url]) => url === "/api/work/invoke").length, 1);
});

test("a page closed by newer pages says how to reopen it", async () => {
  const p = await page();
  assert.deepEqual(await p.app.attempt("closed", {}), {state: "refused",
    reason: "This page was closed because newer pages were opened. Reopen it to continue."});
  const said = p.nodes["command-announcement"];
  assert.match(said.textContent, /closed because newer pages were opened\. Reopen it/);
  const reopen = said.children.find(node => node.textContent === "Reopen page");
  reopen.onclick();
  assert.equal(p.reloads(), 1);
});

test("STOP ALL posts when the command list cannot be loaded", async () => {
  const p = await page({menus: "reject"});
  assert.match(p.app.message, /refused/);
  await p.frame.requestStop();
  assert.deepEqual(p.requests, [["/api/broadcast/intent", {verb: "stop_all"}, "proof"]]);
  assert.equal(p.log.presses[0].rows[0].outcome, "Sent");
});
