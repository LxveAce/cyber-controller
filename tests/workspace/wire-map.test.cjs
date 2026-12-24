"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Map checks saved coverage once per keyboard or button request, entirely offline", async t => {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--disable-webgl", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_map"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const [first, second] = JSON.parse((await lines.next()).value);
  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(8000);
  const posts = [];
  const errors = [];
  let stale = false;
  let denied = false;
  let revision;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname;
    if (url.origin !== origin || !["/work/analyze/map", "/api/work/commands", "/api/work/invoke",
      "/api/maps/world-outline"].includes(path) && !path.startsWith("/work/assets/") &&
      !path.startsWith("/api/work/maps/assets/")) {
      errors.push(url.origin + path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      ["content-type", "x-workspace-document", "x-csrf-token"].includes(name)));
    let data = req.postData();
    const event = path === "/api/work/invoke" ? JSON.parse(data) : null;
    if (event) {
      assert.equal(event.id, "map.coverage");
      assert.equal(event.documentId, headers["x-workspace-document"]);
      assert.ok(headers["x-csrf-token"]);
      assert.equal(event.registryRevision, revision);
      if (stale) data = JSON.stringify({...event, revision: event.revision + 1});
      if (denied) headers.Forwarded = "for=192.0.2.1";
    }
    app.stdin.write(JSON.stringify({path, data, headers, method: req.method()}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, path);
    const response = JSON.parse(line.value);
    if (path === "/api/work/commands") revision = JSON.parse(response.body).revision;
    if (event) posts.push({event, status: response.status, reply: JSON.parse(response.body)});
    await route.fulfill(response);
  });

  await page.goto(origin + "/work/analyze/map");
  const panel = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: "Local coverage", exact: true})});
  const picker = panel.getByRole("combobox", {name: "Recording"});
  const check = panel.getByRole("button", {name: "Check coverage"});
  const raw = page.locator("#work-raw");
  await panel.getByText("Ready to check saved measurements.").waitFor();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].reply.result.kind, "coverageSources");
  assert.equal(await check.count(), 1);

  async function submit(record, menu, status) {
    await picker.selectOption(record);
    assert.equal(await raw.textContent(), "");
    assert.equal(await panel.getByRole("listitem").count(), 0);
    const count = posts.length;
    if (menu) {
      await page.keyboard.press("F10");
      for (const name of ["Statistics", "Analyze", "Map", "Check coverage"]) {
        await page.getByRole("menuitem", {name, exact: true}).focus();
        await page.keyboard.press("Enter");
      }
    } else await check.click();
    const text = status === 200 ? /° grid/ : /Coverage unavailable/;
    await panel.getByRole("status").filter({hasText: text}).waitFor();
    assert.equal(posts.length, count + 1);
    const post = posts.at(-1);
    assert.equal(post.status, status);
    assert.deepEqual(post.event.request, {record});
    if (status !== 200) {
      assert.equal(post.reply.refused, true);
      assert.equal(await raw.textContent(), "");
      assert.equal(await panel.getByRole("listitem").count(), 0);
      return;
    }
    const data = JSON.parse(await raw.textContent());
    assert.deepEqual(data, post.reply.result);
    assert.equal(data.record, record);
    assert.equal(await panel.getByRole("listitem").count(), data.grid.cells.length);
    assert.equal(await page.locator(".ws-result-grids .cc-grid").count(), 0);
    assert.ok((await panel.innerText()).includes(data.grid.cells.length + " cells"));
    return data;
  }

  const clean = await submit(first, true, 200);
  const gap = await submit(second, false, 200);
  assert.deepEqual([clean.grid.cells.length, gap.grid.cells.length], [3, 2]);
  assert.deepEqual(gap.skipped, {gap: 1, stale: 1, missing_signal: 1});
  for (const text of ["1 trail break", "2 dropped", "1 missing", "1 damaged", "1 withheld", "Mean -42 dBm"]) {
    assert.ok((await panel.innerText()).includes(text), text);
  }
  await page.locator(".ws-raw-toggle").click();
  assert.ok(await raw.isVisible());
  assert.ok(await raw.evaluate((node, section) =>
    node.compareDocumentPosition(section) & Node.DOCUMENT_POSITION_FOLLOWING, await panel.elementHandle()));
  await page.locator(".ws-raw-toggle").click();
  await panel.scrollIntoViewIfNeeded();
  const proof = await page.screenshot();
  stale = true;
  await submit(first, true, 409);
  stale = false;
  denied = true;
  await submit(second, false, 403);
  const control = await check.elementHandle();
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  assert.equal(await panel.count(), 0);
  await control.evaluate(node => node.click());
  assert.equal(posts.length, 5);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_MAP_PROOF) await writeFile(process.env.WIRE_MAP_PROOF, proof, {flag: "wx"});
});
