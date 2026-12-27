"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/devices/inventory";
const calculator = "/work/operate/calculator";
const help = "/work/settings/help";
const check = "inventory.driveCheck";
const start = "inventory.driveStart";
const stop = "inventory.driveStop";

async function shell(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_drive_entry"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  const calls = [];
  const visits = [];
  const errors = [];
  const reads = new Set();
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => {
    if (!error.message.includes("private-marker")) errors.push(error.message);
  });
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  let forwarded = false;
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: site, pathname: path, search} = new URL(req.url());
    const describe = req.method() === "GET" &&
      ["/api/work/describe?page=inventory", "/api/work/describe?page=help"].includes(path + search);
    if (site !== origin || !(describe ||
        path.startsWith("/work/assets/") || [home, calculator, help,
      "/api/work/commands", "/api/work/invoke", "/api/work/query", "/api/work/boards"].includes(path))) {
      return route.abort();
    }
    if (req.isNavigationRequest()) visits.push(path);
    const data = req.postData();
    const event = path === "/api/work/invoke" && JSON.parse(data);
    if (event && ![check, start, stop].includes(event.id)) {
      if (!reads.has(event.id)) errors.push("Unexpected command " + event.id);
      return route.abort();
    }
    const headers = req.headers();
    if (forwarded) headers.Forwarded = "for=192.0.2.1";
    app.stdin.write(JSON.stringify({path: path + search, data, method: req.method(), headers}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, path);
    const reply = JSON.parse(line.value);
    if (describe) assert.equal(reply.status, 200);
    if (path === "/api/work/commands") {
      const body = JSON.parse(reply.body);
      for (const cmd of (body.registry || body).commands) {
        if (cmd.dangerClass.join() === "READ") reads.add(cmd.id);
      }
    }
    if (event) calls.push({...event, status: reply.status, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });
  const panel = page.getByRole("tabpanel", {name: "Drive controls"});
  const button = name => panel.getByRole("button", {name});
  const status = panel.getByRole("status");
  const dialog = page.locator("dialog[open]");
  const board = panel.getByLabel("Drive input");
  async function open() {
    await page.getByRole("tab", {name: "Drive controls"}).press("Enter");
    await status.filter({hasText: /MiB free|Recording /}).waitFor();
  }
  async function confirm(port) {
    await button(/^Start drive/).click();
    await dialog.waitFor();
    assert.match(await dialog.innerText(), /TX.*WRITES[\s\S]*without uploading/);
    assert.ok((await dialog.innerText()).includes(port));
    assert.equal(await page.locator(":focus").innerText(), "Cancel");
    await dialog.getByText("Confirm", {exact: true}).click();
    await status.filter({hasText: "Recording "}).waitFor();
    const {record, board: selected} = calls.at(-1).result;
    assert.equal(selected, port);
    assert.ok(record && (await status.innerText()).includes(record));
    return record;
  }
  await page.goto(origin + home);
  await open();
  return {page, calls, visits, button, board, status, dialog, open, confirm,
    forward(value) { forwarded = value; }};
}

test("Home reviews both inputs, cancels, refuses and stops each recording immediately", async t => {
  const {calls, board, button, status, dialog, confirm, forward} = await shell(t);
  const review = button("Review drive inputs");
  const begin = button(/^Start drive/);
  const halt = button("Stop drive locally");
  assert.equal(await board.inputValue(), "USB-A");
  await begin.click();
  await dialog.getByText("Cancel", {exact: true}).click();
  await status.filter({hasText: "Cancelled"}).waitFor();
  assert.deepEqual(calls.filter(c => c.id === start).map(c => c.status), [428]);
  await halt.click();
  await status.filter({hasText: "No drive is running"}).waitFor();
  assert.equal(calls.at(-1).status, 409);
  forward(true);
  await review.click();
  await status.filter({hasText: "Refused"}).waitFor();
  assert.equal(calls.at(-1).id, check);
  assert.equal(calls.at(-1).status, 403);
  assert.ok(await begin.isDisabled());
  forward(false);
  for (const port of ["USB-B", "USB-A"]) {
    await board.selectOption(port);
    assert.ok(await begin.isDisabled());
    await review.click();
    await status.filter({hasText: port}).waitFor();
    assert.equal(calls.at(-1).request.board, port);
    if (port === "USB-B") {
      forward(true);
      await begin.click();
      await status.filter({hasText: "Refused"}).waitFor();
      assert.equal(calls.at(-1).status, 403);
      forward(false);
      await review.click();
      await status.filter({hasText: port}).waitFor();
    }
    const record = await confirm(port);
    assert.ok(await begin.isDisabled());
    const before = calls.length;
    await halt.click();
    await status.filter({hasText: "Drive stopped locally"}).waitFor();
    assert.ok((await status.innerText()).includes(record));
    assert.equal(calls.length, before + 1);
    assert.equal(calls.at(-1).id, stop);
    assert.equal(calls.at(-1).request.record, record);
    assert.ok(await dialog.isHidden());
  }
});

test("Page errors return Home, preserve the recorder and tabs, and pause repeated launches", async t => {
  const {page, calls, visits, button, status, open, confirm} = await shell(t);
  const record = await confirm("USB-A");
  const history = page.locator("#announcements details").filter({hasText: "Page error history"});
  async function fail(path, promise) {
    await page.goto(origin + path);
    await page.waitForFunction(() => window.workspace && document.body.dataset.component === "mounted");
    if (path === help) await page.getByText(/^Nothing is sent\. The app removes/).waitFor();
    await page.evaluate(reject => {
      setTimeout(() => {
        const error = new Error("private-marker /local/private");
        if (reject) return Promise.reject(error);
        throw error;
      }, 0);
    }, promise);
    await page.waitForURL(origin + home);
    await history.waitFor();
    await open();
    assert.ok((await status.innerText()).includes(record));
  }
  await fail(calculator, false);
  await fail(help, true);
  await fail(calculator, true);
  await history.locator("summary").click();
  assert.match(await history.innerText(), /Reopening paused.*history \(3\)/);
  assert.match(await history.innerText(), /Help · Rejection/);
  assert.match(await history.innerText(), /Calculator · Error/);
  assert.doesNotMatch(await page.evaluate(() => sessionStorage.getItem("workspace.pageErrors")),
    /private-marker|local\/private/);
  const tab = name => page.locator("#tabs").getByRole("tab", {name, exact: true});
  assert.ok(await tab("Help").isVisible());
  await tab("Calculator").click();
  await page.getByText("Repeated page failure. Try again in a minute.").waitFor();
  assert.deepEqual(visits, [home, calculator, home, help, home, calculator, home]);
  assert.equal(calls.filter(c => c.id === start && c.status === 200).length, 1);
  assert.equal(calls.filter(c => c.id === stop).length, 0);
  await button("Stop drive locally").click();
  await status.filter({hasText: "Drive stopped locally"}).waitFor();
  assert.equal(calls.at(-1).request.record, record);
});

test("A failure on Home cancels a pending review without a reload or a start", async t => {
  const {page, visits, calls, dialog, button} = await shell(t);
  await button(/^Start drive/).click();
  await dialog.waitFor();
  await page.evaluate(() => {
    setTimeout(() => { throw new Error("private-marker"); }, 0);
  });
  await page.getByText(/Inventory failed.*Page error history/).waitFor();
  await dialog.waitFor({state: "hidden"});
  await button("Review drive inputs").click();
  await page.getByRole("status").filter({hasText: "MiB free"}).waitFor();
  assert.deepEqual(visits, [home]);
  assert.deepEqual(calls.filter(c => c.id === start).map(c => c.status), [428]);
  assert.equal(calls.at(-1).result.ok, true);
  assert.ok(await page.locator("#stop-all").isEnabled());
});
