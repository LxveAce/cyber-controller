"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const path = "../../src/ui/web/workspace/";

test("Scan / Wi-Fi has a page and separate controls for saving, reading and stopping", () => {
  const manifest = require(path + "pages/scan/wifi.json");
  const routes = require(path + "kit/routes.json");
  assert.equal(require(path + "kit/routes.js").createRouter(routes)
    .resolve("/work/scan/wifi").slug, manifest.slug);
  const commands = Object.fromEntries(manifest.commands.map(c => [c.id, c]));
  assert.deepEqual(commands["wifi.start"].dangerClass, ["WRITES"]);
  assert.equal(commands["wifi.start"].confirmation, "required");
  assert.deepEqual(commands["wifi.stop"].dangerClass, ["STOP"]);
  assert.deepEqual(commands["wifi.refresh"].dangerClass, ["READ"]);
  assert.ok(manifest.commands.every(c => !c.prerequisites.some(p => p.capability === "fixture")));
});

test("a saved survey and a new survey stay separate in the shell", async t => {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    return t.skip("Playwright unavailable");
  }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.wifi_shell"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1120, height: 800}});
  page.setDefaultTimeout(10000);
  page.setDefaultNavigationTimeout(60000);
  const origin = "https://workspace.invalid";
  const calls = [];
  const errors = [];
  let dropNextRead = false;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/scan/wifi", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = request.postData();
    child.stdin.write(JSON.stringify({path, headers: request.headers(), body}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask client closed");
    const response = JSON.parse(line.value);
    if (path === "/api/work/invoke" && JSON.parse(body).id.startsWith("wifi.")) {
      const event = JSON.parse(body);
      calls.push({...event, status: response.status});
      if (dropNextRead && event.id === "wifi.refresh") {
        dropNextRead = false;
        return route.abort();
      }
    }
    await route.fulfill(response);
  });

  await page.goto(origin + "/work/scan/wifi");
  const panel = page.locator(".wifi-survey");
  const grid = panel.getByRole("grid");
  const board = panel.getByLabel("Board", {exact: true});
  const history = panel.getByLabel("Survey", {exact: true});
  const start = panel.getByRole("button", {name: /^Start/});
  const stop = panel.getByRole("button", {name: /^Stop/});
  await grid.getByText("Bench AP", {exact: true}).waitFor();
  const previous = await history.inputValue();
  assert.ok(previous);
  const copy = panel.getByRole("button", {name: "Copy", exact: true});
  const save = panel.getByRole("button", {name: "Export", exact: true});
  assert.ok(await save.isVisible());
  assert.ok(await save.isDisabled());
  await page.evaluate(() => Object.defineProperty(navigator, "clipboard", {
    value: {writeText: async text => { window.copied = text; }}
  }));
  await grid.getByText("Bench AP", {exact: true}).click();
  await copy.click();
  assert.match(await page.evaluate(() => window.copied), /Bench AP/);
  const [download] = await Promise.all([page.waitForEvent("download"), save.click()]);
  const csv = await require("node:fs/promises").readFile(await download.path(), "utf8");
  assert.match(csv, /^Type,SSID,/);
  assert.match(csv, /Access point,Bench AP,/);
  assert.equal(csv.split("\r\n").length, 2);
  assert.equal(await stop.isDisabled(), true);
  assert.equal(await start.isDisabled(), true);
  assert.equal(await start.getAttribute("title"), "Choose a board.");
  assert.match(await grid.textContent(), /COM8/);
  assert.deepEqual({
    missing: await grid.getByText("not recorded", {exact: true}).count(),
    explainsSource: /only when a board reports encryption/i.test(await panel.textContent())
  }, {missing: 1, explainsSource: true});
  assert.equal(calls.every(c => c.id === "wifi.refresh"), true);
  await board.selectOption("COM7");
  const toolbarStart = page.locator('#tools [data-verb="start"]');
  assert.equal(await toolbarStart.getAttribute("aria-disabled"), "false");
  await toolbarStart.click();
  const review = page.getByRole("dialog");
  assert.match(await review.textContent(), /COM7/);
  assert.match(await review.textContent(), /passive Wi-Fi survey on COM7/);
  await review.getByText("Cancel", {exact: true}).click();
  await review.waitFor({state: "hidden"});
  assert.doesNotMatch(await page.locator("#command-announcement").innerText(), /expired/i);
  assert.equal(await history.inputValue(), previous);
  await start.click();
  dropNextRead = true;
  await review.getByText("Confirm", {exact: true}).click();
  await panel.getByText(/Refresh failed/).waitFor();
  assert.equal(await stop.isEnabled(), true);
  assert.notEqual(await history.inputValue(), previous);
  await panel.getByRole("button", {name: "Refresh surveys"}).click();
  await grid.getByText("COM7", {exact: true}).first().waitFor();
  await grid.getByText("Station", {exact: true}).waitFor();
  assert.equal(await grid.getByText("not recorded", {exact: true}).count(), 0);
  assert.match(await panel.locator(".wifi-channels").textContent(), /6\D+1/);
  assert.equal(await stop.textContent(), "Stop survey on COM7");
  assert.match(await panel.locator(".wifi-state").textContent(), /Use Stop survey on COM7/);
  assert.equal(await start.getAttribute("title"), "This board is already scanning.");
  assert.equal(await toolbarStart.getAttribute("aria-disabled"), "true");
  assert.doesNotMatch(await panel.textContent(), /Refresh failed/);
  assert.deepEqual(calls.filter(c => c.id === "wifi.start").map(c => c.status), [428, 428, 200]);
  const current = await history.inputValue();
  assert.notEqual(current, previous);
  assert.equal(await stop.isEnabled(), true);
  await stop.click();
  await panel.locator(".wifi-state").filter({hasText: /done|cancelled/i}).waitFor();
  assert.doesNotMatch(await panel.locator(".wifi-state").textContent(), /Use Stop survey/);
  assert.deepEqual(calls.filter(c => c.id === "wifi.stop").map(c => c.request), [{runId: current}]);
  await history.selectOption(previous);
  await grid.getByText("COM8", {exact: true}).first().waitFor();
  assert.equal(await grid.getByText("not recorded", {exact: true}).count(), 1);
  assert.doesNotMatch(await grid.textContent(), /COM7/);
  assert.doesNotMatch(await panel.textContent(), /fixture|synthetic/i);
  for (const width of [1120, 760, 420]) {
    await page.setViewportSize({width, height: 800});
    assert.deepEqual(await page.evaluate(() => [...document.querySelectorAll(
      "html, main, #document, .wifi-survey, .wifi-controls, .wifi-channels, .wifi-table"
    )].filter(node => node.scrollWidth > node.clientWidth + 1).map(node => node.className)), [],
    "horizontal overflow at " + width);
  }
  assert.deepEqual(errors, []);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});

test("Wi-Fi refreshes the current survey during confirmation", async t => {
  await require("./workspace-route.cjs").pollDuringReview(t, {
    path: "/work/scan/wifi", read: "wifi.refresh",
    act: "wifi.start", request: {port: "COM7"},
    ready: "First reading", drawn: "Next reading", delay: 1500,
    reply(id, reviewing, request) {
      if (id === "wifi.refresh") return {kind: "wifiSurvey", runId: request.runId,
        boards: ["COM7", "COM8"], runs: [{runId: "active", port: "COM8", state: "running"}],
        rows: [], channels: [], warnings: [], message: reviewing ? "Next reading" : "First reading"};
    }
  });
});
