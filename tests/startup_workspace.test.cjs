"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");
const { fakeDocument, button } = require("./fake_dom.cjs");

const home = readFileSync(require.resolve("../src/ui/web/static/home.js"), "utf8");
const template = readFileSync(require.resolve("../src/ui/web/templates/views/device-dash-home.html"), "utf8");
const history = "/api/drive/sessions?cursor=0&limit=21";
const radio = "/api/sdr/state";
const updates = "/api/updates/install";
const live = "/api/drive/state";
const interrupted = { id: "20261116-090000", origin: "recovered", state: "incomplete" };

function workspace(responses, updateNotice = () => "") {
  const document = fakeDocument();
  const make = tag => document.createElement(tag);
  const nodes = new Map();
  for (const [, tag, id] of template.matchAll(/<(\w+)[^>]* id="([^"]+)"/g)) nodes.set(id, make(tag));
  document.getElementById = id => nodes.get(id);
  const get = document.getElementById;
  for (const id of ["view-device", "subpanel-device-dash"]) {
    nodes.set(id, make("div"));
    get(id).className = "on";
  }
  get("home-faults").before = () => {};
  get("home-work").querySelector = () => get("home-work").children.find(child => !child.hidden);
  const events = make("div");
  document.addEventListener = events.addEventListener.bind(events);
  const requests = [], pages = [];
  const window = make("div");
  window.CCUpdatesCard = { updateNotice };
  window.CCPalette = { showPage(view, tabs) { pages.push([view, tabs[view]]); return true; } };
  let start;
  runInNewContext(home, {
    document, window, location: {}, AbortController, setTimeout, clearTimeout,
    MutationObserver: class { observe() {} },
    queueMicrotask(fn) { start = fn; },
    async fetch(url, options) {
      requests.push([options.method || "GET", url]);
      const body = await responses[url];
      return { ok: body != null, json: async () => body };
    }
  });
  events.fire("DOMContentLoaded");
  return {
    document, get, requests, pages, start,
    refresh: get("home-refresh").listeners.click[0],
    checks: get("home-checks"), panel: get("home-recovery-panel"), offer: get("home-interrupted")
  };
}

function healthy(rows) {
  return {
    [history]: { rows }, [radio]: { available: true, active: 0, operations: [] }, [updates]: { phase: "idle" }
  };
}

test("Home opens with radio unavailable and can reopen a dismissed drive without writes", async () => {
  const replies = healthy([interrupted]);
  replies[radio].available = false;
  const app = workspace(replies);
  await app.start();
  assert.equal(app.get("home-stage").textContent, "Home ready");
  assert.match(app.checks.textContent, /Radio · Unavailable/);
  assert.match(app.checks.textContent, /Updates · Ready/);
  assert.equal(app.panel.open, true);
  assert.match(app.offer.textContent, /20261116-090000.*Resume/);
  app.get("home-dismiss").click();
  assert.equal(app.panel.open, false);
  await app.refresh();
  assert.equal(app.panel.open, false);
  button(app.checks, "Open recovery").click();
  assert.equal(app.panel.open, true);
  assert.equal(app.document.activeElement, app.get("home-recovery-title"));
  assert.deepEqual(app.pages, []);
  app.get("home-files").click();
  assert.deepEqual(app.pages, [["drive", "files"]]);
  const reads = [radio, history, updates].map(url => ["GET", url]);
  assert.deepEqual(app.requests, [...reads, ...reads]);
});

test("a failed request leaves review available and a new interruption reopens the offer", async () => {
  const replies = healthy([interrupted]);
  replies[updates] = null;
  const app = workspace(replies);
  await app.start();
  assert.match(app.checks.textContent, /Updates · Unavailable/);
  app.get("home-dismiss").click();
  replies[history] = { rows: [{ ...interrupted, id: "20261117-110000" }] };
  await app.refresh();
  assert.equal(app.panel.open, true);
  assert.match(app.offer.textContent, /20261117-110000/);
  assert.doesNotMatch(app.offer.textContent, /20261116-090000/);
});

test("a pending optional check cannot hold up recovery or overwrite a later refresh", async () => {
  const replies = healthy([interrupted]);
  let finish;
  replies[radio] = new Promise(resolve => { finish = resolve; });
  const app = workspace(replies);
  const first = app.start();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(app.checks.textContent, /Radio · Checking/);
  assert.equal(app.panel.open, true);
  replies[radio] = { available: true, active: 0, operations: [] };
  await app.refresh();
  finish(null);
  await first;
  assert.match(app.checks.textContent, /Radio · Ready/);
  assert.equal(button(app.checks, "Open recovery"), undefined);
});

test("open manifests are compared with the live session and only local interruptions qualify", async () => {
  const rows = [
    { id: "active", origin: "live", state: "running" },
    { id: "orphan", origin: "live", state: "waiting" },
    { id: "saved", origin: "recovered", state: "stopped" },
    { id: "removed", origin: "live", state: "discarded" },
    { id: "imported", origin: "import", state: "incomplete" }
  ];
  const replies = { ...healthy(rows), [live]: { active: true, session: rows[0] } };
  const app = workspace(replies);
  await app.start();
  assert.match(app.offer.textContent, /orphan/);
  assert.doesNotMatch(app.offer.textContent, /active|saved|removed|imported/);
  replies[live] = null;
  await app.refresh();
  assert.equal(app.offer.textContent, "");
  assert.match(app.get("home-recovery").textContent, /Live drive status unavailable/);
  replies[live] = { active: false, session: null };
  await app.refresh();
  assert.match(app.offer.textContent, /active, orphan/);
});

test("a broken update panel and unreadable history leave a working recovery and refresh action", async () => {
  const replies = healthy([null]);
  const app = workspace(replies, () => { throw new Error("private details"); });
  await app.start();
  assert.match(app.checks.textContent, /Drive · Unavailable/);
  assert.match(app.checks.textContent, /Updates · Unavailable/);
  assert.doesNotMatch(app.checks.textContent, /private details/);
  button(app.checks, "Open recovery").click();
  assert.match(app.get("home-recovery").textContent, /Refresh/);
  replies[history] = { rows: [] };
  await app.refresh();
  assert.equal(app.get("home-recovery").textContent, "No saved drives.");
  assert.equal(app.offer.textContent, "");
});
