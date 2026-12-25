"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

async function openPage(t, simulated) {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    t.skip("Playwright unavailable.");
    return;
  }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const driver = simulated ? ["tests.workspace.wifi_shell", "ble"] : ["tests.workspace.test_wire_ble_reports"];
  const child = spawn("py", ["-3.12", "-m", ...driver], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1120, height: 780}});
  await page.clock.install({time: new Date("2025-01-01T00:00:00Z")});
  await page.clock.pauseAt(new Date("2025-01-01T00:01:00Z"));
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const errors = [], posts = [];
  let reads = 0;
  const command = id => page.waitForRequest(request =>
    request.url().endsWith("/api/work/invoke") && request.postDataJSON().id === id);
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const {origin: site, pathname: path} = new URL(req.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/scan/ble", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = req.postData();
    if (path === "/api/work/invoke") {
      const event = JSON.parse(body);
      if (event.id.startsWith("ble.")) posts.push(event);
      if (event.id === "ble.liveReports" && ++reads === 3 && !simulated) {
        await command("ble.stopSurvey");
        return route.abort();
      }
    }
    child.stdin.write(JSON.stringify({path, method: req.method(), body, headers: req.headers(),
      sample: reads === 2}) + "\n");
    await route.fulfill(JSON.parse((await lines.next()).value));
  });
  await page.goto(origin + "/work/scan/ble");
  const panel = page.locator(".ble-page");
  return {page, panel, errors, posts, command, get reads() { return reads; }};
}

test("BLE grids copy and export only the selected report or device", async t => {
  const app = await openPage(t, false);
  if (!app) return;
  const {page, panel} = app;
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {
    value: {writeText: async text => { window.copied = text; }}
  }));
  for (const [label, value] of [["BLE devices", "<img src=x>"], ["BLE scan reports", "USB-1"]]) {
    const section = panel.locator('section.cc-grid[aria-label="' + label + '"]');
    const row = section.getByText(value, {exact: true}).first();
    await row.waitFor();
    const save = section.getByRole("button", {name: "Export", exact: true});
    assert.ok(await save.isVisible());
    assert.ok(await save.isDisabled());
    await row.click();
    await section.getByRole("button", {name: "Copy", exact: true}).click();
    assert.ok((await page.evaluate(() => window.copied)).includes(value));
    const [file] = await Promise.all([page.waitForEvent("download"), save.click()]);
    const csv = await require("node:fs/promises").readFile(await file.path(), "utf8");
    assert.equal(csv.split("\r\n").length, 2);
    assert.ok(csv.includes(value));
  }
});

test("BLE palette stop follows the selected survey and refreshes reports", async t => {
  const app = await openPage(t, false);
  if (!app) return;
  const {page, panel, posts} = app;
  await panel.getByLabel("Running survey").selectOption({label: "USB-2"});
  await page.locator(".palette-trigger").click();
  const search = page.locator(".ws-palette input");
  await search.fill("ble.stopSurvey");
  const stopped = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
    r.request().postDataJSON().id === "ble.stopSurvey");
  await search.press("Enter");
  assert.equal((await stopped).status(), 200);
  await panel.getByText(/Stop requested/).waitFor({timeout: 3000});
  await panel.getByText("Bench", {exact: true}).waitFor();
  assert.equal(app.reads, 2);
  assert.deepEqual(posts.filter(event => event.id === "ble.stopSurvey").map(event => event.request),
    [{runId: "20250101-102030-1234"}]);
});

test("BLE reads the analyzer and stops only the selected survey", async t => {
  const app = await openPage(t, false);
  if (!app) return;
  const {page, panel, errors, posts, command} = app;
  const devices = panel.getByRole("grid", {name: "BLE devices"});
  await devices.getByText("<img src=x>", {exact: true}).waitFor();
  assert.equal(await panel.locator("img").count(), 0);
  assert.match(await devices.textContent(), /Vendor/);
  assert.match(await devices.textContent(), /[▁-█]/);
  assert.match(await panel.getByRole("grid", {name: "BLE scan reports"}).textContent(), /USB-1/);
  assert.equal(await panel.getByRole("button", {name: "Start"}).isDisabled(), true);
  assert.match(await panel.textContent(), /Enable disk storage for BLE history in Settings \/ Preferences/);
  assert.doesNotMatch(await panel.textContent(), /fixture|privateword/i);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await panel.getByLabel("Running survey").selectOption({label: "USB-2"});
  await page.clock.fastForward(3000);
  await devices.getByText("Bench", {exact: true}).waitFor();
  assert.equal(app.reads, 2);
  const pending = command("ble.liveReports");
  await page.clock.fastForward(3000);
  await pending;
  await panel.getByRole("button", {name: "Stop"}).click();
  await panel.getByText(/Stop requested/).waitFor();
  await panel.locator("button:enabled").filter({hasText: "Refresh reports"}).waitFor();
  assert.equal(app.reads, 4);
  const stopped = posts.filter(event => event.id === "ble.stopSurvey");
  assert.deepEqual(stopped.map(event => event.request), [{runId: "20250101-102030-1234"}]);
  assert.ok(posts.some(event => event.id === "ble.liveReports"));
  await page.evaluate(() => window.workspace.destroy());
  await page.clock.fastForward(6000);
  assert.equal(app.reads, 4);
  assert.equal(await devices.count(), 0);
  assert.deepEqual(errors, []);
});

test("BLE reviews the chosen board, shows its reports and stops that run", async t => {
  const app = await openPage(t, true);
  if (!app) return;
  const {page, panel, errors, posts} = app;
  const board = panel.getByLabel("Board", {exact: true});
  const start = panel.getByRole("button", {name: /^Start/});
  const stop = panel.getByRole("button", {name: /^Stop/});
  const selected = panel.getByLabel("Running survey");
  await panel.getByText(/scan requests.*names/).waitFor();
  assert.match(await panel.textContent(), /only when a board reports a device address/i);
  assert.equal(await start.isDisabled(), true);
  await board.selectOption("COM8");
  await start.click();
  const review = page.getByRole("dialog");
  await review.waitFor();
  assert.match(await review.textContent(), /TX.*WRITES.*COM8/s);
  await page.clock.fastForward(6000);
  assert.equal(app.reads, 1);
  await review.getByText("Cancel", {exact: true}).click();
  assert.equal(await stop.isDisabled(), true);
  await start.click();
  await review.getByText("Confirm", {exact: true}).click();
  const reports = panel.getByRole("grid", {name: "BLE scan reports"});
  await reports.getByText("Tracker", {exact: true}).waitFor();
  assert.match(await reports.textContent(), /COM8/);
  assert.doesNotMatch(await reports.textContent(), /COM7/);
  assert.equal(await start.isDisabled(), true);
  const runId = await selected.inputValue();
  assert.ok(runId);
  await board.selectOption("COM7");
  assert.equal(await stop.isDisabled(), true);
  await selected.selectOption(runId);
  assert.equal(await board.inputValue(), "COM8");
  assert.equal(await start.isDisabled(), true);
  for (const width of [1120, 760, 420]) {
    await page.setViewportSize({width, height: 800});
    assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll(
      "html, main, #document, .ble-page, .ble-line"
    )].filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className)), [],
    "horizontal overflow at " + width);
  }
  await stop.click();
  await panel.getByText(/Survey done/).waitFor();
  await panel.locator("button:enabled").filter({hasText: /^Start/}).waitFor();
  assert.equal(await stop.isDisabled(), true);
  assert.deepEqual(posts.filter(p => p.id === "ble.startSurvey").map(p => p.request),
    [{port: "COM8"}, {port: "COM8"}, {port: "COM8"}]);
  assert.deepEqual(posts.filter(p => p.id === "ble.stopSurvey").map(p => p.request), [{runId}]);
  assert.deepEqual(errors, []);
});

test("BLE refreshes reports during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/scan/ble", read: "ble.liveReports",
    act: "ble.startSurvey", request: {port: "COM7"},
    ready: "First report", drawn: "Next report", delay: 3000,
    reply(id, reviewing) {
      if (id === "ble.liveReports") return {boards: ["COM7"], running: [], latest: [], devices: [],
        reports: {available: true, observations: [], message: reviewing ? "Next report" : "First report"}};
    }
  });
});
