const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/scanners_panel.js");

const settle = () => new Promise(resolve => setImmediate(resolve));

function fixture(tab = "boards") {
  const document = fakeDocument();
  const view = document.createElement("section");
  const root = document.createElement("div");
  document.getElementById = id => ({
    "view-scanners": view, ["subpanel-scanners-" + tab]: view, ["scanners-" + tab + "-root"]: root
  })[id];
  document.addEventListener = () => {};
  const calls = [], timers = new Map();
  const board = { name: "<img>", id: "00000000000a", saved: true, link_state: "ready",
    health: { sweeps: 9, networks: 3, devices: 2, board_dropped: 0, seq_lost: 0, bad_lines: 1 } };
  const state = { available: true, nodes: [board], links: [], candidates: [] };
  const hub = { last_hub: null, members: [], discrepancies: [] };
  const win = {
    document, CSRF_TOKEN: "token", confirm: () => false,
    setTimeout: (fn, delay) => { timers.set(delay, fn); return delay; },
    clearTimeout: id => timers.delete(id),
    async fetch(url, options) {
      const body = options.body && JSON.parse(options.body);
      calls.push({ url, body, headers: options.headers });
      const reply = data => ({ ok: true, json: () => data });
      if (url.endsWith("/state")) return reply(state);
      if (url.endsWith("/hub")) return reply(hub);
      if (url.endsWith("/plan")) return reply({ plans: {} });
      if (url.includes("/events?")) return reply({ rows: [{ detail: "<script>" }], next_cursor: 7 });
      if (url.endsWith("/control") && !body.confirm) return { status: 409, ok: false,
        json: () => ({ error: "confirm_required", reasons: ["Ends sweep"], notes: [] }) };
      return reply({ ok: true });
    }
  };
  const panel = mount(win);
  return { panel, view, win, root, calls, timers, board, state, hub };
}

test("board and plan rows reflect the latest plan report as text", async () => {
  for (const tab of ["boards", "plan"]) {
    const { panel, view, root, timers, board } = fixture(tab);
    view.className = "on";
    board.health.plan_version = 3;
    board.health.plan_state = "sent";
    await panel.syncVisibility();
    assert.match(root.textContent, /Plan 3 sent\./);
    board.health.plan_state = "accepted";
    await timers.get(2000)();
    assert.match(root.textContent, /Plan 3 accepted\./);
    board.health.plan_state = "rejected:<b>country</b>";
    await timers.get(2000)();
    assert.ok(root.textContent.includes("Plan 3 rejected: the node refused <b>country</b>."));
    assert.equal(tagged(root, "b").length, 0);
    board.health.plan_state = "none";
    await timers.get(2000)();
    assert.doesNotMatch(root.textContent, /Plan 3/);
  }
});

test("the remembered hub needs a ready link and a role report before pairing", async () => {
  for (const tab of ["boards", "hub"]) {
    const { panel, view, root, timers, board, state, hub } = fixture(tab);
    view.className = "on";
    board.is_hub = true;
    board.link_state = "unplugged";
    hub.last_hub = board.id;
    hub.members = [{ id: board.id, state: "lost" }, { id: "00000000000b", state: "pending" }];
    hub.discrepancies = [{ id: board.id, kind: "hub_not_linked" }];
    await panel.syncVisibility();
    assert.ok(root.textContent.includes("Was the hub. Not linked now."));
    assert.doesNotMatch(root.textContent, /Active hub|Pair for|Admit|Forget|hub_not_linked/);
    board.link_state = "ready";
    state.links = [{ port: "COM5", node_id: board.id, state: "ready" }];
    hub.discrepancies[0].kind = "hub_role_unconfirmed";
    await timers.get(2000)();
    assert.ok(root.textContent.includes("Hub role not confirmed yet."));
    assert.doesNotMatch(root.textContent, /Active hub|Pair for|Admit|Forget|hub_role_unconfirmed/);
    hub.discrepancies = [];
    await timers.get(2000)();
    assert.match(root.textContent, /Active hub\./);
    if (tab === "hub") {
      assert.ok(button(root, "Pair for 60 seconds"));
      assert.ok(button(root, "Admit"));
      assert.equal(tagged(root, "button").filter(b => b.textContent === "Forget").length, 1);
    }
    state.links = [];
    await timers.get(2000)();
    assert.doesNotMatch(root.textContent, /Active hub|Pair for|Admit|Forget/);
  }
});

test("board text stays literal, edits survive polling and hidden tabs stop polling", async () => {
  const { panel, view, root, calls, timers } = fixture();
  assert.equal(calls.length, 0);
  view.className = "on";
  await panel.syncVisibility();
  assert.match(root.textContent, /<img>/);
  assert.match(root.textContent, /<script>/);
  assert.match(root.textContent, /9 sweeps/);
  assert.equal(tagged(root, "img").length, 0);
  const name = tagged(root, "input")[0];
  name.value = "Edited";
  await timers.get(2000)();
  assert.equal(tagged(root, "input")[0].value, "Edited");
  await timers.get(1000)();
  assert.match(calls.at(-1).url, /cursor=7/);
  view.className = "";
  panel.syncVisibility();
  assert.equal(timers.size, 0);
});

test("a restart only repeats with confirmation after the person agrees", async () => {
  const { view, panel, win, calls, root } = fixture();
  view.className = "on";
  await panel.syncVisibility();
  const restart = button(root, "Restart");
  const controls = () => calls.filter(c => c.url.endsWith("/nodes/00000000000a/control"));
  restart.click();
  await settle();
  assert.equal(controls().length, 1);
  assert.equal(controls()[0].body.confirm, undefined);
  assert.equal(controls()[0].headers["X-CSRF-Token"], "token");
  win.confirm = message => message.includes("Ends sweep");
  restart.click();
  await settle();
  assert.deepEqual(controls().map(c => c.body.confirm), [undefined, undefined, true]);
});
