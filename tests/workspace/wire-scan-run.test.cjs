"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const scan = require("../../src/ui/web/workspace/pages/scan/hosts/wire-scan-run.js");
const manifest = require("../../src/ui/web/workspace/pages/scan/hosts/wire-scan-run.json");

// Just enough of a document for the panel: elements, text, values, events and lookups.
function fakeDocument() {
  const doc = {
    createElement: tag => element(doc, tag),
    getElementById: id => find(doc.body, node => node.id === id),
    querySelector: selector => selector === "dialog[open]"
      ? find(doc.body, node => node.tag === "dialog" && node.open) : null,
  };
  doc.body = element(doc, "body");
  return doc;
}

function element(doc, tag) {
  const listeners = {};
  let text = "";
  let chosen = "";
  return {
    tag, ownerDocument: doc, children: [], attributes: {}, className: "", id: "", checked: false,
    type: "", disabled: false, title: "", tabIndex: -1, open: false,
    get value() {
      if (tag !== "select") return chosen;
      const values = this.children.map(option => option.value);
      return values.includes(chosen) ? chosen : values[0] ?? "";
    },
    set value(next) { chosen = String(next); },
    get textContent() { return text + this.children.map(child => child.textContent).join(""); },
    set textContent(next) { this.children = []; text = String(next); },
    append(...nodes) { this.children.push(...nodes); },
    replaceChildren(...nodes) { text = ""; this.children = [...nodes]; },
    setAttribute(name, next) { this.attributes[name] = String(next); },
    addEventListener(type, fn) { (listeners[type] ||= []).push(fn); },
    removeEventListener(type, fn) { listeners[type] = (listeners[type] || []).filter(f => f !== fn); },
    fire(type, fields = {}) {
      const event = { type, preventDefault() { this.prevented = true; }, ...fields };
      return Promise.all((listeners[type] || []).map(fn => fn(event))).then(() => event);
    },
  };
}

function find(node, test) {
  if (test(node)) return node;
  for (const child of node.children) {
    const found = find(child, test);
    if (found) return found;
  }
  return null;
}

function all(node, test, out = []) {
  if (test(node)) out.push(node);
  for (const child of node.children) all(child, test, out);
  return out;
}

const byLabel = (root, words) => find(root, node => node.tag === "label" &&
  node.textContent.startsWith(words)).children[0];
const button = (root, words) => find(root, node => node.tag === "button" &&
  node.textContent.startsWith(words));

function fakeClock() {
  const timers = new Map();
  let next = 1;
  return {
    timers,
    setTimeout(fn, delay) { timers.set(next, { fn, delay }); return next++; },
    clearTimeout(id) { timers.delete(id); },
    async tick() {
      const [[id, { fn }]] = timers;
      timers.delete(id);
      await fn();
    },
  };
}

function report(fields) {
  return { kind: "netscan", runId: "20261216-000000-abcdef", state: "running", progress: {},
    output: { text: "", next: 0, done: false }, hosts: [], services: [], ...fields };
}

// The request went and no readable reply came back.
const LOST = Symbol("lost");

function rig(answers) {
  const doc = fakeDocument();
  const page = doc.createElement("main");
  page.id = "document";
  const said = doc.createElement("p");
  said.id = "command-announcement";
  doc.body.append(page, said);
  const root = doc.createElement("div");
  page.append(root);
  const calls = [];
  const context = {
    requests: {},
    registry: { commands: manifest.commands, reason: () => "" },
    attempt: async (id, request) => {
      calls.push([id, request]);
      const answer = answers[id];
      const result = typeof answer === "function" ? answer(request) : answer;
      if (result == null) return { state: "refused" };
      return result === LOST ? { state: "unknown" } : { state: "done", result };
    },
  };
  const clock = fakeClock();
  const view = scan.mount(root, context, clock);
  return { doc, page, said, root, calls, context, clock, view };
}

async function typed(input, value) {
  input.value = value;
  await input.fire("input");
}

test("the command line is the engine's own, written from the form", () => {
  assert.equal(scan.formatLine({ targets: "", profile: "polite", discovery: true, services: true }),
    "netscan <targets> --ports top:10 --profile polite");
  assert.equal(scan.formatLine({ targets: "10.0.0.1 10.0.0.2", exclude: "10.0.0.2", ports: "22, 80",
    profile: "fast", discovery: false, services: false }),
  "netscan 10.0.0.1,10.0.0.2 --exclude 10.0.0.2 --ports 22,80 --profile fast " +
    "--no-discovery --no-services");
  assert.equal(scan.formatLine({ targets: "10.0.0.1", profile: "loud", discovery: true,
    services: true }), "netscan 10.0.0.1 --ports top:10 --profile polite");
});

test("the run is labelled with its class and waits for a scope and targets", async () => {
  const { root, context } = rig({});
  const run = button(root, "Run");
  assert.equal(run.textContent, "Run · TX · lab-only");
  assert.equal(run.disabled, true);
  assert.equal(run.title, "Set the authorized scope first.");
  await typed(byLabel(root, "Authorized scope"), "127.0.0.0/8");
  assert.equal(run.title, "Enter the targets.");
  await typed(byLabel(root, "Target"), "127.0.0.1");
  assert.equal(run.disabled, false);
  assert.deepEqual(context.requests[scan.RUN], { scope: "127.0.0.0/8",
    line: "netscan 127.0.0.1 --ports top:10 --profile polite" });
});

test("a run shows its raw output first, then hosts and services, and stops reading at its end",
  async () => {
    const host = { id: "h", address: "127.0.0.1", state: "up", reason: "tcp", open: "22/tcp" };
    const service = { id: "s", address: "127.0.0.1", protocol: "tcp", port: 22, state: "open",
      service: "ssh" };
    const { root, calls, clock } = rig({
      [scan.RUN]: report({ started: true }),
      [scan.FOLLOW]: report({ state: "completed", output: { text: "22/tcp open ssh\n", next: 16,
        done: true }, hosts: [host], services: [service] }),
    });
    await typed(byLabel(root, "Authorized scope"), "127.0.0.1");
    await typed(byLabel(root, "Target"), "127.0.0.1");
    const line = byLabel(root, "Command").value;
    await button(root, "Run").fire("click");
    assert.deepEqual(calls[0], [scan.RUN, { scope: "127.0.0.1", line }]);
    await clock.tick();
    assert.deepEqual(calls[1], [scan.FOLLOW, { runId: "20261216-000000-abcdef", offset: 0 }]);
    const panel = root.children[0];
    const raw = find(panel, node => node.tag === "pre");
    const [hosts, services] = all(panel, node => node.tag === "table");
    assert.equal(raw.textContent, "22/tcp open ssh\n");
    assert.ok(panel.children.indexOf(raw) < panel.children.indexOf(hosts));
    assert.equal(hosts.children.length, 2);
    assert.equal(services.children[1].textContent.includes("ssh"), true);
    assert.equal(clock.timers.size, 0);
    assert.match(find(panel, node => node.attributes.role === "status").textContent, /completed/);
    assert.ok(find(byLabel(root, "History"), node => node.value === line));
  });

test("stop is sent at once and the run keeps what it found", async () => {
  const { root, calls, clock } = rig({
    [scan.RUN]: report({ started: true }),
    [scan.STOP]: report({ state: "stopping" }),
  });
  await typed(byLabel(root, "Authorized scope"), "127.0.0.1");
  await typed(byLabel(root, "Target"), "127.0.0.1");
  await button(root, "Run").fire("click");
  const stop = button(root, "Stop");
  assert.equal(stop.disabled, false);
  await stop.fire("click");
  assert.deepEqual(calls.at(-1), [scan.STOP, { runId: "20261216-000000-abcdef" }]);
  assert.equal(stop.disabled, true);
  assert.equal(clock.timers.size, 1);
});

test("a follow is sent with a dialog open and unmount stops the timer",
  async () => {
    const { doc, root, calls, clock, view } = rig({ [scan.RUN]: report({ started: true }) });
    await typed(byLabel(root, "Authorized scope"), "127.0.0.1");
    await typed(byLabel(root, "Target"), "127.0.0.1");
    await button(root, "Run").fire("click");
    const dialog = doc.createElement("dialog");
    dialog.open = true;
    doc.body.append(dialog);
    await clock.tick();
    assert.deepEqual(calls.map(([id]) => id), [scan.RUN, scan.FOLLOW]);
    assert.equal(clock.timers.size, 1);
    view.unmount();
    assert.equal(clock.timers.size, 0);
    assert.equal(root.children.length, 0);
  });

test("a refused run says why and starts nothing", async () => {
  const { root, said, clock } = rig({ [scan.RUN]: null });
  said.textContent = "127.0.0.2 is outside the scope you set. Nothing was sent.";
  await typed(byLabel(root, "Authorized scope"), "127.0.0.1");
  await typed(byLabel(root, "Target"), "127.0.0.2");
  await button(root, "Run").fire("click");
  const status = find(root, node => node.attributes.role === "status");
  assert.equal(status.textContent, "Not started. 127.0.0.2 is outside the scope you set. " +
    "Nothing was sent.");
  assert.equal(clock.timers.size, 0);
});

test("a run or stop whose reply was lost is unknown, never not started or not stopped",
  async () => {
    const lostRun = rig({ [scan.RUN]: LOST });
    await typed(byLabel(lostRun.root, "Authorized scope"), "127.0.0.1");
    await typed(byLabel(lostRun.root, "Target"), "127.0.0.1");
    await button(lostRun.root, "Run").fire("click");
    const said = find(lostRun.root, node => node.attributes.role === "status").textContent;
    assert.match(said, /^Outcome unknown\. The scan may be running\./);
    assert.match(said, /STOP ALL stops every network scan/);

    const lostStop = rig({ [scan.RUN]: report({ started: true }), [scan.STOP]: LOST });
    await typed(byLabel(lostStop.root, "Authorized scope"), "127.0.0.1");
    await typed(byLabel(lostStop.root, "Target"), "127.0.0.1");
    await button(lostStop.root, "Run").fire("click");
    lostStop.clock.timers.clear();
    await button(lostStop.root, "Stop").fire("click");
    assert.equal(find(lostStop.root, node => node.attributes.role === "status").textContent,
      "Stop outcome unknown. Reading the run again.");
    assert.deepEqual([...lostStop.clock.timers.values()].map(timer => timer.delay), [0]);
  });

test("F5 runs and Shift+F5 stops from inside the panel; a run from the menu is followed",
  async () => {
    const { root, calls } = rig({
      [scan.RUN]: report({ started: true }),
      [scan.STOP]: report({ state: "stopping" }),
    });
    await typed(byLabel(root, "Authorized scope"), "127.0.0.1");
    await typed(byLabel(root, "Target"), "127.0.0.1");
    const panel = root.children[0];
    const pressed = await panel.fire("keydown", { key: "F5" });
    assert.equal(pressed.prevented, true);
    assert.equal(calls[0][0], scan.RUN);
    await panel.fire("keydown", { key: "F5", shiftKey: true });
    assert.equal(calls[1][0], scan.STOP);

    const other = rig({});
    await other.page.fire("result", { detail: report({ runId: "20261216-000001-abcdef",
      started: true }) });
    assert.equal(other.clock.timers.size, 1);
  });

test("the manifest keeps the run TX and lab-only behind a review, and follow and stop apart", () => {
  const byId = Object.fromEntries(manifest.commands.map(command => [command.id, command]));
  assert.deepEqual([byId[scan.RUN].dangerClass, byId[scan.RUN].qualifiers,
    byId[scan.RUN].confirmation], [["TX"], ["lab-only"], "required"]);
  assert.deepEqual(byId[scan.FOLLOW].dangerClass, ["READ"]);
  assert.deepEqual(byId[scan.STOP].dangerClass, ["STOP"]);
  assert.deepEqual(manifest.replaces, { "hosts.run": "hosts.scan", "hosts.runStop": "hosts.stop" });
});

test("the run shows updated progress during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/scan/hosts", read: scan.FOLLOW,
    act: scan.RUN, request: {scope: "sample", line: "sample"},
    ready: /Authorized scope/, drawn: /42%/, delay: 1,
    start: report({started: true}),
    reply(id) {
      if (id === scan.FOLLOW) return report({progress: {percent: 42}});
    }
  });
});
