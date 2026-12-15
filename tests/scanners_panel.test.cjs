const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { mount } = require("../src/ui/web/static/scanners_panel.js");

const settle = () => new Promise(resolve => setImmediate(resolve));

function fixture() {
  const document = fakeDocument();
  const view = document.createElement("section");
  const root = document.createElement("div");
  document.getElementById = id => ({
    "view-scanners": view, "subpanel-scanners-boards": view, "scanners-boards-root": root
  })[id];
  document.addEventListener = () => {};
  const calls = [], timers = new Map();
  const board = { name: "<img>", id: "00000000000a", saved: true, link_state: "ready",
    health: { sweeps: 9, networks: 3, devices: 2, board_dropped: 0, seq_lost: 0, bad_lines: 1 } };
  const win = {
    document, CSRF_TOKEN: "token", confirm: () => false,
    setTimeout: (fn, delay) => { timers.set(delay, fn); return delay; },
    clearTimeout: id => timers.delete(id),
    async fetch(url, options) {
      const body = options.body && JSON.parse(options.body);
      calls.push({ url, body, headers: options.headers });
      const reply = data => ({ ok: true, json: () => data });
      if (url.endsWith("/state")) return reply({ available: true, nodes: [board], links: [], candidates: [] });
      if (url.includes("/events?")) return reply({ rows: [{ detail: "<script>" }], next_cursor: 7 });
      if (url.endsWith("/control") && !body.confirm) return { status: 409, ok: false,
        json: () => ({ error: "confirm_required", reasons: ["Ends sweep"], notes: [] }) };
      return reply({ ok: true });
    }
  };
  const panel = mount(win);
  return { panel, view, win, root, calls, timers };
}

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
