"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Drive shows charge, reviews both policies and refuses a changed power source", async t => {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_battery_guard"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  const errors = [];
  const writes = [];
  const health = {battery_percent: 3, charging: false};
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-workspace-refresh", "x-csrf-token", "x-workspace-decision",
        "x-workspace-confirm", "content-type"].includes(key)));
    const message = {path: url.pathname, method: request.method(), data: request.postData(),
      headers, health};
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done);
    const reply = JSON.parse(line.value);
    if (headers["x-workspace-decision"] && request.postDataJSON().id === "drive.protect") {
      writes.push(reply.status);
    }
    await route.fulfill(reply);
  });

  const panel = page.getByRole("region", {name: "Battery protection"});
  const text = value => panel.getByText(value).first().waitFor();
  const check = panel.getByRole("button", {name: "Preview power policy"});
  const apply = panel.getByRole("button", {name: /Apply power policy/});
  const dialog = page.locator("dialog[open]");
  const confirm = dialog.getByText("Confirm", {exact: true});
  const start = page.getByRole("button", {name: /^Start drive/});
  await page.goto(origin + "/work/capture/drive");
  await text(/3%.*Not charging/);
  await text(/Start drive blocked/);
  assert.ok(await start.isDisabled());
  health.charging = true;
  await check.press("Enter");
  await text(/3%.*Charging/);
  await page.getByRole("button", {name: "Check drive inputs"}).click();
  await page.getByText(/USB-A is ready/).waitFor();
  await start.press("Enter");
  await confirm.click();
  await page.getByRole("grid", {name: "Drive sources"}).waitFor();

  health.charging = false;
  await page.reload();
  await text(/3%.*Not charging/);
  const platform = panel.getByLabel("Platform");
  const policy = panel.getByLabel("Critical charge");
  const computer = (await panel.innerText()).match(/This computer runs (\w+)/)[1];
  const other = computer === "Linux" ? "Windows" : "Linux";
  const policyPreview = (name, action) => panel.locator("p").filter({
    hasText: new RegExp("^" + name + " · " + action)
  }).waitFor();
  await platform.selectOption(other);
  await text(/Preview only/);
  assert.ok(await apply.isDisabled());
  await policy.selectOption("stop");
  await policyPreview(other, "Save and stop");
  await platform.selectOption("host");
  await policyPreview(computer, "Checkpoint and continue");
  assert.ok(await apply.isEnabled());
  await apply.press("Enter");
  await dialog.waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  await text(/cancelled/i);
  assert.deepEqual(writes, []);
  await apply.press("Space");
  await confirm.click();
  await text(/Checkpoint saved.*recording continues/i);
  await text(/Last successful checkpoint.*1 row/);

  await policy.selectOption("stop");
  await policyPreview(computer, "Save and stop");
  await apply.click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /Save and stop/);
  health.charging = true;
  await confirm.click();
  await text(/changed/i);
  assert.deepEqual(writes, [200, 409]);
  await check.click();
  await text(/3%.*Charging/);
  assert.ok(await apply.isDisabled());
  await text(/Last successful checkpoint.*1 row/);
  health.charging = false;
  health.battery_percent = 2;
  await check.click();
  await text(/2%.*Not charging/);
  await apply.click();
  await confirm.click();
  await text(/Recording saved and stopped/);
  assert.deepEqual(writes, [200, 409, 200]);
  assert.deepEqual(errors, []);
});

test("a drive check updates battery power during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/capture/drive", read: "drive.power",
    act: "drive.begin", request: {board: "USB-A", check: "ready"},
    ready: /80%/, drawn: /74%/, delay: 1,
    start: {kind: "driveCheck", boards: ["USB-A"], board: "USB-A", reason: "Ready"},
    reply(id, reviewing) {
      if (id === "drive.monitor") return {kind: "driveStatus", record: "", saved: []};
      if (id === "drive.preflight") return {kind: "driveCheck", boards: [], reason: "Ready"};
      if (id === "drive.power") return {kind: "powerReview", host: "Linux",
        percent: reviewing ? 74 : 80, charging: "Not charging"};
    }
  });
});
