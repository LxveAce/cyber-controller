const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const vm = require("node:vm");
const { setImmediate: flush } = require("node:timers/promises");
const { button, fakeDocument } = require("./fake_dom.cjs");
const panel = require("../src/ui/web/static/alerts_panel.js");
const banner = require("../src/ui/web/static/alerts_banner.js");

function item(category, priority, rssi_peak = -61) {
  return { category, priority, rssi_peak, id: category + rssi_peak, state: "new" };
}

test("repeats keep the strongest signal and extend at most twelve seconds", () => {
  let state = banner.present(banner.empty(), item("camera", 60), 0);
  assert.equal(state.current.until, 6000);
  for (const peak of [-45, -60, null]) state = banner.present(state, item("camera", 60, peak), 1000);
  assert.equal(state.current.count, 4);
  assert.equal(state.current.rssi_peak, -45);
  assert.equal(state.current.until, 12000);
  state = banner.present(state, item("axon", 10), 2000);
  assert.equal(state.current.category, "axon");
  assert.equal(state.current.until, 12000);
  state = banner.present(state, item("other", 30), 3000);
  assert.deepEqual(banner.dismiss(state), { current: null, waiting: [] });
});

test("equals wait three seconds and pending kinds collapse into a summary", () => {
  let state = banner.present(banner.empty(), item("a", 60), 0);
  state = banner.present(state, item("b", 60), 10);
  assert.equal(banner.tick(state, 2999).current.category, "a");
  state = banner.tick(state, 3000);
  assert.equal(state.current.category, "b");
  for (const kind of ["c", "d", "c", "e", "f"]) state = banner.present(state, item(kind, 10), 3100);
  assert.equal(state.waiting.length, 3);
  const summary = banner.tick(state, 9000).current;
  assert.equal(summary.count, 4);
  assert.deepEqual(summary.kinds, { c: 2, d: 1, e: 1 });
});

const scheduled = {quiet: true, quiet_seconds: 0, temporary_quiet: false, quiet_hours_until: "06:00"};

async function openFeed() {
  const document = fakeDocument();
  const create = document.createElement;
  document.createElement = tag => {
    const node = create(tag);
    node.dataset = {};
    node.insertBefore = child => node.append(child);
    node.closest = () => feed;
    return node;
  };
  const feed = document.createElement("div");
  feed.querySelector = () => feed.children[0];
  document.getElementById = id => id === "alerts-feed-root" ? feed : document.createElement("div");
  document.querySelector = () => feed;
  document.addEventListener = () => {};
  const window = {document, File: class {}, clearTimeout() {}, setTimeout() {},
    async fetch(url, options) {
      if (options.method === "POST") return Response.json({
        error: "Review the saved lists on Notifications in the workspace."
      }, {status: 409});
      if (url.endsWith("/lists")) return Response.json({watch: [], skip: [], unreadable: ["skip"]});
      return Response.json({...scheduled, rows: [{...item("mine", 1), key: "Desk"}]});
    }};
  vm.runInNewContext(fs.readFileSync(require.resolve("../src/ui/web/static/alerts_panel.js"), "utf8"),
    {window, URLSearchParams});
  await flush();
  return feed;
}

test("scheduled quiet explains the end time and leaves the temporary button available", async () => {
  const feed = await openFeed();
  assert.ok(button(feed, "Quiet 10 min"), feed.textContent);
  assert.match(feed.textContent, /Quiet hours on until 06:00\./);
  assert.doesNotMatch(feed.textContent, /Resume/);
});

test("a refused list save explains the repair beside the pressed button", async () => {
  const add = button(await openFeed(), "Add to silenced list");
  add.click();
  await flush();
  assert.match(add.parentNode.textContent, /Notifications in the workspace/);
});

test("a scheduled feed poll keeps a manual preview playing and holds automatic notices", async () => {
  const document = fakeDocument();
  const root = document.createElement("div");
  document.getElementById = () => root;
  document.querySelector = () => null;
  document.addEventListener = () => {};
  let starts = 0, stops = 0;
  const feed = {...scheduled, prefs: {}, session_id: "drive", next_cursor: 0, rows: []};
  const window = {fetch: async () => Response.json(feed), AudioContext: class {
    createBuffer(_, length) { return {getChannelData: () => new Float32Array(length)}; }
    createGain() { return {gain: {}, connect() {}}; }
    createBufferSource() { return {connect() {}, start() { starts++; }, stop() { stops++; }}; }
  }};
  vm.runInNewContext(fs.readFileSync(require.resolve("../src/ui/web/static/alerts_banner.js"), "utf8"),
    {document, window, URLSearchParams, clearTimeout() {}, setTimeout() {}});
  await window.CCAlertBanner.refresh();
  await window.CCAlertBanner.preview("blip", "medium");
  feed.rows = [{...item("mine", 1), label: "Automatic"}];
  await window.CCAlertBanner.refresh();
  assert.deepEqual([starts, stops], [1, 0]);
  assert.doesNotMatch(root.textContent, /Automatic/);
  Object.assign(feed, {quiet: true, temporary_quiet: true, quiet_seconds: 600});
  await window.CCAlertBanner.refresh();
  assert.equal(stops, 1);
});

test("quiet mode clears a rendered notification and keeps polling the feed", async () => {
  const document = fakeDocument();
  const root = document.createElement("div");
  document.getElementById = () => root;
  document.querySelector = () => null;
  document.addEventListener = () => {};
  const feed = { rows: [], next_cursor: 0, prefs: { tones: false }, session_id: "drive" };
  const window = { CSRF_TOKEN: "test", async fetch(path, options) {
    if (path.endsWith("/quiet")) {
      assert.equal(options.headers["X-CSRF-Token"], "test");
      feed.quiet = JSON.parse(options.body).quiet;
      feed.quiet_seconds = 600;
    }
    return { ok: true, json: async () => feed };
  }};
  vm.runInNewContext(fs.readFileSync(require.resolve("../src/ui/web/static/alerts_banner.js"), "utf8"),
    { document, window, URLSearchParams, clearTimeout() {}, setTimeout() {} });
  await window.CCAlertBanner.refresh();
  feed.rows = [{ ...item("mine", 1), label: "<notice>" }];
  await window.CCAlertBanner.refresh();
  assert.match(root.textContent, /<notice>/);
  await window.CCAlertBanner.setQuiet(true);
  assert.match(root.textContent, /Quiet/);
  assert.doesNotMatch(root.textContent, /<notice>/);
  feed.rows = [];
  await window.CCAlertBanner.setQuiet(false);
  assert.equal(root.textContent, "");
});

test("all synthesized sounds produce finite mono samples at the expected gain steps", () => {
  const context = { createBuffer(channels, length, rate) {
    assert.equal(channels, 1);
    assert.equal(rate, 22050);
    const samples = new Float32Array(length);
    return { getChannelData: () => samples };
  }};
  assert.equal(banner.tones.length, 21);
  for (const tone of banner.tones) {
    const data = banner.synth(context, tone).getChannelData(0);
    assert.ok(data.some(value => value > 0));
    assert.ok(data.every(value => Math.abs(value) <= 1));
  }
  assert.deepEqual(["axon", "flock", "glasses", "adult", "other"].map(banner.defaultTone),
    ["siren", "caw", "ping", "oolala", "blip"]);
  assert.deepEqual(["high", "kinda", "medium", "low", "off"].map(level => banner.amplitude(level)),
    [1, 0.7, 0.45, 0.2, 0].map(share => 0.95 * share ** (1 / 0.6)));
});

test("watch limits are distinct from the most recent silenced entries", () => {
  assert.equal(panel.entryKind("lab*"), "Pattern");
  assert.equal(panel.entryKind("00:11:22:33:44:55"), "Address");
  assert.throws(() => panel.addEntry(["Lab"], "lab", "watch"));
  assert.throws(() => panel.addEntry(Array.from("abcdefgh"), "i", "watch"));
  const updated = panel.addEntry(Array.from({ length: 32 }, (_, n) => String(n)), "new", "skip");
  assert.equal(updated.length, 32);
  assert.equal(updated[0], "new");
  assert.ok(!updated.includes("31"));
});
