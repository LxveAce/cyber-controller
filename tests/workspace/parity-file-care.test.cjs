"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const address = "/work/capture/library";
const invoke = "/api/work/invoke";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_file_care"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exited = once(server, "exit");
  t.after(async () => {
    await browser.close();
    server.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done);
    return JSON.parse(line.value);
  }
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  const errors = [];
  const posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        [address, invoke, "/api/work/query", "/api/work/commands", "/api/work/describe"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["content-type", "x-csrf-token"].includes(key)));
    const message = {method: request.method(), path: path + url.search, headers, data: request.postData()};
    const reply = await send(message);
    if (path === invoke && request.postDataJSON().id !== "library.recordings") {
      assert.ok(headers["x-csrf-token"]);
      posts.push({message, event: JSON.parse(message.data), status: reply.status,
        result: JSON.parse(reply.body).result});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + address);
  page.setDefaultTimeout(10000);
  const panel = page.getByRole("region", {name: "Saved logs and companions"});
  const select = panel.getByRole("combobox");
  const button = name => panel.getByRole("button", {name});
  const status = panel.getByRole("status");
  const dialog = page.getByRole("dialog");
  const last = () => posts.at(-1);

  async function press(name) {
    const control = button(name);
    await control.waitFor();
    assert.ok(await control.isEnabled());
    await control.press("Enter");
  }

  async function list() {
    await press("List saved logs");
    await status.filter({hasText: /Preview the selected recording/}).waitFor();
    assert.equal(last().event.id, "library.careList");
    return last().result.choices;
  }

  async function choose(action, label) {
    const rows = await list();
    const choice = rows.find(row => row.action === "library." + action && row.label.includes(label));
    assert.ok(choice, JSON.stringify(rows));
    await select.selectOption(choice.selection);
    return choice;
  }

  async function preview(name) {
    await press("Preview file changes");
    await button(name).waitFor();
    assert.equal(last().event.id, "library.carePreview");
    assert.equal(last().status, 200);
    assert.equal(last().result.selection, await select.inputValue());
    return last().result;
  }

  async function review(name, cancel = false) {
    await press(name);
    await dialog.waitFor();
    assert.equal(last().status, 428);
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
    assert.match(await dialog.innerText(), /WRITES/);
    if (/Quarantine|Undo/.test(name)) assert.match(await dialog.innerText(), /Remote copies/);
    if (cancel) {
      const before = posts.length;
      await page.keyboard.press("Escape");
      await status.filter({hasText: /Cancelled or refused/}).waitFor();
      assert.equal(posts.length, before);
    }
  }

  async function confirm(text) {
    await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await status.filter({hasText: text}).waitFor();
    assert.equal(last().message.headers["x-workspace-confirm"], "true");
    if (last().status === 200) assert.ok((await status.innerText()).includes(last().result.message));
  }

  return {page, panel, select, status, button, press, choose, preview, review, confirm, send, posts,
    last, errors, list};
}

test("Library controls use reviewed recordings and refuse stale files in the mounted shell", async t => {
  const ui = await mount(t);
  const write = "Write device summary CSV";
  const hold = "Quarantine local log";
  const undo = "Undo quarantine";
  for (const i of [1, 2]) {
    await ui.choose("saveSummary", "Route " + i);
    const plan = await ui.preview(write);
    assert.equal(plan.total, i);
    assert.match(await ui.panel.innerText(), new RegExp(i + " device rows · 2 parts"));
    await ui.panel.locator("summary").press("Enter");
    assert.match(await ui.panel.innerText(), /StrongestRSSI/);
    assert.match(await ui.panel.innerText(), new RegExp("Route " + i));
    if (i === 1) await ui.review(write, true);
    await ui.review(write);
    await ui.confirm(/Saved .* device rows/);
    assert.equal(ui.last().result.proof, plan.proof);
    await ui.choose("quarantineLog", "-" + i + "1.wigle.csv");
    const log = await ui.preview(hold);
    assert.match(await ui.status.innerText(), /Upload receipts/);
    if (i === 1) await ui.review(hold, true);
    await ui.review(hold);
    await ui.confirm(/Quarantined/);
    await ui.choose("restoreLog", log.filename);
    const restoring = await ui.preview(undo);
    assert.equal(restoring.receipt, log.receipt);
    if (i === 1) await ui.review(undo, true);
    await ui.review(undo);
    await ui.confirm(/Restored/);
  }

  await ui.choose("quarantineLog", "-21.wigle.csv");
  const log = await ui.preview(hold);
  await ui.review(hold);
  await ui.confirm(/Quarantined/);
  await ui.choose("restoreLog", log.filename);
  await ui.preview(undo);
  await ui.review(undo);
  await ui.send({occupy: 1});
  await ui.confirm(/Cancelled or refused/);
  assert.equal(ui.last().status, 409);

  await ui.choose("quarantineLog", "-11.wigle.csv");
  await ui.preview(hold);
  await ui.review(hold);
  await ui.send({change: 0});
  await ui.confirm(/Cancelled or refused/);
  assert.equal(ui.last().status, 409);
  await ui.choose("saveSummary", "Route 1");
  assert.equal(await ui.button(hold).count(), 0);
  await ui.press("Preview file changes");
  await ui.status.filter({hasText: /Cancelled or refused/}).waitFor();
  assert.equal(ui.last().status, 409);
  assert.equal(await ui.button(write).count(), 0);
  const read = ui.posts.find(post => post.event.id === "library.careList");
  const stale = {...read.event, revision: read.event.revision + 1};
  assert.equal((await ui.send({...read.message, data: JSON.stringify(stale)})).status, 409);
  assert.deepEqual(ui.errors, []);
});

test("Journal copies show conflicts, keep completed companions and recover only missing files", async t => {
  const ui = await mount(t);
  const recover = "Save missing companions";
  const upload = ui.panel.getByLabel("Journal and completed companions");
  for (const i of [1, 2]) {
    const {name, text} = await ui.send({journal: i});
    const journal = {name, mimeType: "application/octet-stream", buffer: Buffer.from(text)};
    const csv = {name: name.slice(1).replace(".json.part", ".csv"), mimeType: "text/csv",
      buffer: Buffer.from("finished")};
    await upload.setInputFiles([journal, journal]);
    await ui.status.filter({hasText: /Ready to preview/}).waitFor();
    await ui.press("Preview file changes");
    await ui.panel.getByText(/Resolve conflicting names/).waitFor();
    assert.ok(ui.last().result.conflicts.length);
    assert.equal(await ui.button(recover).count(), 0);

    await upload.setInputFiles(i === 1 ? [journal, csv] : [journal]);
    await ui.status.filter({hasText: /Ready to preview/}).waitFor();
    const plan = await ui.preview(recover);
    assert.equal(plan.missing.length, i);
    if (i === 1) assert.ok((await ui.panel.innerText()).includes("Keep · " + csv.name));
    await ui.review(recover, true);
    await ui.review(recover);
    await ui.confirm(/Saved .* missing companions/);
    assert.equal(ui.last().result.proof, plan.proof);
    await ui.page.reload();
    await upload.waitFor();
    await upload.setInputFiles(i === 1 ? [journal, csv] : [journal]);
    await ui.status.filter({hasText: /Ready to preview/}).waitFor();
    await ui.press("Preview file changes");
    await ui.panel.getByText(/No missing companions/).waitFor();
    assert.equal(await ui.button(recover).count(), 0);
    assert.deepEqual(ui.last().result.missing, []);
  }
  await ui.page.evaluate(() => window.workspace.destroy());
  assert.equal(await ui.panel.count(), 0);
  assert.deepEqual(ui.errors, []);
});
