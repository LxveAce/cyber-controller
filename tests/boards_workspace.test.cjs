const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/drive_panel.js");

const flush = () => new Promise(resolve => setImmediate(resolve));
const id = "20241201-100000";
const ports = ["left", "<right>"];
const session = {
  id, sources: ports.map(id => ({ family: "board", via: "boards", id })),
  started_at: 1, parts: [], files: [], warnings: [], counts: {}, state: "stopped"
};
const results = [
  { port: "left", wifi: 5, ble: 1, started: true, stale: true, silent_s: 22, firsts: 3, first_at: 1 },
  { port: "<right>", wifi: 0, ble: 0, started: false, firsts: 0 }
];

async function panel(tab, state) {
  const document = fakeDocument(), nodes = {}, calls = [], timers = new Map();
  const node = name => nodes[name] ||= document.createElement("div");
  document.getElementById = node;
  document.addEventListener = () => {};
  node("view-drive").classList.add("on");
  node("subpanel-drive-" + tab).classList.add("on");
  const replies = {
    state, "preflight?sources=boards&name=": { ok: true, preferences: {} },
    "state?boards=1": { active: false, board_ports: ports },
    sessions: session, "live?cursor=0&limit=500": { rows: [], next_cursor: 0 },
    "sessions?cursor=0&limit=21": { rows: [session] },
    ["sessions/" + id + "/resume?boards=1"]: session,
    ["sessions/" + id]: { ...session, boards: results }
  };
  mount({
    document, CSRF_TOKEN: "test",
    CCGeoMap: { mount: () => ({ destroy() {} }) },
    setTimeout(fn, ms) { timers.set(ms, fn); return ms; },
    clearTimeout(ms) { timers.delete(ms); },
    async fetch(url, options) {
      const path = url.slice("/api/drive/".length);
      calls.push({ path, ...options });
      return { ok: !!replies[path], json: async () => replies[path] || { error: "Missing response" } };
    }
  });
  await flush();
  return { root: node("drive-" + tab + "-root"), calls, replies, refresh: () => timers.get(2000)() };
}

function select(root, text) {
  const label = tagged(root, "label").find(node => node.textContent === text && node.shown);
  const box = tagged(label, "input")[0];
  box.checked = true;
  box.fire("change");
}

for (const selected of [["<right>"], ports]) {
  test("Start with " + selected.length + " selected boards after inventory refresh", async () => {
    const { root, calls, refresh } = await panel("session", { active: false, can_select_boards: true });
    assert.deepEqual(calls.map(call => call.path), ["state"]);
    select(root, "Connected boards");
    await flush();
    assert.equal(calls.at(-1).path, "state?boards=1");
    button(root, "Start drive").click();
    await flush();
    assert.match(root.textContent, /Choose at least one connected board/);
    assert.ok(calls.every(call => !call.method));
    for (const port of selected) select(root, port);
    await refresh();
    button(root, "Start drive").click();
    await flush();
    const post = calls.find(call => call.method === "POST");
    assert.equal(post.path, "sessions");
    assert.equal(post.headers["X-CSRF-Token"], "test");
    assert.deepEqual(JSON.parse(post.body), { name: "", sources: ["boards"], boards: { ports: selected } });
    assert.ok(calls.every(call => !call.path.includes("right")));
  });
}

test("Live results distinguish silence and failed input, then refresh first sightings", async () => {
  const state = { active: true, state: "running", session, counts: {}, boards: results };
  const { root, refresh } = await panel("session", state);
  assert.match(root.textContent, /left.*Silent for 22 s.*Wi-Fi 5.*BLE 1.*First sightings 3.*First at/);
  assert.match(root.textContent, /<right> · Start failed/);
  state.boards = [{ ...results[0], stale: false, silent_s: 1, firsts: 4 }, results[1]];
  await refresh();
  assert.doesNotMatch(root.textContent, /Silent for/);
  assert.match(root.textContent, /Last sighting 1 s ago.*First sightings 4/);
});

test("Saved board totals reopen from the session library", async () => {
  const { root } = await panel("files");
  button(root, "Board results").click();
  await flush();
  assert.match(root.textContent, /Wi-Fi 5.*First sightings 3.*<right> · Start failed/);
});

test("Resume requests local access for the saved board selection", async () => {
  const { root, calls } = await panel("files");
  button(root, "Resume").click();
  await flush();
  const post = calls.find(call => call.method === "POST");
  assert.equal(post.path, "sessions/" + id + "/resume?boards=1");
  assert.equal(post.headers["X-CSRF-Token"], "test");
});
