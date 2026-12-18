"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Aircraft captures in the signed-in workspace", async t => {
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_aircraft_captures"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const closed = once(app, "close");
  t.after(async () => {
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const browser = await chromium.launch({channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.setDefaultTimeout(6000);
  const origin = "https://workspace.invalid";
  const home = "/work/scan/aircraft";
  const errors = [], calls = [];
  let change = "", stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: host, pathname: path} = new URL(request.url());
    const invoke = path === "/api/work/invoke";
    if (host !== origin || (!invoke && path !== home && path !== "/api/work/commands" &&
        !path.startsWith("/work/assets/"))) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const message = {path, method: request.method(), headers};
    if (invoke) {
      message.json = request.postDataJSON();
      message.change = change;
      change = "";
      if (stale) {
        const data = message.json.request;
        if (data.order) message.json.revision = -1;
        else data[Object.keys(data)[0]] = "0".repeat(64);
        stale = false;
      }
    }
    app.stdin.write(JSON.stringify(message) + "\n");
    const response = await lines.next();
    assert.ok(!response.done);
    const reply = JSON.parse(response.value);
    if (invoke) calls.push({...message.json, status: reply.status, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });

  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Aircraft captures", exact: true});
  const dialog = page.getByRole("dialog");
  const select = panel.getByRole("combobox", {name: "Local capture", exact: true});
  const order = panel.getByRole("combobox", {name: "Recording time", exact: true});
  const button = name => panel.getByRole("button", {name, exact: true});
  const press = name => button(name).and(page.locator(":enabled")).press("Enter");
  const see = text => panel.getByRole("status").filter({hasText: text}).waitFor();
  const last = () => calls.at(-1);
  const refresh = "Refresh captures";
  const record = "Record aircraft · WRITES";
  const finish = "Finish aircraft capture";
  const recover = "Recover capture · WRITES";
  const remove = "Remove capture · ERASES";
  const undo = "Undo capture removal · WRITES";

  async function read(input = "") {
    change = input;
    await press(refresh);
    await see(/local captures/);
    assert.equal(last().status, 200);
    return last().result;
  }

  async function pick(item) {
    await select.selectOption(item.key);
    const text = await panel.locator("dl").innerText();
    for (const file of item.files) {
      assert.ok(text.includes(file.name));
      assert.ok(text.includes(file.bytes + " bytes"));
    }
  }

  async function refuse(name) {
    stale = true;
    await press(name);
    await see(/refused/);
    assert.equal(last().status, 409);
  }

  async function review(name, files = []) {
    await press(name);
    await dialog.waitFor();
    assert.equal(last().status, 428);
    assert.equal(await dialog.getByText("Cancel", {exact: true}).evaluate(e => e === document.activeElement), true);
    for (const file of files) assert.ok((await dialog.innerText()).includes(file.name));
  }

  async function confirm(text) {
    await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await see(text);
    assert.equal(last().status, 200);
    return last().result;
  }

  async function cancel() {
    await page.keyboard.press("Escape");
    await see(/Cancelled/);
    assert.equal(last().status, 428);
  }

  await t.test("offline recording times, file sizes and interrupted tails", async () => {
    await refuse(refresh);
    const data = await read();
    assert.equal(data.input.viewer, false);
    assert.equal(data.items.length, 4);
    assert.equal(await button(record).isDisabled(), true);
    assert.match(await select.locator("option").first().innerText(), /2025-01-02/);
    await order.selectOption("oldest");
    await see(/local captures/);
    assert.equal(last().request.order, "oldest");
    assert.match(await select.locator("option").first().innerText(), /2025-01-01/);
    for (const item of data.items.filter(i => i.state === "interrupted")) {
      await pick(item);
      await refuse(recover);
      await review(recover, item.files);
      await cancel();
      await review(recover, item.files);
      const saved = await confirm(/Recovered complete/);
      assert.equal(saved.recovered.length, 2);
      for (const lost of [4, 5]) assert.ok((await panel.innerText()).includes("1 surviving row · " + lost + " tail bytes"));
    }
    assert.equal(last().result.items.filter(item => item.state === "saved").length, 4);
  });

  await t.test("review covers both files, cancellation preserves them and undo restores them", async () => {
    const items = last().result.items;
    for (const item of [items[0], items.at(-1)]) {
      await pick(item);
      await refuse(remove);
      await review(remove, item.files);
      await cancel();
      assert.equal((await read()).items.filter(i => i.state === "saved").length, 4);
      await review(remove, item.files);
      const moved = await confirm(/Moved to Removed/);
      const hidden = moved.items.find(i => i.state === "removed");
      assert.deepEqual(hidden.files, item.files);
      await pick(hidden);
      await refuse(undo);
      await review(undo, hidden.files);
      await cancel();
      await review(undo, hidden.files);
      const restored = await confirm(/Capture restored/);
      assert.equal(restored.items.filter(i => i.state === "saved").length, 4);
      assert.ok(restored.items.some(i => JSON.stringify(i.files) === JSON.stringify(item.files)));
    }
  });

  async function begin() {
    await refuse(record);
    await review(record);
    await cancel();
    await review(record);
    return (await confirm(/Recording started/)).progress;
  }

  async function end() {
    await refuse(finish);
    await press(finish);
    await see(/Capture stopped/);
    assert.equal(last().result.progress.active, false);
  }

  await t.test("file input reports unavailable raw frames and saves only a track", async () => {
    await read("file");
    assert.match(await panel.innerText(), /raw frames unsupported/);
    const take = await begin();
    assert.deepEqual(take.retained, {points: 1, frames: 0});
    await end();
    assert.deepEqual(last().result.items[0].files.map(f => f.type), ["track"]);
    await read("off");
  });

  await t.test("retained and live counts, corrected times, viewer close and low space", async () => {
    await read("listen");
    await begin();
    await read("live");
    assert.match(await panel.innerText(), /Retained 1 position, 3 frames · New 1 position, 1 frame/);
    await read("correct");
    assert.match(await panel.innerText(), /GPS corrected \+90 s/);
    const closed = await read("close");
    assert.equal(closed.input.drive, true);
    assert.match(await panel.innerText(), /Viewer closed/);
    await begin();
    await end();
    assert.equal(last().result.input.drive, true);
    assert.equal(last().result.input.viewer, false);
    await begin();
    const stopped = await read("low");
    assert.equal(stopped.progress.active, false);
    assert.match(await panel.innerText(), /Less than 16 MiB free/);
    assert.equal(stopped.items[0].files.length, 2);
    await read("close");
    change = "stale";
    await press(refresh);
    await see(/refused/);
    assert.equal(last().status, 409);
  });

  for (const id of ["captureList", "recordTrack", "finishTrack", "salvageTrack", "removeTrack", "restoreTrack"]) {
    const actions = calls.filter(call => call.id === "aircraft." + id);
    const inputs = actions.filter(call => call.status === 200).map(call => JSON.stringify(call.request));
    assert.ok(new Set(inputs).size >= 2, id);
    assert.ok(actions.some(call => call.status === 409), id);
  }
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  assert.deepEqual(errors, []);
});
