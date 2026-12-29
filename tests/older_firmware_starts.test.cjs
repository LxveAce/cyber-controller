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
  const created = [], sent = [], sockets = [], onWindow = el();
  const document = {
    getElementById: id => byId[id] || null,
    createElement: () => { const node = el(); created.push(node); return node; },
    querySelector: () => null, querySelectorAll: () => [],
  };
  const window = {
    CSRF_TOKEN: "t", confirm: () => true, addEventListener: (type, fn) => onWindow.addEventListener(type, fn),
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
  return { context, window, document, created, sent, sockets, onWindow,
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

function queuePage(respond, modeSelect = { value: "" }) {
  const chosen = el({ dataset: { port: "COM7", board: SHOWN } });
  const fwRow = el({ querySelector: selector => selector === ".fw-mode" ? modeSelect : { value: "" } });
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
  return { page, parts, handlers, chosen, posts };
}

const WORDS = {
  "": "The profile chooses the mode and may erase the whole flash. Settings and user data are not guaranteed to remain.",
  app: "The profile chooses App only. App only leaves the boot files in place and requests no full erase. It does not promise to preserve settings or user data. A profile requiring an erase is refused.",
  full: "The profile chooses Full. Full requests the app and boot files where available. It may replace boot files and erase settings and user data. A missing boot chain is refused.",
};

function olderFlashPage({ asks, mode, variant = "", answer = () => ({}) } = {}) {
  const port = el({ dataset: { board: SHOWN } }), profile = el({ dataset: { mode } });
  const byId = { "no-build": el({ content: { cloneNode: () => el() } }) };
  for (const id of ["variant-hint", "mode-hint", "flash-log", "flash-status", "flash-progress"]) byId[id] = el();
  byId["port-select"] = el({ value: "COM7", selectedOptions: [port] });
  byId["profile-select"] = el({ value: "ESP32 Marauder", selectedOptions: [profile] });
  byId["variant-select"] = el({ value: variant });
  byId["btn-flash"] = el({ textContent: "Flash", dataset: asks ? { asks: "" } : {} });
  // What the page told the person at the moment each flash left.
  const shown = [];
  const page = world(byId, { "/api/variants?profile=ESP32%20Marauder": { fetched: true, variants: [] },
    "/api/flash": body => { shown.push(byId["mode-hint"].textContent); return answer(body); } });
  page.context.socket = { connected: true, on() {} };
  const html = fs.readFileSync(path.join(STATIC, "..", "templates", "flash.html"), "utf8");
  const opening = '<script nonce="{{ csp_nonce }}">';
  vm.runInContext(html.slice(html.lastIndexOf(opening) + opening.length, html.lastIndexOf("</script>")), page.context);
  const asked = [];
  page.window.confirm = text => { asked.push(text); return true; };
  return { page, byId, port, profile, asked, shown,
    posts: () => page.sent.filter(({ url }) => url === "/api/flash").map(({ body }) => body) };
}

test("a no to the older Flash page sends nothing and leaves the page as it was", async () => {
  const { page, byId, posts } = olderFlashPage({ asks: true, mode: "full" });
  byId["flash-status"].textContent = "Earlier result";
  let asked = 0;
  page.window.confirm = () => { asked += 1; return false; };
  await byId["btn-flash"].fire("click");
  assert.deepEqual(posts(), []);
  assert.equal(asked, 1);
  for (const id of ["btn-flash", "port-select", "profile-select", "variant-select"]) {
    assert.equal(byId[id].disabled, false, id);
  }
  assert.equal(byId["btn-flash"].textContent, "Flash");
  assert.equal(byId["flash-status"].textContent, "Earlier result");
});

for (const mode of ["full", "app"]) for (const variant of ["", "cyd.bin"]) {
  test("a yes flashes what the question named: " + mode + ", " + (variant || "no build"), async () => {
    const { page, byId, port, profile, posts } = olderFlashPage({ asks: true, mode, variant });
    const asked = [];
    // Everything on the page changes while the person reads the question.
    page.window.confirm = text => {
      asked.push(text);
      port.dataset.board = ANOTHER;
      profile.dataset.mode = mode === "app" ? "full" : "app";
      byId["port-select"].value = "COM8";
      byId["profile-select"].value = "Bruce";
      byId["variant-select"].value = "other.bin";
      return true;
    };
    await byId["btn-flash"].fire("click");
    assert.deepEqual(asked, ["Flash ESP32 Marauder to COM7?\n\n" +
      (variant ? "Build: cyd.bin." : "No build chosen.") + "\n\n" + WORDS[mode] +
      "\n\nThis overwrites the device firmware and cannot be undone mid-write.\n\n" +
      "For manual download mode, hold BOOT, tap EN/RST once, then release BOOT when the board connects."]);
    assert.deepEqual(posts(), [{ port: "COM7", profile_id: "ESP32 Marauder", variant, board: SHOWN, mode }]);
  });
}

test("with warnings off the older Flash page asks nothing and still sends the mode", async () => {
  const { byId, asked, posts } = olderFlashPage({ mode: "full" });
  await byId["btn-flash"].fire("click");
  assert.deepEqual(asked, []);
  assert.deepEqual(posts(), [{ port: "COM7", profile_id: "ESP32 Marauder", variant: "", board: SHOWN, mode: "full" }]);
});

test("a profile whose mode is not known is said to choose it, and no mode is sent", async () => {
  const { byId, asked, posts } = olderFlashPage({ asks: true, mode: "" });
  await byId["btn-flash"].fire("click");
  assert.equal(asked.length, 1);
  assert.ok(asked[0].includes("\n\n" + WORDS[""] + "\n\n"));
  assert.deepEqual(posts(), [{ port: "COM7", profile_id: "ESP32 Marauder", variant: "", board: SHOWN }]);
});

test("the older Flash page names the mode of a profile the browser brought back", async () => {
  const { page, byId, profile } = olderFlashPage({ mode: "app" });
  const select = byId["profile-select"];
  // The browser fills the form in again before it shows the page, with no change event.
  for (const mode of ["app", "full"]) {
    profile.dataset.mode = mode;
    await page.onWindow.fire("pageshow");
    assert.equal(byId["mode-hint"].textContent, WORDS[mode]);
  }
  select.value = "";
  await page.onWindow.fire("pageshow");
  assert.equal(byId["mode-hint"].textContent, "");
});

for (const [before, mode] of [["app", "full"], ["full", "app"]]) {
  test("the mode shown is the mode sent when the profile changed unseen to one of " + mode, async () => {
    const { page, byId, profile, asked, shown, posts } = olderFlashPage({ mode: before });
    await page.onWindow.fire("pageshow");
    profile.dataset.mode = mode;
    await byId["btn-flash"].fire("click");
    assert.deepEqual(asked, []);
    assert.deepEqual(shown, [WORDS[mode]]);
    assert.equal(byId["mode-hint"].textContent, WORDS[mode]);
    assert.deepEqual(posts().map(body => body.mode), [mode]);
  });
}

test("the older Flash page asks again for each flash", async () => {
  const ids = ["aaaabbbb", "ccccdddd"];
  const { page, byId, profile, asked, shown, posts } = olderFlashPage({ asks: true, mode: "full",
    answer: body => ({ port: body.port, profile: body.profile_id, flash: ids[posts().length - 1] }) });
  for (const [n, mode] of [[1, "full"], [2, "app"]]) {
    profile.dataset.mode = mode;
    await byId["btn-flash"].fire("click");
    assert.equal(asked.length, n);
    assert.ok(asked.at(-1).includes(WORDS[mode]), asked.at(-1));
    assert.equal(shown.at(-1), WORDS[mode]);
    assert.equal(posts().length, n);
    assert.equal(byId["btn-flash"].disabled, true);
    page.context.onFlashProgress({ port: "COM7", profile: "ESP32 Marauder", flash: ids[n - 1],
      done: true, success: true, wrote: true, verified: true, message: "Flash complete" });
    assert.equal(byId["flash-status"].textContent, "Flash complete");
    assert.equal(byId["btn-flash"].disabled, false);
  }
  assert.deepEqual(posts().map(body => body.mode), ["full", "app"]);
  page.window.confirm = text => { asked.push(text); return false; };
  await byId["btn-flash"].fire("click");
  assert.equal(asked.length, 3);
  assert.equal(posts().length, 2);
});

test("a second press while a flash is starting or running asks and sends nothing", async () => {
  let receipt;
  const { byId, asked, posts } = olderFlashPage({ asks: true, mode: "full",
    answer: () => new Promise(resolve => { receipt = resolve; }) });
  const button = byId["btn-flash"];
  const first = button.fire("click");
  button.fire("click");
  await tick();
  assert.equal(asked.length, 1);
  assert.equal(posts().length, 1);
  receipt({ port: "COM7", profile: "ESP32 Marauder", flash: "aaaabbbb" });
  await first;
  assert.equal(byId["flash-status"].textContent, "Waiting for flash progress…");
  button.fire("click");
  await tick();
  assert.equal(asked.length, 1);
  assert.equal(posts().length, 1);
});

test("the older Flash page names the profile's mode under the profile", async () => {
  const { byId, profile } = olderFlashPage({ mode: "full" });
  const select = byId["profile-select"];
  for (const mode of ["app", "full", ""]) {
    profile.dataset.mode = mode;
    await select.fire("change");
    assert.equal(byId["mode-hint"].textContent, WORDS[mode]);
  }
  select.value = "";
  select.selectedOptions = [el()];
  await select.fire("change");
  assert.equal(byId["mode-hint"].textContent, "");
});

for (const [name, select, shown, mode] of [
  ["the profile's own", { value: "", dataset: { mode: "app" } }, "app, the profile's mode", "app"],
  ["the profile's own, full", { value: "", dataset: { mode: "full" } }, "full, the profile's mode", "full"],
  ["the person's choice", { value: "full", dataset: { mode: "app" } }, "full", "full"],
  ["the person's choice of app", { value: "app", dataset: { mode: "full" } }, "app", "app"],
  ["no mode control", null, "profile mode", undefined],
]) {
  test("the queue names and sends the mode set at Add: " + name, async () => {
    const { page, parts, posts } = queuePage(() => new Promise(() => {}), select);
    const asked = [];
    const other = mode === "app" ? "full" : "app";
    page.window.confirm = text => { asked.push(text); return true; };
    await parts["#fw-queue-add"].fire("click");
    const listed = parts["#fw-queue-jobs"].children.at(-1).children[0].textContent;
    // The person then sets the row to the other mode, for a later job.
    if (select) Object.assign(select, { value: other, dataset: { mode: other } });
    await parts["#fw-queue-run"].fire("click");
    assert.equal(listed, "COM7 · Marauder · " + shown + " · Ready");
    assert.equal(asked.length, 1);
    assert.ok(asked[0].includes("\n\nCOM7 · Marauder · build chosen by profile · " + shown + "\n\n"), asked[0]);
    assert.deepEqual(JSON.parse(JSON.stringify(posts.map(({ body }) => body))), [{ port: "COM7", profile_id: "Marauder", variant: "",
      ...(mode ? { mode } : {}), board: SHOWN }]);
  });
}

for (const [first, second] of [["app", "full"], ["full", "app"]]) for (const chosen of [true, false]) {
  test("each queued flash is sent in its own mode: " + first + " then " + second +
      (chosen ? ", chosen" : ", the profiles' own"), async () => {
    const row = { value: "", dataset: {} };
    const { page, parts, handlers, posts } = queuePage(n => Promise.resolve({ ...ticket, flash: "job" + n }), row);
    let asked;
    page.window.confirm = text => { asked = text; return true; };
    for (const mode of [first, second]) {
      if (chosen) row.value = mode;
      else row.dataset.mode = mode;
      await parts["#fw-queue-add"].fire("click");
    }
    await parts["#fw-queue-run"].fire("click");
    await tick();
    assert.equal(posts.length, 1);
    handlers.flash_progress({ ...ticket, flash: "job1", done: true, success: true, wrote: true });
    await tick();
    const named = [first, second].map(mode => "COM7 · Marauder · build chosen by profile · " + mode +
      (chosen ? "" : ", the profile's mode"));
    assert.ok(asked.includes("\n\n" + named.join("\n") + "\n\n"), asked);
    assert.deepEqual(posts.map(({ body }) => body.mode), [first, second]);
  });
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
