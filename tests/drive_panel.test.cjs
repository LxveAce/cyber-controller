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

test("Library shows companion digests and outcomes and never resumes an import", async () => {
  const { show, replies } = fixture();
  replies["sessions?cursor=0&limit=21"] = { rows: [{
    ...session, state: "stopped", origin: "import", counts: { rows: 4 }, parts: [],
    files: [{ name: "track.gpx", kind: "track", sha256: "digest", rows_ok: 4, bytes: 120 }],
    outcomes: { "track.gpx": { result: "sent" } }
  }] };
  const root = await show("files");
  assert.match(root.textContent, /track.gpx.*digest.*sent/);
  assert.equal(button(root, "Resume"), undefined);
});

test("The header shows GPS, pending saves and queue, warns on exit and returns to Session", async () => {
  const { win, replies, events, timers, node } = fixture();
  win.CCDrive = drive;
  replies["/api/uploads/state"] = { waiting: 2 };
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
