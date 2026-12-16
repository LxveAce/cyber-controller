"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {isDeepStrictEqual} = require("node:util");

const home = "/work/devices/inventory";
const invoke = "/api/work/invoke";

function capture(reported) {
  const parts = ["status tok", "en=hidden-value\n", "ready\n"];
  const records = parts.map((part, i) => ({
    at_ms: 10 + i, session: "sample", channel: "serial", direction: "in",
    sequence: [0, 1, 3][i], data: Buffer.from(part).toString("hex")
  }));
  records.push({at_ms: 15, session: "sample", disposition: "delivery_uncertain",
    bytes_requested: 8, bytes_reported: reported});
  return {name: "sample.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(records))};
}

async function menu(page) {
  await page.keyboard.press("F10");
  for (const label of ["Tools", "Devices", "Inventory", "Read serial trace"]) {
    const group = label === "Tools" ? '[role="menubar"]' : '.ws-menu-panel';
    const items = page.locator(group + ' [role="menuitem"]');
    const index = (await items.allTextContents()).indexOf(label);
    assert.ok(index >= 0, "Missing menu item " + label);
    await page.keyboard.press("Home");
    for (let i = 0; i < index; ++i) {
      await page.keyboard.press(label === "Tools" ? "ArrowRight" : "ArrowDown");
    }
    assert.equal(await page.evaluate(() => document.activeElement.textContent), label);
    await page.keyboard.press("Enter");
  }
}

test("keyboard and form deliver once, show a lost link and refuse an expired document", async t => {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    return t.skip("Cannot load playwright-core.");
  }
  let browser;
  try {
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (/distribution 'chrome' is not found|executable doesn't exist/i.test(error.message)) {
      return t.skip("Chrome is not installed.");
    }
    throw error;
  }
  t.after(() => browser.close());

  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_trace"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "close");
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    server.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  async function exchange(message) {
    server.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Flask test client closed");
    return JSON.parse(line.value);
  }

  const page = await browser.newPage({viewport: {width: 1320, height: 840}, serviceWorkers: "block"});
  page.setDefaultTimeout(7000);
  const posts = [];
  const tracePosts = () => posts.filter(post => post.event.id === "inventory.trace");
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin, pathname: path} = new URL(req.url());
    if (origin !== "http://localhost" || !(path.startsWith("/work/assets/") ||
        [home, invoke, "/api/work/commands", "/api/work/query"].includes(path))) return route.abort();
    const headers = {};
    for (const key of ["content-type", "x-csrf-token", "x-workspace-document"]) {
      if (req.headers()[key]) headers[key] = req.headers()[key];
    }
    const reply = await exchange({path, method: req.method(), body: req.postData(), headers});
    if (path === invoke) posts.push({...reply, event: req.postDataJSON(), headers});
    const {status, contentType, body} = reply;
    await route.fulfill({status, contentType, body});
  });

  await page.goto("http://localhost" + home);
  const file = page.getByLabel("Saved trace file");
  const read = page.getByRole("button", {name: "Read serial trace", exact: true});
  const dock = page.getByRole("region", {name: "Serial trace results"});
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const filter = page.locator(".work-results").getByLabel("Display filter", {exact: true});
  await filter.fill("connected == true");
  await filter.press("Enter");
  await page.locator(".work-results").getByRole("gridcell", {name: "USB-A"}).waitFor();
  // The row can show before the filter's own reply is back.
  const filtered = () => posts.some(post => post.event.id === "context.filter" && post.status === 200);
  for (let tries = 0; tries < 140 && !filtered(); tries += 1) await new Promise(done => setTimeout(done, 50));
  assert.ok(filtered());
  await file.setInputFiles(capture(2));
  await page.getByText("Search covers redacted text only.").waitFor();
  await menu(page);
  await dock.getByText(/2 of 8 bytes/).waitFor();
  assert.deepEqual(errors, []);
  assert.equal(tracePosts().length, 1);
  const [first] = tracePosts();
  assert.equal(first.decodes, 1);
  assert.ok(first.headers["x-csrf-token"]);
  assert.equal(first.headers["x-workspace-document"], first.event.documentId);
  const result = JSON.parse(first.body).result;
  assert.deepEqual(JSON.parse(await raw.textContent()), result);
  assert.equal(result.spans[0].hex, null);
  assert.equal(result.spans[1].missing_blocks, 1);
  assert.ok(await raw.evaluate(node => !!(node.compareDocumentPosition(
    document.querySelector('[aria-label="Serial trace results"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  assert.match(await dock.innerText(), /USB-A connected/);
  assert.match(await dock.innerText(), /hex withheld/);
  assert.match(await dock.innerText(), /missing blocks 1/);
  assert.doesNotMatch(await page.locator("body").innerText(), /hidden-value/);
  const proof = process.env.WIRE_TRACE_PROOF && await page.screenshot();

  await file.setInputFiles(capture(6));
  await page.getByText("Search covers redacted text only.").waitFor();
  await page.getByLabel("Receipt filter").selectOption("delivery_uncertain");
  await page.getByLabel("Find in redacted text").fill("receipt");
  await read.click();
  await dock.getByText(/6 of 8 bytes/).waitFor();
  assert.equal(tracePosts().length, 2);
  assert.deepEqual(JSON.parse(await raw.textContent()).matches, [3]);
  assert.equal(tracePosts()[1].decodes, 1);

  await exchange({disconnect: true});
  await menu(page);
  await dock.getByText(/USB-A disconnected/).waitFor();
  const changed = JSON.parse(tracePosts()[2].body);
  assert.notEqual(changed.revision, first.event.revision);
  assert.deepEqual(JSON.parse(await raw.textContent()), changed.result);

  // The session retains the four most recently opened documents.
  for (let i = 0; i < 4; ++i) {
    const opened = await exchange({path: home, method: "GET", headers: {}});
    assert.equal(opened.status, 200);
  }
  await menu(page);
  await page.getByText("No current result. Check access and reopen Inventory.").waitFor();
  assert.deepEqual(tracePosts().map(item => [item.status, item.decodes]),
    [[200, 1], [200, 1], [200, 1], [409, 0]]);
  assert.equal(await raw.textContent(), "");
  assert.equal(await dock.textContent(), "");
  await page.reload();
  await page.getByText("Read without a file to check connection status.").waitFor();
  assert.equal(await file.evaluate(input => input.files.length), 0);
  assert.equal(await page.locator('#dock [aria-label="Serial trace results"]').textContent(), "");

  // Other Inventory panels can populate the shared result on reload.
  const [current] = JSON.parse(await page.locator("#workspace-config").textContent());
  assert.notEqual(current.documentId, first.event.documentId);
  function assertFreshResult(text) {
    const shown = JSON.parse(text);
    assert.ok(posts.some(post => {
      if (post.status !== 200 || post.event.id === "inventory.trace") return false;
      const reply = JSON.parse(post.body);
      return reply.documentId === current.documentId && reply.revision === current.revision &&
        isDeepStrictEqual(reply.result, shown);
    }), "Shared output must match a fresh non-trace response");
  }
  const onLoad = await raw.textContent();
  if (onLoad) assertFreshResult(onLoad);
  await filter.fill("connected == false");
  await filter.press("Enter");
  await page.locator(".work-results").getByRole("gridcell", {name: "USB-A"}).waitFor();
  assertFreshResult(await raw.textContent());
  await file.evaluate(input => {
    const form = input.form;
    window.workspace.destroy();
    form.dispatchEvent(new Event("submit", {cancelable: true}));
  });
  assert.equal(await file.count(), 0);
  assert.equal(await page.locator("#dock .ws-dock").count(), 0);
  assert.equal(tracePosts().length, 4);
  assert.equal(posts.reduce((total, post) => total + post.decodes, 0), 3);
  assert.deepEqual(errors, []);
  if (proof) require("node:fs").writeFileSync(process.env.WIRE_TRACE_PROOF, proof);
});
