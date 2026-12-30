"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const READ = "ble.liveReports", REMOVE = "ble.removeReport", CLEAR = "ble.clearLiveReports";
const NEWEST = {offset: 0, sort: "recent", down: true};

// A test sets step to have the app hear something before its next command, fail to lose the next
// read, dropAtStop to lose it once a stop is sent, and hold to keep its answer until that resolves.
async function openPage(t, simulated, role = "operator") {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const driver = simulated ? ["tests.workspace.wifi_shell", "ble"] : ["tests.workspace.test_wire_ble_reports", role];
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
  const app = {page, errors, posts, reads: 0};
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
      if (event.id === READ) app.reads++;
      if (event.id === READ && app.dropAtStop) {
        app.dropAtStop = false;
        await command("ble.stopSurvey");
        return route.abort();
      }
      if (event.id === READ && app.fail) {
        app.fail = false;
        return route.abort();
      }
    }
    const step = path === "/api/work/invoke" ? app.step : undefined;
    if (step) app.step = undefined;
    child.stdin.write(JSON.stringify({path, method: req.method(), body, headers: req.headers(), step}) + "\n");
    const reply = JSON.parse((await lines.next()).value);
    const held = path === "/api/work/invoke" && JSON.parse(body).id === READ && app.hold;
    if (held) {
      app.hold = undefined;
      await held;
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/scan/ble");
  const panel = page.locator(".ble-page");
  // Until the first read is drawn it could take a step meant for a later one, and the grid
  // takes no key while it loads.
  await panel.locator('[role="grid"][aria-label="BLE devices"][aria-busy="false"]').waitFor();
  return Object.assign(app, {panel, command,
    devices: panel.getByRole("grid", {name: "BLE devices"}),
    reports: panel.getByRole("grid", {name: "BLE scan reports"}),
    button: name => panel.getByRole("button", {name}),
    sent: id => posts.filter(event => event.id === id).map(event => event.request)});
}

test("BLE grids copy and export only the selected report or device", async t => {
  const app = await openPage(t, false);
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
  const {page, panel, posts} = app;
  await panel.getByLabel("Running survey").selectOption({label: "USB-2"});
  app.step = "bench";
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

test("BLE reads the live store and stops only the selected survey", async t => {
  const app = await openPage(t, false);
  const {page, panel, errors, posts, command} = app;
  const devices = panel.getByRole("grid", {name: "BLE devices"});
  await devices.getByText("<img src=x>", {exact: true}).waitFor();
  assert.equal(await panel.locator("img").count(), 0);
  assert.match(await devices.textContent(), /Apple, Inc\./);
  assert.match(await devices.textContent(), /[▁-█]/);
  assert.match(await panel.getByRole("grid", {name: "BLE scan reports"}).textContent(), /USB-1/);
  assert.equal(await panel.getByRole("button", {name: "Start"}).isDisabled(), true);
  assert.match(await panel.textContent(), /Enable disk storage for BLE history in Settings \/ Preferences/);
  assert.doesNotMatch(await panel.textContent(), /fixture|privateword/i);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await panel.getByLabel("Running survey").selectOption({label: "USB-2"});
  app.step = "bench";
  await page.clock.fastForward(3000);
  await devices.getByText("Bench", {exact: true}).waitFor();
  assert.equal(app.reads, 2);
  app.dropAtStop = true;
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
  const none = {rows: [], total: 0, next: null};
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/scan/ble", read: "ble.liveReports",
    act: "ble.startSurvey", request: {port: "COM7"},
    ready: "Scan reports held 0 of 200.", drawn: "Dropped at capacity 7.", delay: 3000,
    reply(id, reviewing) {
      if (id === "ble.liveReports") return {boards: ["COM7"], running: [], latest: [], devices: none,
        reports: none, available: true, now: 0, startReason: "", deviceCounts: null,
        reportCounts: {held: 0, cap: 200, dropped: reviewing ? 7 : 0, removed: 0}};
    }
  });
});

const line = (panel, text) => panel.getByText(text, {exact: true});

test("BLE shows which boards heard a device and what the live lists dropped", async t => {
  const app = await openPage(t, false);
  const {page, panel, devices, reports} = app;
  await line(panel, "Devices held 2 of 4096. Dropped at capacity 0.").waitFor();
  app.step = "boards";
  await app.button("Refresh reports").click();
  await line(panel, "Devices held 3 of 4096. Dropped at capacity 0.").waitFor();
  await line(panel, "Scan reports held 3 of 200. Dropped at capacity 0. Removed 0.").waitFor();
  await line(panel, "For feed losses, see Diagnostics, live store.").waitFor();
  await panel.getByText(/older Hunt page \(\/reform\) keeps its own list/).waitFor();
  const row = devices.getByRole("row").filter({hasText: "02:00:00:00:00:01"});
  const heard = await row.getByRole("gridcell").nth(3).textContent();
  assert.match(heard, /^USB-10 \(reader-2\) signal not given, 0 s ago, heard 1, session 10; USB-9 /);
  assert.equal(heard.split("; ").length, 9);
  assert.match(heard, /; Earlier board entries dropped: 2$/);
  const boards = panel.getByRole("list", {name: "Boards that heard 02:00:00:00:00:01"});
  assert.equal(await boards.count(), 0);
  await devices.getByRole("gridcell").first().focus();
  await page.keyboard.press("ArrowDown");
  await boards.waitFor();
  assert.deepEqual(await boards.getByRole("listitem").allTextContents(), heard.split("; "));
  app.step = "bench";
  await page.clock.fastForward(3000);
  await boards.getByText("USB-1 (reader-1) -61 dBm, 0 s ago, heard 1, session 1", {exact: true}).waitFor();
  const cut = devices.getByRole("row").filter({hasText: "Shelf (label)"});
  assert.match(await cut.textContent(), /not given.*name incomplete/);
  assert.match(await reports.getByRole("row").filter({hasText: "Cut sho"}).textContent(),
    /label incomplete.*not given.*not given/);
  assert.doesNotMatch(await panel.textContent(), /Unknown|privateword|Sta\b/);
  assert.equal(await panel.locator("img").count(), 0);
  for (const width of [1120, 760, 420]) {
    await page.setViewportSize({width, height: 800});
    assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), "overflow at " + width);
  }
  assert.deepEqual(app.errors, []);
});

test("BLE removes one reviewed report and a held reply does not bring it back", async t => {
  const app = await openPage(t, false);
  const {page, panel, reports} = app;
  const rows = reports.getByRole("rowgroup").getByRole("row");
  const drop = app.button(/^Remove report/);
  const review = page.getByRole("dialog");
  await rows.nth(1).waitFor();
  assert.ok(await drop.isDisabled());
  assert.equal(await drop.getAttribute("title"), "Select one scan report.");
  await reports.getByRole("gridcell").first().focus();
  await page.keyboard.press("ArrowDown");
  await drop.click();
  await review.waitFor();
  assert.match(await review.textContent(), /ERASES.*scan report 1:4, heard on USB-1/s);
  await review.getByText("Cancel", {exact: true}).click();
  await line(panel, "Command cancelled.").waitFor();
  // The lists are read again after a cancel, and the timer starts from that answer.
  await panel.locator('[role="grid"][aria-label="BLE devices"][aria-busy="false"]').waitFor();
  assert.equal(await rows.count(), 2);

  let release;
  app.hold = new Promise(resolve => { release = resolve; });
  const polled = app.command(READ);
  await page.clock.fastForward(3000);
  await polled;
  await drop.click();
  await review.getByText("Confirm", {exact: true}).click();
  await line(panel, "Removed 1 scan report.").waitFor();
  await line(panel, "Scan reports held 1 of 200. Dropped at capacity 0. Removed 1.").waitFor();
  release();
  await page.evaluate(() => fetch("/api/work/commands"));
  assert.equal(await rows.count(), 1);
  assert.doesNotMatch(await reports.textContent(), /Device:/);
  assert.ok(await drop.isDisabled());
  assert.deepEqual(app.sent(REMOVE), Array(3).fill({record: "1:4"}));

  await page.locator(".palette-trigger").click();
  const search = page.locator(".ws-palette input");
  await search.fill(CLEAR);
  await search.press("Enter");
  await review.getByText(/including new arrivals/).waitFor();
  app.step = "arrive";
  await review.getByText("Confirm", {exact: true}).click();
  await line(panel, "Scan reports held 0 of 200. Dropped at capacity 0. Removed 0.").waitFor();
  const empty = app.button(/^Clear live reports/);
  assert.equal(await empty.getAttribute("title"), "There are no live scan reports.");
  assert.equal(await app.devices.getByRole("rowgroup").getByRole("row").count(), 2);
  assert.deepEqual(app.errors, []);
});

test("BLE never points a selection at another report", async t => {
  const app = await openPage(t, false);
  const {panel, reports} = app;
  const drop = app.button(/^Remove report/);
  await reports.getByRole("gridcell").first().click();
  await panel.locator("button:enabled").filter({hasText: "Remove report"}).waitFor();
  app.step = "evict";
  await app.button("Refresh reports").click();
  await line(panel, "Scan reports held 1 of 200. Dropped at capacity 0. Removed 1.").waitFor();
  assert.equal(await drop.getAttribute("title"), "Select one scan report.");
  const section = panel.locator('section.cc-grid[aria-label="BLE scan reports"]');
  assert.ok(await section.getByRole("button", {name: "Copy", exact: true}).isDisabled());
  assert.deepEqual(app.sent(REMOVE), []);
});

test("BLE reaches and sorts every device through one reader", async t => {
  const app = await openPage(t, false);
  const {page, panel, devices, reports} = app;
  app.step = "many";
  await app.button("Refresh reports").click();
  await line(panel, "Scan reports held 200 of 200. Dropped at capacity 2. Removed 0.").waitFor();
  await devices.getByText("Dev 257", {exact: true}).waitFor();
  assert.equal(app.reads, 2);

  await devices.getByRole("gridcell").first().focus();
  await page.keyboard.press("End");
  await devices.getByText("Dev 1", {exact: true}).waitFor();
  assert.ok(app.sent(READ).at(-1).offset > 128);
  await reports.getByRole("gridcell").first().focus();
  await page.keyboard.press("End");
  await reports.getByText("Report 300", {exact: true}).waitFor();

  await devices.getByRole("button", {name: "Signal trace"}).click();
  await devices.getByText("-90", {exact: true}).first().waitFor();
  assert.deepEqual(app.sent(READ).at(-1), {offset: 0, sort: "rssi", down: false});
  await page.locator(".palette-trigger").click();
  const search = page.locator(".ws-palette input");
  await search.fill(READ);
  const before = app.reads;
  const drawn = page.waitForResponse(reply => app.reads === before + 2 && reply.url().endsWith("/invoke"));
  await search.press("Enter");
  await drawn;
  assert.deepEqual(app.sent(READ).slice(before), Array(2).fill({offset: 0, sort: "rssi", down: false}));

  await devices.getByRole("button", {name: "Address"}).click();
  await devices.getByText("02:00:00:00:00:01", {exact: true}).waitFor();
  await devices.getByRole("gridcell").first().focus();
  await page.keyboard.press("End");
  await devices.getByText("Dev 257", {exact: true}).waitFor();
  app.step = "shrink";
  await app.button("Refresh reports").click();
  await line(panel, "Devices held 140 of 4096. Dropped at capacity 0.").waitFor();
  await devices.getByText("Dev 140", {exact: true}).waitFor();
  assert.deepEqual(app.errors, []);
});

test("BLE says a refresh failed, recovers, and tells a missing store from an empty one", async t => {
  const app = await openPage(t, false);
  const {page, panel, devices} = app;
  const rows = devices.getByRole("rowgroup").getByRole("row");
  await rows.first().waitFor();
  app.fail = true;
  await page.clock.fastForward(3000);
  await panel.getByText(/^Refresh failed/).waitFor();
  assert.equal(await rows.count(), 0);
  assert.ok(await app.button(/^Clear live reports/).isDisabled());
  assert.ok(await panel.getByLabel("Running survey").isEnabled());
  await app.button("Refresh reports").click();
  await rows.first().waitFor();
  assert.equal(await panel.getByText(/^Refresh failed/).count(), 0);
  app.step = "away";
  await page.clock.fastForward(3000);
  await line(panel, "Live Bluetooth reports are unavailable.").waitFor();
  assert.equal(await rows.count(), 0);
  assert.equal(await panel.getByText(/held \d/).count(), 0);
  assert.ok(await panel.getByLabel("Running survey").isEnabled());
  assert.deepEqual(app.errors, []);
});

test("BLE lets a viewer read the lists and offers no erasure", async t => {
  const app = await openPage(t, false, "viewer");
  await app.reports.getByRole("gridcell").first().click();
  for (const name of [/^Remove report/, /^Clear live reports/]) {
    assert.ok(await app.button(name).isDisabled());
    assert.equal(await app.button(name).getAttribute("title"), "Command unavailable.");
  }
  assert.deepEqual(app.sent(READ), [NEWEST]);
  assert.deepEqual(app.errors, []);
});
