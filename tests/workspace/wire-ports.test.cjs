"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

test("Scan, connect and release a port from the Inventory grid", {timeout: 45000}, async t => {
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
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_ports"], {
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
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/devices/inventory", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const body = request.postData();
    if (body) posts.push(JSON.parse(body));
    app.stdin.write(JSON.stringify({path, body, headers: request.headers()}) + "\n");
    const reply = await replies.next();
    assert.ok(!reply.done);
    return route.fulfill(JSON.parse(reply.value));
  });

  await page.goto(origin + "/work/devices/inventory");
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
  assert.match(await ports.textContent(), /Busy/);
  assert.match(await ports.textContent(), /303A:1001/);
  assert.match(await ports.textContent(), /esp32-s3/);
  assert.ok(await page.locator(".work-results pre").isHidden());
  assert.equal(await open.getAttribute("title"), "Port busy.");
  await page.keyboard.press("ArrowUp");
  await ports.locator('[aria-selected="true"]').filter({hasText: "COM7"}).waitFor();
  await open.click();
  const row = fleet.getByRole("row").filter({hasText: "COM7"});
  await row.getByText("Connected", {exact: true}).waitFor();
  assert.ok(await open.isDisabled());
  assert.ok(await page.locator(".work-results pre").isHidden());
  await close.click();
  await row.getByText("Disconnected", {exact: true}).waitFor();
  assert.ok(await close.isDisabled());
  assert.deepEqual(posts.filter(p => p.id !== "inventory.owners").map(p => [p.id, p.request]), [
    ["inventory.scanPorts", {}], ["inventory.connectPort", {port: "COM7"}],
    ["inventory.disconnectPort", {port: "COM7"}]
  ]);
  assert.deepEqual(errors, []);
  assert.doesNotMatch(await page.locator("body").textContent(), /private-id|Extension failed/);
});
