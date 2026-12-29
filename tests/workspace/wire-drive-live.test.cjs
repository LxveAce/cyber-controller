"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

test("Drive checks the board, follows the recorder and opens the saved report", async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_drive_live"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block"});
  const posts = [];
  const errors = [];
  let forwarded = false;
  let dropMonitor = false;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "x-workspace-decision", "x-workspace-confirm",
        "content-type"].includes(key)));
    const message = {path: url.pathname, data: request.postData(), headers, method: request.method()};
    if (forwarded) headers.Forwarded = "for=192.0.2.1";
    if (message.path === "/api/work/invoke") {
      const {id} = JSON.parse(message.data);
      if (id.startsWith("drive.")) posts.push(id);
      if (id === "drive.monitor" && dropMonitor) {
        dropMonitor = false;
        return route.abort();
      }
    }
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, url.pathname);
    await route.fulfill(JSON.parse(line.value));
  });

  async function begin() {
    await page.goto(origin + "/work/capture/drive");
    await page.getByText(/USB-A is ready/).waitFor();
    await page.getByRole("button", {name: /^Start drive/}).click();
    const review = page.locator("dialog[open]");
    assert.match(await review.innerText(), /USB-A/);
    await review.getByText("Confirm", {exact: true}).click();
    const grid = page.getByRole("grid", {name: "Drive sources"});
    await grid.getByText("USB-A", {exact: true}).waitFor();
    assert.match(await grid.innerText(), /Trusted/);
    assert.match(await grid.innerText(), /1\.25/);
    assert.doesNotMatch(await page.locator("#document").innerText(), /fixture|synthetic|private/i);
  }
  await begin();
  const halt = page.getByRole("button", {name: "End drive locally", exact: true});
  const monitors = () => posts.filter(id => id === "drive.monitor").length;
  const before = monitors();
  dropMonitor = true;
  await halt.waitFor({timeout: 5000});
  const warning = page.locator("#document .ws-warning").filter({hasText: "Interrupted. State unknown."});
  await warning.waitFor({timeout: 5000});
  assert.ok(await halt.isEnabled());
  await warning.waitFor({state: "hidden", timeout: 7000});
  assert.ok(monitors() >= before + 2);
  assert.ok(await halt.isHidden());
  await page.getByRole("status").filter({hasText: "0 new observations"}).waitFor({timeout: 5000});
  await page.getByRole("button", {name: "Stop and save", exact: true}).click();
  await page.getByText(/1 saved row/).waitFor();
  await page.getByRole("button", {name: "Open drive report", exact: true}).click();
  await page.getByText(/1 saved row/).waitFor();
  assert.equal(posts.filter(id => id === "drive.begin").length, 2);
  assert.equal(posts.filter(id => id === "drive.finish").length, 1);
  await begin();
  await page.locator("#stop-all").click();
  await page.getByText(/1 saved row/).waitFor();
  assert.equal(posts.filter(id => id === "drive.halt").length, 1);
  await begin();
  forwarded = true;
  await page.getByRole("button", {name: "Refresh drive", exact: true}).click();
  await halt.click({timeout: 5000});
  await page.getByText("Drive stopped.", {exact: true}).waitFor({timeout: 5000});
  assert.ok(await page.getByRole("grid", {name: "Drive sources"}).isHidden());
  // A refused final refresh must not restart the polling loop after a confirmed halt.
  await page.locator("#document .ws-warning").filter({hasText: "Refused."}).waitFor({timeout: 5000});
  await assert.rejects(page.waitForRequest(request =>
    new URL(request.url()).pathname === "/api/work/invoke" &&
    request.postDataJSON().id === "drive.monitor", {timeout: 3000}), {name: "TimeoutError"});
  forwarded = false;
  await begin();
  forwarded = true;
  await page.reload();
  await halt.waitFor({timeout: 5000});
  assert.ok(await page.getByRole("button", {name: /^Start drive/}).isDisabled());
  await halt.click();
  await page.getByText("Drive stopped.", {exact: true}).waitFor({timeout: 5000});
  assert.equal(posts.filter(id => id === "drive.halt").length, 3);
  assert.deepEqual(errors, []);
});

test("with the switch on, Drive names the services and says what an ended drive queued", async t => {
  const {page, tell, invokes, errors} = await require("./panel-page.cjs").open(t, {
    path: "/work/capture/drive", server: "tests.workspace.test_wire_drive_live"});
  assert.equal(await tell("automatic"), true);
  const stop = page.getByRole("button", {name: "Stop, save and upload", exact: true});
  const halt = page.getByRole("button", {name: "End drive locally", exact: true});
  const quiet = {click: () => page.keyboard.press("Shift+F5")};
  const notice = words => page.getByText(words, {exact: true});
  for (const end of [stop, halt, quiet]) {
    await page.reload();
    await page.getByText(/USB-A is ready/).waitFor();
    await page.getByRole("button", {name: /^Start drive/}).click();
    const review = page.locator("dialog[open]");
    await review.getByText(/sends its finished files to WiGLE and Wardrift/).waitFor();
    await review.getByText("Confirm", {exact: true}).click();
    await stop.waitFor();
    assert.ok(await halt.isVisible());
    assert.equal(await page.getByRole("button", {name: "Stop and save", exact: true}).count(), 0);
    await end.click();
    await page.getByText(/1 saved row/).waitFor();
    await page.getByText(/USB-A is ready/).waitFor();
    if (end === stop) {
      await notice("The drive is saved. Its files are still being made ready. They are queued " +
        "when that is done, if uploads are on.").waitFor();
      assert.equal(await tell("queued"), true);
      await page.getByRole("button", {name: "Refresh drive", exact: true}).click();
      await notice("Queued 1 file for WiGLE and Wardrift.").waitFor();
      await page.getByText(/USB-A is ready/).waitFor();
    }
    if (end === quiet) await notice("Saved on this computer. Nothing was queued.").waitFor();
    assert.equal(await notice("Queued 1 file for WiGLE and Wardrift.").count(), end === stop ? 1 : 0);
  }
  const ended = invokes.filter(entry =>
    ["drive.finishUpload", "drive.finish", "drive.halt"].includes(entry.id));
  assert.deepEqual(ended.map(entry => entry.id), ["drive.finishUpload", "drive.halt", "drive.finish"]);
  assert.deepEqual(errors, []);
});

test("the drive monitor updates stored counts during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/capture/drive", read: "drive.monitor",
    act: "drive.acknowledge", request: {record: "trip", occurrence: "warning"},
    ready: /12 stored/, drawn: /13 stored/, delay: 1500,
    reply(id, reviewing) {
      if (id === "drive.monitor") return {kind: "driveStatus", record: "trip", state: "running",
        counts: {stored: reviewing ? 13 : 12, pending: 0, placed: 0, unplaced: 0, dropped: 0},
        position: {usable: false}, sources: [], dropped: 0, rows: [], warnings: []};
    }
  });
});
