"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

async function workspace(t, conflicts = false) {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_drive_live"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  const replies = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  const errors = [];
  const commands = [];
  page.on("pageerror", e => errors.push(e.message));
  t.after(async () => {
    await page.close();
    server.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  async function send(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await replies.next();
    assert.ok(!line.done, message.path);
    return JSON.parse(line.value);
  }
  const origin = "https://workspace.invalid";
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "x-workspace-decision", "x-workspace-confirm",
        "content-type"].includes(key)));
    const reply = await send({path: url.pathname, method: request.method(),
      data: request.postData(), headers});
    if (url.pathname === "/api/work/invoke") {
      const {id, request: inputs} = request.postDataJSON();
      commands.push({id, inputs, status: reply.status});
    }
    await route.fulfill(reply);
  });
  await page.addInitScript(() => {
    window.tones = [];
    window.AudioContext = class {
      state = "running";
      currentTime = 0;
      destination = {};
      async resume() {}
      async close() {}
      createGain() { return {gain: {}, connect() {}}; }
      createOscillator() {
        return {frequency: {}, connect() {}, start() { window.tones.push(this.frequency.value); },
          stop() {}};
      }
    };
  });
  if (conflicts) await send({step: "conflicts"});
  await page.goto(origin + "/work/capture/drive");
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Recent observations", exact: true})});
  const start = page.getByRole("button", {name: /^Start drive/});
  const dialog = page.locator("dialog[open]");
  if (conflicts) return {page, panel, send, start, dialog, commands};
  await panel.getByText(/Board feed free/).waitFor();
  await start.press("Enter");
  await dialog.waitFor();
  await page.keyboard.press("Escape");
  await page.locator("dialog").filter({hasText: "Start drive"}).waitFor({state: "detached"});
  await start.and(page.locator(":enabled")).waitFor();
  assert.deepEqual(commands.filter(c => c.id === "drive.begin").map(c => c.status), [428]);
  await start.press("Space");
  await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  await panel.getByText(/Waiting for a receiver/).waitFor();
  const button = name => panel.getByRole("button", {name, exact: true});
  const select = name => panel.getByRole("combobox", {name, exact: true});
  async function step(value, visible) {
    await send({step: value});
    await page.getByRole("button", {name: "Refresh drive", exact: true}).press("Enter");
    await panel.getByText(visible).first().waitFor();
  }
  return {page, panel, commands, step, button, select, send};
}

test("Keyboard replay keeps both clocks, separates faults and filters only the display", async t => {
  const {page, panel, commands, step, button, select} = await workspace(t);
  const history = panel.getByRole("list", {name: "Recent entries"});
  const totals = panel.locator("strong");
  await step("receiver", /Waiting for a usable fix/);
  await step("fix", /1 placed/);
  assert.match(await panel.innerText(), /2026-01-01T00:00:00/);
  assert.match(await panel.innerText(), /Receipt UTC/);
  assert.match(await panel.innerText(), /Quality 3d/);
  await select("Storage sound").press("ArrowDown");
  await panel.getByText(/Storage sound Low/).waitFor();
  await select("Storage sound").press("End");
  await panel.getByText(/Storage sound High/).waitFor();
  await select("Position sound").press("ArrowDown");
  await panel.getByText(/Position sound Low/).waitFor();
  await select("Position sound").press("End");
  await panel.getByText(/Position sound High/).waitFor();
  await select("Storage sound").press("Home");
  await panel.getByText(/Storage sound Silent/).waitFor();
  await step("loss", /1 unplaced/);
  await panel.getByText(/USB-A.*1 skipped/).waitFor();
  assert.match(await panel.innerText(), /Time estimate only/);
  const faults = panel.locator("fieldset .ws-warning");
  const storage = faults.filter({hasText: /Less than 128 MiB/});
  const position = faults.filter({hasText: /Position lost/});
  await storage.waitFor();
  await position.waitFor();
  const tones = () => page.evaluate(() => window.tones);
  assert.deepEqual(await tones(), [880]);
  for (const cue of ["storage", "position"]) {
    await button("Preview " + cue + " silently").press("Enter");
    await panel.getByText(new RegExp("Silent preview.*" + cue)).waitFor();
    assert.ok(await storage.isVisible() && await position.isVisible());
  }
  await select("Position sound").press("Home");
  await panel.getByText(/Position sound Silent/).waitFor();
  assert.ok(await position.isVisible());
  assert.deepEqual(await tones(), [880]);
  await select("Radio family").press("ArrowDown");
  await totals.filter({hasText: /^Wi-Fi.*1 shown.*2 total/}).waitFor();
  assert.match(await history.innerText(), /Wi-Fi.*placed/);
  assert.doesNotMatch(await history.innerText(), /BLE/);
  await select("Radio family").press("ArrowDown");
  await totals.filter({hasText: /^BLE.*1 shown.*2 total/}).waitFor();
  assert.match(await history.innerText(), /BLE.*unplaced/);
  assert.match(await history.innerText(), /Estimated UTC 2026-01-01T00:00:25/);
  assert.doesNotMatch(await history.innerText(), /Wi-Fi/);
  await step("recover", /2 placed/);
  assert.ok(await storage.isHidden() && await position.isHidden());
  await panel.getByText(/Position restored/).first().waitFor();
  await panel.getByText(/Storage cleared/).first().waitFor();
  assert.match(await panel.innerText(), /BLE.*1 shown.*3 total/);
  assert.match(await panel.innerText(), /Elapsed.*s/);
  await select("Radio family").press("Home");
  await totals.filter({hasText: /^All.*3 shown.*3 total/}).waitFor();
  assert.equal(await history.getByRole("listitem").count(), 3);
  await select("Storage sound").press("ArrowDown");
  await panel.getByText(/Storage sound Low/).waitFor();
  await step("low", /Fix eligible/);
  await storage.waitFor();
  assert.deepEqual(await tones(), [880, 440]);
  await page.getByRole("button", {name: "Stop and save", exact: true}).press("Enter");
  await page.getByText(/3 saved rows/).waitFor();
  assert.equal(commands.filter(c => c.id === "drive.begin" && c.status === 200).length, 1);
  for (const field of ["storage", "position", "preview", "family"]) {
    const values = commands.filter(c => c.id === "drive.recent" && c.status === 200)
      .map(c => c.inputs[field]);
    assert.ok(new Set(values).size >= 3, field);
  }
});

test("Reopening a busy Drive shows live eviction and refuses a stale selection", async t => {
  const {page, step, send, select, panel, commands} = await workspace(t);
  await page.reload();
  await panel.getByText(/Waiting for a receiver/).waitFor();
  await step("overflow", /3 evicted from live history/);
  assert.match(await panel.innerText(), /24 shown.*2003 total/);
  assert.match(await panel.innerText(), /2003 unplaced.*0 recorder drops/);
  assert.equal(await panel.getByRole("listitem").count(), 24);
  assert.equal(commands.filter(c => c.id === "drive.begin" && c.status === 200).length, 1);
  await send({step: "end"});
  await select("Radio family").press("ArrowDown");
  await panel.getByText(/View refused/).waitFor();
  assert.ok(commands.some(c => c.id === "drive.recent" && c.status === 409));
  assert.equal(await panel.getByRole("listitem").count(), 0);
});

test("Drive shows simultaneous blockers and checks both inputs after rollback", async t => {
  const {page, panel, send, start, dialog, commands} = await workspace(t, true);
  await panel.getByText(/Board feed busy/).waitFor();
  for (const issue of ["32 MiB", "Battery", "already running", "Connect"]) {
    assert.ok((await panel.innerText()).includes(issue), issue);
  }
  assert.ok(await start.isDisabled());
  await send({step: "available"});
  await page.getByRole("button", {name: "Check drive inputs", exact: true}).press("Enter");
  await panel.getByText(/Board feed free.*Alert watcher free/).waitFor();
  await start.press("Enter");
  await dialog.waitFor();
  await send({step: "reserve"});
  await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  await page.locator("#command-announcement").filter({hasText: /could not start/}).waitFor();
  await panel.getByRole("button", {name: "Review recent observations"}).press("Enter");
  await panel.getByText(/Board feed free.*Alert watcher busy/).waitFor();
  assert.deepEqual(commands.filter(c => c.id === "drive.begin").map(c => c.status), [428, 409]);
});
