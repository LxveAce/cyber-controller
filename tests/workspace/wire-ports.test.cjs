"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {bindings} = require("../../src/ui/web/workspace/handlers/wire_ports.json");

const portCommands = new Set(bindings.map(binding => binding.id));

async function inventoryPage(t, scenario) {
  let browser;
  try {
    const {chromium} = require("playwright-core");
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (error.code === "MODULE_NOT_FOUND" || /distribution .*not found|executable doesn't exist|ENOENT/i.test(error.message)) {
      return t.skip("The headless browser is unavailable.");
    }
    throw error;
  }
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_ports", scenario], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const closed = once(app, "close");
  t.after(async () => {
    app.stdin.end();
    await browser.close();
    assert.deepEqual(await closed, [0, null]);
  });
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(8000);
  const origin = "https://workspace.invalid";
  const errors = [], posts = [];
  let release, stopped = false;
  const held = new Promise(resolve => { release = resolve; });
  let completed;
  const serverDone = new Promise(resolve => { completed = resolve; });
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site === origin && path === "/api/broadcast/intent") {
      assert.equal(request.postDataJSON().verb, "stop_all");
      stopped = true;
      return route.fulfill({json: {boards: []}});
    }
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/devices/inventory", "/api/work/commands", "/api/work/invoke", "/api/work/query",
          "/api/work/boards"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = request.postData();
    if (path === "/api/work/invoke" && body) {
      const event = JSON.parse(body);
      if (portCommands.has(event.id)) posts.push(event);
    }
    app.stdin.write(JSON.stringify({path, body, headers: request.headers()}) + "\n");
    const reply = await replies.next();
    assert.ok(!reply.done);
    const response = JSON.parse(reply.value);
    if (path === "/api/work/invoke" && response.status === 200) {
      const id = JSON.parse(body).id;
      if (id === "inventory.connectPort" && scenario === "lost") return route.abort();
      if (id === "inventory.connectPort" && ["stop", "newer"].includes(scenario)) {
        completed();
        await held;
      }
      if (id === "inventory.disconnectPort" && scenario !== "owners") return route.abort();
    }
    return route.fulfill(response);
  });

  await page.goto(origin + "/work/devices/inventory");
  const inventory = page.getByRole("grid", {name: "Inventory", exact: true});
  await inventory.getByRole("gridcell", {name: "COM9", exact: true}).waitFor();
  const fleet = page.getByRole("grid", {name: "Registered devices"});
  await fleet.getByText("COM9", {exact: true}).waitFor();
  const button = name => page.getByRole("button", {name, exact: true});
  const open = button("Connect");
  const close = button("Disconnect");
  assert.ok(await open.isDisabled() && await close.isDisabled());
  await button("Scan Ports").click();
  const ports = page.getByRole("grid", {name: "Serial ports"});
  const cell = name => ports.getByRole("gridcell", {name, exact: true});
  await cell("COM8").click();
  assert.ok(await open.isDisabled());
  assert.match(await ports.getByRole("row").filter({hasText: "COM8"}).textContent(), /Busy/);
  assert.match(await ports.textContent(), /303A:1001/);
  assert.match(await ports.textContent(), /esp32-s3/);
  assert.ok(await page.locator(".work-results pre").isHidden());
  assert.equal(await open.getAttribute("title"), "Port busy.");
  // Only a board the app has registered links to its Firmware jobs.
  const jobs = page.getByRole("link", {name: "Firmware jobs"});
  assert.equal(await jobs.count(), 0);
  await cell("COM9").click();
  assert.match(await jobs.getAttribute("href"),
    /^\/work\/devices\/firmware\?pane=jobs&device=[0-9a-f]{64}$/);
  await cell("COM8").click();
  assert.equal(await jobs.count(), 0);
  await page.keyboard.press("ArrowUp");
  await ports.locator('[aria-selected="true"]').filter({hasText: "COM7"}).waitFor();
  assert.match(await open.getAttribute("title"), /Open serial port COM7/);
  const confirm = page.getByRole("dialog").getByRole("button", {name: "Confirm"});
  const change = async button => {
    await button.click();
    await confirm.click();
  };
  if (scenario === "owners") {
    await cell("COM9").click();
    assert.ok(await close.isDisabled());
    await cell("COM11").click();
    await change(close);
    await page.getByText(/Web released COM11.*port is connected/).waitFor();
    const shared = ports.getByRole("row").filter({hasText: "COM11"});
    await shared.getByText("Busy · Terminal", {exact: true}).waitFor();
    assert.ok(await close.isDisabled());
    assert.match(await shared.textContent(), /Connected/);
    await cell("COM10").click();
    assert.ok(await open.isDisabled() && await close.isDisabled());
    assert.match(await ports.getByRole("row").filter({hasText: "COM10"}).textContent(), /Reserved/);
    assert.match(await fleet.getByRole("row").filter({hasText: "COM10"}).textContent(), /Reserved/);
    assert.deepEqual(errors, []);
    return;
  }
  const target = scenario === "stop" ? "COM7" : "COM9";
  if (target === "COM9") await cell(target).click();
  await change(open);
  if (scenario === "stop" || scenario === "newer") {
    await serverDone;
    if (scenario === "stop") await page.locator("#stop-all").click();
    else await page.evaluate(() => window.workspace.invoke("inventory.owners", {}));
    release();
    await page.getByText(/No identification command sent/).first().waitFor();
    assert.equal(stopped, scenario === "stop");
  }
  const row = fleet.getByRole("row").filter({hasText: target});
  await row.getByText("Connected", {exact: true}).waitFor();
  const port = ports.getByRole("row").filter({hasText: target});
  await port.getByText("Connected", {exact: true}).waitFor();
  // The device picker reads the boards again when a port opens.
  await page.locator("#device option").filter({hasText: target}).waitFor({state: "attached"});
  const main = inventory.getByRole("row").filter({hasText: target});
  await main.getByText("true", {exact: true}).waitFor();
  assert.equal(await jobs.getAttribute("href"),
    "/work/devices/firmware?pane=jobs&device=" + await row.getAttribute("data-id"));
  assert.match(await page.locator("#device option:checked").textContent(), new RegExp(target + ".*Web"));
  assert.match(await page.locator("#device-list").textContent(), new RegExp(target + ".*Connected"));
  assert.ok(await open.isDisabled());
  assert.ok(await page.locator(".work-results pre").isHidden());
  await page.locator(".ws-raw-toggle").click();
  assert.match(await close.getAttribute("title"), new RegExp("Release serial port " + target));
  await change(close);
  await row.getByText("Disconnected", {exact: true}).waitFor();
  await port.getByText("Disconnected", {exact: true}).waitFor();
  await main.getByText("false", {exact: true}).waitFor();
  await page.getByText(/Disconnect.*reply lost/i).first().waitFor();
  const receipts = page.locator(".inv-receipts");
  if (scenario === "lost") {
    const receipt = await receipts.getByText(/Connect COM9 reply lost/).textContent();
    assert.match(receipt, /identification command may have been sent/i);
    assert.match(receipt, /failed password attempt/i);
    assert.doesNotMatch(receipt, /No identification command sent/);
  } else {
    assert.match(await receipts.textContent(), /No identification command sent/);
  }
  assert.doesNotMatch(await receipts.getByText(/Disconnect.*reply lost/).textContent(), /identification/i);
  assert.ok(await close.isDisabled());
  assert.notEqual(posts[1].revision, posts[3].revision);
  assert.deepEqual(posts.map(p => [p.id, p.request]), [
    ["inventory.scanPorts", {}], ["inventory.connectPort", {port: target}],
    ["inventory.connectPort", {port: target}], ["inventory.disconnectPort", {port: target}],
    ["inventory.disconnectPort", {port: target}]
  ]);
  assert.deepEqual(errors, []);
  assert.ok(await page.locator(".work-results pre").isVisible());
  assert.doesNotMatch(await page.locator("body").textContent(), /private-id|Extension failed/);
}

test("Keep a completed Connect receipt across STOP ALL and reconcile a lost release",
  {timeout: 45000}, t => inventoryPage(t, "stop"));
test("Refresh the Inventory grid, picker and panels together after changing a saved port",
  {timeout: 45000}, t => inventoryPage(t, "saved"));
test("Keep a late Connect receipt after a newer request updates the document",
  {timeout: 45000}, t => inventoryPage(t, "newer"));
test("Warn about possible identification after a lost Connect even after refreshing owners",
  {timeout: 45000}, t => inventoryPage(t, "lost"));
test("Only offer Web release and retain other owners and reservations after refresh",
  {timeout: 45000}, t => inventoryPage(t, "owners"));
