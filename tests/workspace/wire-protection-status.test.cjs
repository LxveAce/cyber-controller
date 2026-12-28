"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const home = "/work/devices/inventory";
const command = "inventory.identityHistory";
const label = "Read identification history";

test("one keyboard read per selection, scoped identity, stale refusal and teardown", async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_protection_status"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(client, "close");
  t.after(async () => {
    client.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    client.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask client ended before responding");
    return JSON.parse(line.value);
  }

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 960}});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const errors = [];
  const posts = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin || !(url.pathname + url.search === "/api/work/describe?page=inventory" ||
        url.pathname.startsWith("/work/assets/") ||
        [home, "/api/work/commands", "/api/work/invoke", "/api/work/query"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const body = req.postData();
    const response = await send({path: url.pathname + url.search, method: req.method(),
      headers: req.headers(), body});
    if (body && JSON.parse(body).id === command) {
      posts.push({status: response.status, event: JSON.parse(body)});
    }
    await route.fulfill(response);
  });
  await page.goto(origin + home);
  const grid = page.getByRole("grid", {name: "Registered devices"});
  const rows = grid.locator("tbody tr");
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const report = page.locator('[role="region"][aria-label="Identification evidence"]');
  const read = page.getByRole("button", {name: label, exact: true});
  await rows.first().press("ArrowDown");
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Devices", "Inventory", label]) {
    const item = page.getByRole("menuitem", {name, exact: true});
    await item.focus();
    await page.keyboard.press("Enter");
  }
  await report.filter({hasText: "USB-B"}).waitFor();
  const first = await send({expected: "USB-B"});
  assert.deepEqual(JSON.parse(await raw.textContent()), first);
  assert.match(await report.textContent(), /unverified/i);
  assert.match(await report.textContent(), /withheld/i);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].event.request.device, first.identity.device);
  await rows.last().press("ArrowUp");
  assert.equal(await report.textContent(), "");
  await page.getByRole("link", {name: "Locked and unnamed boards"}).click();
  await page.waitForFunction(() => {
    const at = document.activeElement;
    const {top} = at.getBoundingClientRect();
    return at.textContent.startsWith("Locked and unnamed boards") && top >= 0 && top < innerHeight;
  });
  await read.press("Enter");
  await report.filter({hasText: "USB-A"}).waitFor();
  const second = await send({expected: "USB-A"});
  assert.deepEqual(JSON.parse(await raw.textContent()), second);
  assert.notDeepEqual(first.history, second.history);
  assert.match(await report.textContent(), /manual/i);
  assert.match(await report.textContent(), /unreadable/i);
  assert.doesNotMatch(await page.locator("#document").textContent(), /private-/);
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Identification evidence"]')) &
    Node.DOCUMENT_POSITION_FOLLOWING)), true);
  assert.equal(posts.length, 2);
  assert.equal(await send({reads: true}), 2);
  if (process.env.WIRE_PROTECTION_STATUS_PROOF) {
    await page.screenshot({path: process.env.WIRE_PROTECTION_STATUS_PROOF});
  }
  await send({replace: true, reads: true});
  await read.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /Refused/})
    .waitFor({state: "attached"});
  assert.deepEqual(posts.map(post => post.status), [200, 200, 403]);
  assert.equal(await send({reads: true}), 2);
  assert.equal(await report.textContent(), "");
  assert.equal(await raw.textContent(), "");
  await read.evaluate(button => {
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await read.count(), 0);
  assert.equal(posts.length, 3);
  assert.deepEqual(errors, []);
});
