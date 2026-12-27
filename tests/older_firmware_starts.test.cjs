// The older Firmware card, Board panel and Backups page start work on the board the device list
// showed on the port when the person confirmed it. Each start names that board, so another one put
// on the port before the request reaches the app gets nothing (the route's refusal is tested in
// tests/workspace/test_wire_firmware_run.py). No request leaves the test.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const { dashboard } = require("./device_dash_groups.cjs");

const STATIC = path.join(__dirname, "..", "src", "ui", "web", "static");
const SHOWN = "b".repeat(64);
const ANOTHER = "c".repeat(64);

function el(fields = {}) {
  return {
    dataset: {}, style: {}, children: [], listeners: {}, textContent: "", value: "",
    hidden: false, disabled: false,
    appendChild(child) { this.children.push(child); child.parentNode = this; return child; },
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); },
    after(next) { this.nextElementSibling = next; }, setAttribute() {}, focus() {}, contains: () => true,
    querySelector: () => null, querySelectorAll: () => [],
    replaceChildren() { this.children = []; },
    fire(type, event = {}) { return Promise.all((this.listeners[type] || []).map(fn => fn(event))); },
    ...fields,
  };
}

// A page's world: its elements by id, the requests it sent, and the progress socket it opened.
function world(byId, answers) {
  const created = [], sent = [], sockets = [];
  const document = {
    getElementById: id => byId[id] || null,
    createElement: () => { const node = el(); created.push(node); return node; },
    querySelector: () => null, querySelectorAll: () => [],
  };
  const window = {
    CSRF_TOKEN: "t", confirm: () => true,
    io() {
      const handlers = {};
      const socket = { on: (name, fn) => { handlers[name] = fn; },
        once: (name, fn) => { handlers[name] = fn; }, disconnect() {}, handlers };
      sockets.push(socket);
      return socket;
    },
  };
  const fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined;
    sent.push({ url, body });
    const data = typeof answers[url] === "function" ? answers[url](body) : answers[url] || {};
    return { ok: true, status: 200, json: async () => data };
  };
  const context = vm.createContext({ window, document, fetch, location: { username: "", password: "" },
    MutationObserver: class { observe() {} }, Promise, JSON, Number, Array, Error, Map });
  const reader = path.join(STATIC, "firmware_end.js");
  vm.runInContext(fs.readFileSync(reader, "utf8"), context);
  return { context, window, document, created, sent, sockets,
    connect: () => sockets.at(-1).handlers.connect() };
}

function run(file, page) {
  vm.runInContext(fs.readFileSync(path.join(STATIC, file), "utf8"), page.context);
}

const job = status => body => ({ port: body.port, work: "w1", status });

function boardPanel() {
  const chosen = el({ dataset: { pickerPort: "COM7", board: SHOWN } });
  const row = el({ dataset: { port: "COM7", board: SHOWN } });
  const flash = el({ dataset: { firmwareName: "mine.bin", automatic: "true" },
    parentNode: { querySelector: () => ({ value: "" }) } });
  const byId = {
    "dash-devices": el({ querySelector: selector =>
      selector === '.device-pick[aria-pressed="true"]' ? chosen : null }),
    "sel-body": el(), "board-read": el({ parentNode: el() }), "board-result": el({ parentNode: el() }),
    "fw-files": el(), "fw-ports": el({ querySelector: () => row }), "fw-file-message": el(),
  };
  const page = world(byId, { "/api/erase": job("erase"), "/api/board/cyd": job("cyd-detect"),
    "/api/flash-file": job("flash-file") });
  run("board.js", page);
  const button = words => page.created.find(node => node.textContent === words);
  // The list shows another board on the port while the person reads the question.
  page.window.confirm = () => { chosen.dataset.board = row.dataset.board = ANOTHER; return true; };
  return { page, chosen, row, byId, flash, button };
}

test("the device picker rows carry the name of the board on each port", async () => {
  const dash = dashboard();
  await dash.refresh([{ port: "COM7", connected: true, board: SHOWN }, { port: "COM8", connected: false }]);
  assert.equal(dash.button("COM7").dataset.board, SHOWN);
  assert.equal(dash.button("COM8").dataset.board, undefined);
  assert.match(dash.ctx.devicePickerRow({ port: "COM7", board: SHOWN }, "COM7"), new RegExp('data-board="' + SHOWN + '"'));
  assert.doesNotMatch(dash.ctx.devicePickerRow({ port: "COM8" }, "COM7"), /data-board/);
});

for (const [words, url] of [["Erase board", "/api/erase"], ["Detect CYD panel", "/api/board/cyd"]]) {
  test(words + " names the board the picker showed when it was confirmed", async () => {
    const { page, button } = boardPanel();
    await button(words).fire("click");
    await page.connect();
    assert.deepEqual(page.sent.map(({ url }) => url), [url]);
    assert.equal(page.sent[0].body.board, SHOWN);
    assert.equal(page.sent[0].body.confirm, true);
  });
}

test("only an explicit false can rule out an erase", async () => {
  for (const started of [null, undefined, "false", true, false]) {
    for (const busy of [false, true]) for (const success of [false, true]) {
      const { page, button } = boardPanel();
      await button("Erase board").fire("click");
      await page.connect();
      const result = page.created.find(node => node.textContent.includes("Waiting for progress"));
      const end = { port: "COM7", work: "w1", done: true, busy, success };
      if (started !== undefined) end.started = started;
      page.sockets.at(-1).handlers.erase_progress(end);
      if (started !== false || success) {
        assert.doesNotMatch(result.textContent, /did not start|nothing was written|nothing was erased/i,
          JSON.stringify(end) + " gave " + result.textContent);
      }
    }
  }
});

test("a kept file is flashed on the board the Firmware port list showed when it was confirmed", async () => {
  const { page, byId, flash } = boardPanel();
  await byId["fw-files"].fire("click", { target: { closest: () => flash } });
  await page.connect();
  assert.deepEqual(page.sent.map(({ url, body }) => [url, body.board, body.name]),
    [["/api/flash-file", SHOWN, "mine.bin"]]);
});

test("a detection refused because the board changed says nothing was written", async () => {
  const { page, button } = boardPanel();
  await button("Detect CYD panel").fire("click");
  await page.connect();
  page.sockets.at(-1).handlers.cyd_progress({ port: "COM7", work: "w1", done: true, status: "unknown",
    firmware_changed: false, message: "The board on COM7 changed after this work was asked for." });
  assert.ok(page.created.some(node => /changed after this work was asked for/.test(node.textContent)));
  assert.ok(!page.created.some(node => /firmware may have changed|replaced/.test(node.textContent)));
});

function backupsPage() {
  const row = el({ dataset: { port: "COM7", board: SHOWN } });
  const byId = {};
  for (const id of ["fw-backups", "fw-backup-start", "fw-backups-refresh", "fw-backup-progress",
    "fw-backups-status", "fw-backups-list"]) byId[id] = el();
  byId["fw-ports"] = el({ querySelector: () => row });
  byId["fw-backup-label"] = el({ value: "Lab" });
  const page = world(byId, { "/api/remote-access": { local_only: true },
    "/api/backups": { backups: [{ name: "kept.bin", size: 64, sha256: "a".repeat(64) }] },
    "/api/backup": job("backup"), "/api/restore": job("restore") });
  run("backups.js", page);
  return { page, row, byId };
}

test("a backup names the board the port list showed when it was started", async () => {
  const { page, row, byId } = backupsPage();
  await byId["fw-backup-start"].fire("click");
  row.dataset.board = ANOTHER;
  await page.connect();
  const backup = page.sent.find(({ url }) => url === "/api/backup");
  assert.equal(backup.body.board, SHOWN);
});

test("a restore names the board it was confirmed for, and a change during the question stops it", async () => {
  const { page, row, byId } = backupsPage();
  await byId["fw-backups-refresh"].fire("click");
  const restore = () => page.created.find(node => node.textContent === "Restore to selected board");
  await restore().fire("click");
  await page.connect();
  assert.equal(page.sent.find(({ url }) => url === "/api/restore").body.board, SHOWN);

  const again = backupsPage();
  await again.byId["fw-backups-refresh"].fire("click");
  again.page.window.confirm = () => { again.row.dataset.board = ANOTHER; return true; };
  await again.page.created.find(node => node.textContent === "Restore to selected board").fire("click");
  assert.equal(again.page.sockets.length, 0);
  assert.ok(!again.page.sent.some(({ url }) => url === "/api/restore"));
  assert.match(again.byId["fw-backup-progress"].textContent, /selected board changed/);
});

function queuePage(respond) {
  const chosen = el({ dataset: { port: "COM7", board: SHOWN } });
  const fwRow = el({ querySelector: () => ({ value: "" }) });
  const flashButton = el({ dataset: { profile: "Marauder" }, closest: () => fwRow });
  const parts = {};
  for (const id of ["fw-queue-add", "fw-queue-run", "fw-queue-clear", "fw-queue-stop", "fw-queue-message",
    "fw-queue-jobs"]) parts["#" + id] = el();
  parts["#fw-queue-profile"] = el({ value: "Marauder", options: [1] });
  const byId = { "fw-queue": el({ querySelector: selector => parts[selector] || null }) };
  const page = world(byId, {});
  page.document.querySelector = selector => selector === "#fw-ports .dev-row.sel" ? chosen : null;
  page.document.querySelectorAll = selector => selector === ".fw-flash[data-profile]" ? [flashButton] : [];
  page.window.CCViews = { "device-fw": () => {} };
  const posts = [];
  const handlers = {};
  const ctx = { ensureSocket() {}, socket: { connected: true, on(name, fn) { handlers[name] = fn; } },
    postJSON: (url, body) => { posts.push({ url, body }); return respond(posts.length); } };
  run("flash_queue.js", page);
  page.window.CCViews["device-fw"](ctx);
  return { parts, handlers, chosen, posts };
}

test("each queued flash names the board the port list showed when it was added", async () => {
  const { parts, chosen, posts } = queuePage(() => new Promise(() => {}));
  await parts["#fw-queue-add"].fire("click");
  chosen.dataset.board = ANOTHER;
  await parts["#fw-queue-run"].fire("click");
  assert.deepEqual(posts.map(({ url, body }) => [url, body.port, body.board]), [["/api/flash", "COM7", SHOWN]]);
});

for (const [before, after] of [[undefined, SHOWN], [SHOWN, ANOTHER], [ANOTHER, undefined]]) {
  test("the picker follows a board ID change from " + before?.[0] + " to " + after?.[0], async () => {
    const dash = dashboard();
    const row = { port: "USB-A", name: "same", connected: false, firmware: "marauder" };
    await dash.refresh([{ ...row, board: before }]);
    assert.equal(dash.button(row.port).dataset.board, before);
    await dash.refresh([{ ...row, board: after }]);
    assert.equal(dash.button(row.port).dataset.board, after);
    await dash.refresh([{ ...row, board: after }]);
    assert.equal(dash.button(row.port).dataset.board, after);
  });
}

const unknownEnds = [
  "The tool was stopped. No write was observed; whether the board changed is not known.",
  "The tool was stopped. Whether the board changed is not known.",
  "The tool ended without a result. No write was observed; whether the board changed is not known.",
  "The tool ended without a result. Whether the board changed is not known.",
  "The app could not see the tool end, and it may still hold the port. Whether the board changed is not known.",
];
const begun = "The tool had begun to write and was not seen to finish. The board may hold part of the new firmware.";
const messages = [...unknownEnds, begun, "  <Board> finished.  "];

for (const kind of ["restore", "backup", "erase", "flash_file", "cyd"]) {
  test(kind + " keeps the whole matching result apart from context", async () => {
    for (const original of messages) {
      const backup = kind === "backup" || kind === "restore";
      const { page, byId, button, flash } = backup ? backupsPage() : boardPanel();
      if (kind === "restore") {
        await byId["fw-backups-refresh"].fire("click");
        await page.created.find(node => node.textContent === "Restore to selected board").fire("click");
      } else if (kind === "backup") await byId["fw-backup-start"].fire("click");
      else if (kind === "flash_file") await byId["fw-files"].fire("click", { target: { closest: () => flash } });
      else await button(kind === "erase" ? "Erase board" : "Detect CYD panel").fire("click");
      const send = page.sockets.at(-1).handlers[kind + "_progress"];
      const message = kind === "restore" ? original.replace("new firmware", "backup") :
        kind === "erase" && original === begun ?
          "The tool had begun to erase and was not seen to finish. Part of what was on the board may be gone." : original;
      const value = unknownEnds.includes(message) ? null : true;
      const end = { port: "COM7", work: "w1", done: true, message, started: value, wrote: value,
        success: kind === "backup", size_detected: false, name: "test.bin", size: 64, sha256: "abc" };
      send({ ...end, work: "wrong", message: "Wrong job" });
      send({ ...end, port: "other", message: "Wrong port" });
      send({ ...end, done: false, percent: 100, message: "Waiting" });
      send(end);
      await page.connect();
      send({ ...end, message: "Late" });
      const result = backup ? byId["fw-backup-progress"] : kind === "flash_file" ? byId["fw-file-message"] :
        page.created.find(node => node.dataset.end !== undefined && node.textContent);
      assert.equal(result?.textContent, message);
      assert.equal(result.dataset.end, "");
      const facts = result.nextElementSibling.children.map(node => node.textContent).join(" ");
      assert.match(facts, /COM7/);
      if (kind === "backup") assert.match(facts, /test.bin.*64.*abc.*may be incomplete/);
      if (kind === "cyd") assert.match(facts, /firmware may have changed/i);
    }
  });
}

const ticket = { port: "COM7", profile: "Marauder", flash: "aaaabbbb" };
const tick = () => new Promise(resolve => setImmediate(resolve));
test("the queue cannot mistake a final for a command", async () => {
  for (const message of [...messages, "Ready", "Flashed and verified"]) {
    const { parts, handlers, posts } = queuePage(() => Promise.resolve(ticket));
    await parts["#fw-queue-add"].fire("click");
    const run = parts["#fw-queue-run"].fire("click");
    const event = { ...ticket, wrote: unknownEnds.includes(message) ? null : true, done: true, message };
    handlers.flash_progress({ ...event, flash: "other", message: "other" });
    handlers.flash_progress(event);
    await run;
    await tick();
    handlers.flash_progress({ ...ticket, percent: 100 });
    const label = parts["#fw-queue-jobs"].children.at(-1).children[0];
    assert.equal(label.textContent, message);
    assert.equal(label.dataset.end, "");
    assert.match(label.nextElementSibling.children.map(node => node.textContent).join(" "), /COM7/);
    assert.equal(posts.length, 1);
    assert.equal(parts["#fw-queue-run"].disabled, true);
  }
});

test("the queue continues only after a proven refusal", async () => {
  for (const error of ["board_changed", 409, "Closing", 408, 503, new SyntaxError("HTML"), Error("lost"), null]) {
    const refusal = typeof error === "string" || error === 409;
    const { parts, posts } = queuePage(n => n > 1 ? new Promise(() => {}) :
      error === null ? Promise.resolve({ ...ticket, flash: "" }) : Promise.reject(error));
    for (let i = 0; i < 2; i++) await parts["#fw-queue-add"].fire("click");
    await parts["#fw-queue-run"].fire("click");
    await tick();
    assert.equal(posts.length, refusal ? 2 : 1, String(error));
    const result = parts["#fw-queue-jobs"].children.at(-2).children[0].textContent;
    if (refusal) assert.match(result, /did not start/i);
    else {
      assert.equal(result, "Board state unknown. Check the board before retrying.");
      assert.match(parts["#fw-queue-message"].textContent, /paused/);
    }
  }
});

test("a lost board request never promises the operation did not start", async () => {
  for (const kind of ["erase", "detect", "file"]) {
    for (const [status, data, refusal] of [[409, {}, true], [503, { error: "closed" }, true],
      [408, {}, false], [503, {}, false], [400, null, false], [200, {}, false], [0, {}, false]]) {
      const { page, button, byId, flash } = boardPanel();
      page.context.fetch = async () => {
        if (!status) throw Error("offline");
        return { status, ok: status === 200, json: async () => {
          if (data === null) throw SyntaxError("HTML");
          return data;
        } };
      };
      if (kind === "file") await byId["fw-files"].fire("click", { target: { closest: () => flash } });
      else await button(kind === "erase" ? "Erase board" : "Detect CYD panel").fire("click");
      const result = kind === "file" ? byId["fw-file-message"] :
        page.created.find(node => /Connecting to (progress|detection)/.test(node.textContent));
      await page.connect();
      if (refusal) assert.match(result.textContent, /did not start|request failed/i);
      else {
        assert.doesNotMatch(result.textContent, /did not start|nothing was/i);
        assert.match(result.textContent, /unknown|identify the work/i);
      }
    }
  }
});
