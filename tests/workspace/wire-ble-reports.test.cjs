"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

test("BLE reads the analyzer and stops only the selected survey", async t => {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    return t.skip("Playwright unavailable.");
  }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_ble_reports"], {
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
  const errors = [], posts = [];
  let reads = 0;
  const command = id => page.waitForRequest(request =>
    request.url().endsWith("/api/work/invoke") && request.postDataJSON().id === id);
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  await page.route("**/*", async route => {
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
      if (event.id === "ble.liveReports" && ++reads === 3) {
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
  const devices = panel.getByRole("grid", {name: "BLE devices"});
  await devices.getByText("<img src=x>", {exact: true}).waitFor();
  assert.equal(await panel.locator("img").count(), 0);
  assert.match(await devices.textContent(), /Vendor/);
  assert.match(await devices.textContent(), /[▁-█]/);
  assert.match(await panel.getByRole("grid", {name: "BLE scan reports"}).textContent(), /USB-1/);
  assert.equal(await panel.getByRole("button", {name: "Start"}).isDisabled(), true);
  assert.doesNotMatch(await panel.textContent(), /fixture|privateword/i);
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await panel.getByLabel("Running survey").selectOption({label: "USB-2"});
  await page.clock.fastForward(3000);
  await devices.getByText("Bench", {exact: true}).waitFor();
  assert.equal(reads, 2);
  const pending = command("ble.liveReports");
  await page.clock.fastForward(3000);
  await pending;
  await panel.getByRole("button", {name: "Stop"}).click();
  await panel.getByText(/Stop requested/).waitFor();
  await panel.locator("button:enabled").filter({hasText: "Refresh reports"}).waitFor();
  assert.equal(reads, 4);
  const stopped = posts.filter(event => event.id === "ble.stopSurvey");
  assert.deepEqual(stopped.map(event => event.request), [{runId: "20250101-102030-1234"}]);
  assert.ok(posts.some(event => event.id === "ble.liveReports"));
  await page.evaluate(() => window.workspace.destroy());
  await page.clock.fastForward(6000);
  assert.equal(reads, 4);
  assert.equal(await devices.count(), 0);
  assert.deepEqual(errors, []);
});
