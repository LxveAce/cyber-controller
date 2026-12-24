"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const path = "/work/devices/scanner-nodes";
const hub = "aaaa00000001";
const reader = "bbbb00000002";

test("keyboard and panel compare offline windows once per request through Flask", async t => {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch (error) {
    if (process.env.WIRE_COVERAGE_PROOF) throw error;
    return t.skip("Requires playwright-core.");
  }
  let browser;
  try {
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (!process.env.WIRE_COVERAGE_PROOF && /not found|doesn't exist|ENOENT/i.test(error.message)) {
      return t.skip("Requires Chrome.");
    }
    throw error;
  }
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_coverage"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  async function send(message) {
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await replies.next();
    assert.ok(!reply.done, "Flask client closed");
    return JSON.parse(reply.value);
  }

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const body = req.postData();
    const response = await send({path: url.pathname, headers: req.headers(), body});
    if (body) posts.push({event: JSON.parse(body), reply: JSON.parse(response.body),
                          status: response.status});
    await route.fulfill(response);
  });

  await page.goto(origin + path);
  const assignments = page.getByLabel("Assignments", {exact: true});
  const observations = page.getByLabel("Observations", {exact: true});
  const downtime = page.getByLabel("Reader downtime", {exact: true});
  const button = page.getByRole("button", {name: "Compare coverage", exact: true});
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const table = page.getByRole("table", {name: "Coverage intervals"});
  await assignments.fill(hub + " survey 6 0 30\n" + reader + " survey 11 0 30");
  await observations.fill(hub + " 6 0 20\n" + reader + " 11 0 30");
  await downtime.fill(hub + " 5 10");
  assert.equal(posts.length, 0);
  await page.keyboard.press("F10");
  for (const name of ["Statistics", "Devices", "Scanner nodes", "Compare coverage"]) {
    await page.getByRole("menuitem", {name, exact: true}).focus();
    await page.keyboard.press("Enter");
  }

  async function check(count, end, present) {
    const expected = await send({expected: [end, present]});
    assert.equal(expected.calls, count);
    assert.equal(posts.length, count);
    const {event, reply, status} = posts.at(-1);
    assert.equal(status, 200);
    assert.equal(event.id, "scanners.coverage");
    const result = JSON.parse(await raw.textContent());
    assert.deepEqual(result, reply.result);
    assert.deepEqual(result.slices, expected.slices);
    assert.equal(result.receivers[0].seq_lost, 2);
    assert.equal(result.withheld, present ? 0 : 1);
    return result;
  }

  await table.getByText("Reader down", {exact: true}).waitFor();
  const first = await check(1, 20, true);
  assert.match(await page.locator(".scanner-nodes.sn-section .sn-line", {has: page.getByRole("button", {name: "Compare coverage"})})
    .getByRole("status").textContent(), /Partial coverage/);
  assert.match(await table.textContent(), /Unobserved/);
  assert.ok(await raw.evaluate((node, grid) =>
    node.getBoundingClientRect().bottom <= grid.getBoundingClientRect().top &&
    getComputedStyle(node).overflowY === "auto", await table.elementHandle()));
  await observations.fill(hub + " 6 0 30\n" + reader + " 11 0 30");
  assert.equal(await table.count(), 0);
  assert.equal(await raw.textContent(), "");
  await button.press("Enter");
  await table.waitFor();
  const second = await check(2, 30, true);
  assert.notDeepEqual(second.slices, first.slices);
  await send({missing: true});
  await button.click();
  await page.getByText("Missing from registry", {exact: true}).waitFor();
  assert.deepEqual((await check(3, 30, false)).missing, [reader]);
  assert.match(await table.textContent(), /Unobserved/);
  if (process.env.WIRE_COVERAGE_PROOF) {
    await page.screenshot({path: process.env.WIRE_COVERAGE_PROOF});
  }

  await page.evaluate(() => {
    document.getElementById("workspace").dataset.theme = "light";
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
  });
  assert.equal(await table.count(), 0);
  assert.equal(await page.locator(".scanner-nodes.sn-section").getAttribute("data-theme"), "light");
  await button.click();
  await page.locator("#command-announcement").filter({hasText: /Refused/})
    .waitFor({state: "attached"});
  assert.equal(posts[3].status, 409);
  assert.equal((await send({expected: [30, false]})).calls, 3);
  await button.evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await button.count(), 0);
  assert.equal(posts.length, 4);
  assert.deepEqual(errors, []);
});
