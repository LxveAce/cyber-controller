"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");

const home = readFileSync(require.resolve("../src/ui/web/static/home.js"), "utf8");

class Element {
  children = [];
  events = {};
  classList = { contains: name => name === "on" };
  addEventListener(name, fn) { this.events[name] = fn; }
  append(...nodes) { this.children.push(...nodes); }
  appendChild(node) { this.append(node); }
  before(node) { this.previousElementSibling = node; }
  setAttribute(name, value) { this[name] = value; }
  set textContent(value) { this.text = value; this.children = []; }
  get textContent() { return [this.text, ...this.children.map(child => child.textContent)].join(" ").trim(); }
  set innerHTML(value) { throw new Error("Expected plain text"); }
}

async function accessories(devices, { scanners = {}, health = {}, radio = {} } = {}) {
  const document = new Element();
  const nodes = new Map();
  document.createElement = () => new Element();
  document.getElementById = id => {
    if (!nodes.has(id)) nodes.set(id, new Element());
    return nodes.get(id);
  };
  const responses = {
    "/api/devices": devices,
    "/api/health": { busy_ports: [], held_ports: [], ...health },
    "/api/scanners/state": { available: true, links: [], nodes: [], candidates: [], ...scanners },
    "/api/sdr/state": { owners: {}, operations: [], ...radio },
    "/api/drive/sessions?cursor=0&limit=21": { rows: [] },
    "/api/updates/install": { phase: "idle" }
  };
  const requests = [];
  runInNewContext(home, {
    document, window: new Element(), location: {}, AbortController, setTimeout, clearTimeout,
    MutationObserver: class { observe() {} },
    queueMicrotask: fn => { document.start = fn; },
    async fetch(url) {
      requests.push(url);
      return { ok: Object.hasOwn(responses, url), json: async () => responses[url] };
    }
  });
  document.events.DOMContentLoaded();
  await document.start();
  assert.deepEqual(requests.sort(), ["/api/drive/sessions?cursor=0&limit=21", "/api/sdr/state", "/api/updates/install"]);
  const panel = nodes.get("home-faults").previousElementSibling;
  panel.open = true;
  await panel.events.toggle();
  return panel.textContent;
}

test("only an open port with no reply and no prompt suggests a stall", async () => {
  const text = await accessories([
    { port: "COM1", connected: true, health: "no-reply" },
    { port: "COM2", connected: false, health: "no-reply", link: { vbus: true } },
    { port: "COM3", connected: true, health: "no-reply", port_state: "gated" }
  ]);
  assert.match(text, /COM1 · Possible stall · no reply/);
  assert.match(text, /COM2 · Present, disconnected/);
  assert.match(text, /COM3 · Waiting at prompt/);
  assert.equal(text.match(/stall/g).length, 1);
  assert.doesNotMatch(text, /USB power/);
});

test("a lost scanner link names its held port and skips a never heard node", async () => {
  const text = await accessories([], { scanners: {
    links: [{ port: "COM4", node_id: "node1" }],
    nodes: [{ id: "node1", link_state: "lost", last_heard_at: 10 },
            { id: "unseen", link_state: "lost", last_heard_at: null }]
  } });
  assert.match(text, /COM4 · Held by a scanner · Scanner link lost/);
  assert.doesNotMatch(text, /unseen/);
});

test("healthy devices show neither warning and only report explicit USB power", async () => {
  const text = await accessories([
    { port: "COM5", connected: true, health: "alive", link: { vbus: false } },
    { port: "COM6", connected: true, health: "alive", link: { vbus: true } },
    { port: "COM7", connected: true, health: "alive", link: { vbus: "unknown" } }
  ]);
  assert.match(text, /COM5 · Connected · Last reported USB power absent/);
  assert.match(text, /COM6 · Connected · Last reported USB power present/);
  assert.match(text, /COM7 · Connected/);
  assert.equal(text.match(/USB power/g).length, 2);
  assert.doesNotMatch(text, /stall|lost|unavailable|load estimate|pause|top-board|HG HAT/i);
});

test("board work, uncertain holds and receiver claims stay distinct", async () => {
  const text = await accessories([], {
    health: { busy_ports: ["COM8", "dfu (no port)"], held_ports: ["COM9"] },
    scanners: { candidates: [{ port: "COM10", in_use: true }] },
    radio: { owners: { one: "job1", two: null, three: "job3" },
             operations: [{ receiver_id: "one", kind: "calibrate" }] }
  });
  assert.match(text, /COM8 · Held by a board job/);
  assert.match(text, /COM9 · A board tool may still hold this port/);
  assert.match(text, /COM10 · In use outside Scanners/);
  assert.match(text, /Receiver one · Held for calibration/);
  assert.match(text, /Receiver three · Reserved by a radio job/);
  assert.equal(text.match(/Receiver one/g).length, 1);
  assert.doesNotMatch(text, /no port|flash|terminal|job1|job3|Receiver two/i);
});
