"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");

function desktop() {
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_fleet"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exited = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  return {
    async request(data) {
      child.stdin.write(JSON.stringify(data) + "\n");
      const line = await lines.next();
      assert.ok(!line.done, "Flask client closed");
      return JSON.parse(line.value);
    },
    async close() {
      child.stdin.end();
      assert.equal((await exited)[0], 0);
    }
  };
}

async function menu(page, labels) {
  await page.keyboard.press("F10");
  for (const label of labels) {
    const item = page.getByRole("menuitem", {name: label, exact: true});
    await item.focus();
    await page.keyboard.press("Enter");
  }
}

test("keyboard selection, current owners and one passive handoff through Flask", async t => {
  let chromium, browser;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    return t.skip("Could not load playwright-core.");
  }
  try {
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (/distribution .*not found|executable doesn't exist|ENOENT/i.test(error.message)) {
      return t.skip("Chrome is not installed.");
    }
    throw error;
  }
  const app = desktop();
  t.after(async () => {
    await browser.close();
    await app.close();
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/devices/inventory", "/api/work/commands", "/api/work/invoke", "/api/work/query"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = request.headers();
    const body = request.postData();
    const response = await app.request({path, headers, body});
    if (body && path === "/api/work/invoke") posts.push({event: JSON.parse(body), status: response.status});
    await route.fulfill(response);
  });

  await page.goto(origin + "/work/devices/inventory");
  // Replies are tables first; the raw reply is behind the Raw toggle.
  await page.locator(".ws-raw-toggle").click();
  const grid = page.getByRole("grid", {name: "Registered devices"});
  const rows = grid.locator("tbody tr");
  const selected = grid.locator('[aria-selected="true"]');
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const refresh = page.getByRole("button", {name: "Refresh port owners", exact: true});
  await rows.nth(1).waitFor();
  assert.equal(await grid.count(), 1);
  assert.equal(posts.length, 1);
  const before = JSON.parse(await raw.textContent());
  assert.equal(before.devices.length, 2);
  await rows.first().focus();
  await page.keyboard.press("ArrowDown");
  assert.equal(await selected.getAttribute("data-id"), before.devices[1].id);
  await app.request({reorder: true});
  await page.keyboard.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /Refused.*Terminal/})
    .waitFor({state: "attached"});
  assert.equal(posts.length, 2);
  assert.equal((await app.request({status: true})).starts, 0);
  await refresh.click();
  await selected.filter({hasText: /Terminal.*Port busy/}).waitFor();
  assert.equal(posts.length, 3);
  assert.equal(posts[1].event.request.device, before.devices[1].id);
  assert.equal(posts[1].status, 409);
  assert.equal(posts[2].event.id, "inventory.owners");
  const after = JSON.parse(await raw.textContent());
  assert.equal(after.devices[0].id, before.devices[1].id);
  assert.notDeepEqual(after.devices[0].owners, before.devices[1].owners);
  assert.equal(await selected.getAttribute("data-id"), before.devices[1].id);
  assert.match(await selected.textContent(), /Terminal/);
  await selected.press("Enter");
  await selected.dblclick();
  assert.equal(posts.length, 3);
  assert.equal((await app.request({status: true})).starts, 0);
  assert.equal(await raw.evaluate(node => node.scrollHeight > node.clientHeight &&
    getComputedStyle(node).overflowY === "auto" &&
    node.getBoundingClientRect().bottom <= document.querySelector(".inventory").getBoundingClientRect().top), true);
  const proof = await page.screenshot();

  await app.request({replace: true});
  await page.evaluate(device => window.workspace.invoke("inventory.passiveSelection", {device}),
    before.devices[1].id);
  assert.equal(posts[3].status, 403);
  assert.equal((await app.request({status: true})).starts, 0);
  await refresh.click();
  await rows.first().filter({hasText: "replacement"}).waitFor();
  assert.equal(await selected.count(), 0);
  assert.equal(posts[4].event.id, "inventory.owners");
  await rows.first().press("ArrowDown");
  assert.equal(await selected.getAttribute("data-id"), before.devices[0].id);
  await menu(page, ["Run", "Devices", "Inventory", "Start passive capture on selected row"]);
  await raw.filter({hasText: '"running": true'}).waitFor();
  const engine = await app.request({status: true});
  assert.equal(engine.starts, 1);
  assert.deepEqual(engine.output.ports, ["USB-1"]);
  assert.deepEqual(JSON.parse(await raw.textContent()), engine.output);
  assert.match(await selected.textContent(), /Refresh required/);
  assert.equal(await page.getByRole("button", {name: "Start passive capture", exact: true}).isDisabled(), true);
  assert.equal(posts.length, 6);
  assert.equal(posts[5].event.request.device, before.devices[0].id);
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector(".inventory")) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  const loss = await app.request({loss: true});
  assert.equal(loss.dropped, 1);
  await refresh.click();
  await raw.filter({hasText: '"dropped": 1'}).waitFor();
  assert.equal(JSON.parse(await raw.textContent()).dropped, loss.dropped);
  await refresh.evaluate(button => {
    const row = document.querySelector(".inventory tbody tr");
    window.workspace.destroy();
    button.click();
    row.dispatchEvent(new KeyboardEvent("keydown", {key: "Enter", bubbles: true}));
  });
  assert.equal(await grid.count(), 0);
  assert.equal(posts.length, 7);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_FLEET_PROOF) {
    await writeFile(process.env.WIRE_FLEET_PROOF, proof);
  }
});
