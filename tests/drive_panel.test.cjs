const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const drive = require("../src/ui/web/static/drive_panel.js");
const header = require("../src/ui/web/static/field_status.js");

const flush = () => new Promise(resolve => setImmediate(resolve));
const id = "20240101-000000";
const session = { id, name: "Route", started_at: 1, sources: [{ family: "board" }], warnings: [] };
const running = {
  active: true, state: "running", session, position: { usable: true, satellites: 8 },
  counts: { wifi: 12, stored: 6, pending: 3 },
  warnings: [{ code: "position", text: "No fix" }, { code: "storage", text: "Write failed" }]
};

function fixture() {
  const document = fakeDocument(), nodes = {}, events = {}, timers = new Map(), calls = [];
  const node = key => nodes[key] ||= document.createElement("div");
  document.getElementById = node;
  document.addEventListener = (type, fn) => { events[type] = fn; };
  const replies = { state: running }, maps = [];
  const win = {
    document, CSRF_TOKEN: "test", confirm: () => false,
    addEventListener: document.addEventListener,
    setTimeout(fn, delay) { timers.set(delay, fn); return fn; },
    clearTimeout(fn) { for (const [ms, cb] of timers) if (cb === fn) timers.delete(ms); },
    async fetch(url, options) {
      const path = url.replace("/api/drive/", "");
      calls.push({ path, ...options });
      const data = replies[path];
      return { ok: !!data, json: async () => data || { error: "Unavailable" } };
    },
    CCGeoMap: { mount(root, options) { maps.push(options); return { destroy() { maps.pop(); } }; } }
  };
  async function show(tab) {
    node("view-drive").classList.add("on");
    for (const key of ["session", "sources", "files"]) {
      node("subpanel-drive-" + key).classList.toggle("on", key === tab);
    }
    if (!win.CCDrive) win.CCDrive = drive.mount(win);
    else win.CCDrive.syncVisibility();
    await flush();
    return node("drive-" + tab + "-root");
  }
  return { win, node, show, events, timers, calls, replies, maps };
}

test("Live counts survive filtering, storage warnings come first and leaving stops the map and both polls", async () => {
  const { replies, show, maps, timers } = fixture();
  replies["live?cursor=0&limit=500"] = { rows: [
    { session_id: id, kind: "wifi", address: "A", name: "<b>Guest</b>", rssi: -71, heard_at: 1 },
    { session_id: id, kind: "ble", address: "B", name: "Beacon", heard_at: 2 }
  ], next_cursor: 2, dropped: 0 };
  const root = await show("session");
  assert.match(root.textContent, /Write failed.*No fix.*Wi-Fi12.*Stored6Pending3.*Beacon.*<b>Guest<\/b>/);
  assert.deepEqual(maps, [{ session: id, follow: true }]);
  const filter = tagged(root, "select")[0];
  filter.value = "wifi";
  filter.fire("change");
  assert.doesNotMatch(root.textContent, /Beacon/);
  replies["live?cursor=2&limit=500"] = { rows: [], next_cursor: 2, dropped: 5 };
  await timers.get(1000)();
  assert.match(root.textContent, /Wi-Fi12.*missed 5.*Guest/);
  await show("report");
  assert.equal(maps.length, 0);
  assert.equal(timers.size, 0);
});

test("Sources shows a missing family, busy and stalled inputs and the scan notice", async () => {
  const { show, replies } = fixture();
  replies.hardware = {
    position: { usable: true }, host_ble: { running: true },
    scanners: { state: "stalled", reason: "No data" }, sdr: "not available"
  };
  const root = await show("sources");
  assert.match(root.textContent, /active scan sends probe requests.*GPSReady.*Host BluetoothBusy/);
  assert.match(root.textContent, /Scanner nodesStalled · No data.*SDR receiversMissing.*LoRa radiosMissing/);
});

test("GPS preferences stay in the request body", async () => {
  const { show, replies, calls } = fixture();
  replies.prefs = {
    drive: { row_policy: "full", part_rows: 2000, ignore: [] },
    gps: { source: "gpsd", gpsd_host: "localhost", gpsd_port: 2947 }
  };
  const root = await show("sources");
  button(root, "Save preferences").click();
  await flush();
  const post = calls.find(call => call.method === "POST");
  assert.equal(post.path, "prefs");
  assert.deepEqual(JSON.parse(post.body), replies.prefs);
});

test("Failed preflight and cancelled discard send no writes, saving targets the active session", async () => {
  const { show, replies, calls, timers } = fixture();
  replies.state = { active: false, position: {} };
  const root = await show("session");
  tagged(root, "input").find(n => n.type === "checkbox").checked = true;
  replies["preflight?sources=hostradio&name="] = { ok: false, reason: "Storage unavailable" };
  button(root, "Start drive").click();
  await flush();
  assert.match(root.textContent, /Storage unavailable/);
  replies.state = running;
  await timers.get(2000)();
  button(root, "Discard…").click();
  assert.ok(calls.every(c => !c.method));
  replies["sessions/" + id + "/stop"] = { ...session, state: "stopped" };
  replies.state = { active: false };
  button(root, "Stop and save").click();
  await flush();
  const post = calls.find(c => c.method === "POST");
  assert.equal(post.path, "sessions/" + id + "/stop");
  assert.equal(post.headers["X-CSRF-Token"], "test");
  assert.deepEqual(JSON.parse(post.body), { keep: true });
  assert.ok(button(root, "Start drive"));
});

test("Library shows upload results by file and service and never resumes an import", async () => {
  const { show, replies } = fixture();
  const time = 1700000000;
  replies["sessions?cursor=0&limit=21"] = { rows: [{
    ...session, state: "stopped", origin: "import", counts: { rows: 4 },
    parts: [{ filename: "part.csv", kind: "wigle", index: 1, sha256: "digest", rows: 4, bytes: 120 }],
    files: [{ name: "track.gpx", kind: "track", sha256: "track-digest", rows_ok: 4, bytes: 120 }],
    outcomes: {
      "part.csv": {
        wigle: { state: "done", detail: "Accepted", ref: "abc", time },
        wdgwars: { state: "unconfirmed", detail: "Check your uploads", ref: "42", time },
        wardrift: { state: "retry", detail: "<busy>", ref: "", time }
      },
      "track.gpx": {}
    }
  }] };
  const root = await show("files");
  const [part, track] = tagged(root, "div").filter(n => n.className === "drive-file");
  assert.match(part.textContent, /part\.csv.*digest.*WiGLE · Uploaded · Accepted · Receipt abc/);
  assert.ok(part.textContent.includes(new Date(time * 1000).toLocaleString()));
  assert.match(part.textContent, /WDG Wars · Answered without confirming · Check your uploads/);
  assert.match(part.textContent, /Wardrift · Retry needed · <busy>/);
  assert.match(track.textContent, /track\.gpx.*track-digest.*No upload recorded/);
  assert.doesNotMatch(track.textContent, /WiGLE|Wardrift/);
  assert.equal(button(root, "Resume"), undefined);
});

test("Downloads encode the session, format and optional WiGLE part separately", async () => {
  const { show, replies, win } = fixture();
  const downloads = [];
  win.location = { assign(url) { downloads.push(url); } };
  replies["sessions?cursor=0&limit=21"] = { rows: [{
    ...session, id: "a/b", state: "stopped", counts: {}, files: [],
    parts: [{ filename: "part.csv", kind: "wigle", index: 0, rows: 1, bytes: 80 }]
  }] };
  const root = await show("files");
  const format = tagged(root, "select")[0], download = button(root, "Download");
  format.value = "csv";
  download.click();
  format.value = tagged(format, "option").find(option => option.textContent === "WiGLE part 0").value;
  download.click();
  format.value = "csv&part=4";
  download.click();
  const base = "/api/drive/sessions/a%2Fb/export?format=";
  assert.deepEqual(downloads, [base + "csv", base + "wigle&part=0", base + "csv%26part%3D4"]);
});

test("The header shows GPS, pending saves and queue, warns on exit and returns to Session", async () => {
  const { win, replies, events, timers, node } = fixture();
  win.CCDrive = drive;
  replies["/api/uploads/state"] = { available: true, queue: {
    waiting: 2, waiting_files: [{ ready: true }, { ready: true }]
  } };
  header.mount(win);
  await flush();
  assert.match(node("field-status-root").textContent, /GPS 8 sat.*Storage warning.*3 pending.*2 queued/);
  assert.ok(timers.has(5000));
  const exit = { preventDefault() { this.warned = true; } };
  events.beforeunload(exit);
  assert.ok(exit.warned);
  tagged(node("field-status-root"), "button")[0].click();
  assert.equal(win.document.activeElement, node("subtab-drive-session"));
});

test("Header counts files that need requeuing and distinguishes an empty queue from an outage", async () => {
  const { win, replies, timers, node } = fixture();
  win.CCDrive = drive;
  const queue = { waiting: 2, waiting_files: [
    { ready: false, services: { wigle: "pending", wardrift: "retry" } },
    { ready: true, services: { wigle: "pending" } }
  ] };
  replies["/api/uploads/state"] = { available: true, queue };
  header.mount(win);
  await flush();
  const root = node("field-status-root");
  assert.match(root.textContent, /2 waiting · 1 to requeue/);
  replies["/api/uploads/state"] = { available: true, queue: { waiting: 0, waiting_files: [] } };
  await timers.get(5000)();
  assert.match(root.textContent, /0 queued$/);
  replies["/api/uploads/state"] = null;
  await timers.get(5000)();
  assert.match(root.textContent, /GPS 8 sat.*Queue unavailable$/);
});
