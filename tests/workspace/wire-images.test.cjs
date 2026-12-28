"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const firmware = "/work/devices/firmware";
const files = firmware + "?pane=files";
const commands = "/api/work/commands";
const invoke = "/api/work/invoke";

async function selectCommand(page, label) {
  await page.locator("main").focus();
  await page.keyboard.press("Control+k");
  const input = page.getByRole("combobox", {name: "Find a page or command"});
  await input.fill(label);
  assert.equal(await page.locator('.ws-palette [aria-selected="true"] .palette-name').textContent(), label);
  await input.press("Enter");
}

test("inspect and compare through the mounted Files pane and signed-in dispatcher", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_images"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  page.setDefaultTimeout(8000);
  const errors = [];
  const posts = [];
  const savedReads = [];
  const origin = "http://localhost";
  let snapshot;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname + url.search;
    const describe = path === "/api/work/describe?page=firmware" && req.method() === "GET";
    if (url.origin !== origin || !(describe || [firmware, files, commands, invoke].includes(path) ||
        path.startsWith("/work/assets/"))) {
      errors.push(path);
      return route.abort();
    }
    const headers = req.headers();
    client.stdin.write(JSON.stringify({path, headers, method: req.method(), data: req.postData()}) + "\n");
    const response = JSON.parse((await replies.next()).value);
    if (path === commands) snapshot = JSON.parse(response.body);
    if (describe) assert.equal(response.status, 200);
    if (path === invoke) {
      const event = req.postDataJSON();
      if (["firmware-files.files", "firmware-files.downloads"].includes(event.id)) {
        assert.equal(response.status, 200);
        savedReads.push(event.id);
      } else if (event.id.startsWith("firmware-files.")) posts.push({event, headers, response});
    }
    await route.fulfill(response);
  });

  await page.goto(origin + firmware);
  await page.getByRole("link", {name: "Open image and backup tools"}).click();
  const file = page.getByLabel("Intel HEX or UF2 image");
  await file.waitFor();
  await page.getByRole("heading", {name: "Saved files", exact: true}).waitFor();
  const boot = await page.evaluate(() => JSON.parse(document.querySelector("#workspace-config").textContent)[0]);
  const raw = page.locator(".work-results pre");
  const summary = page.getByLabel("Image and backup evidence");
  async function check(count, action, text) {
    await summary.getByText(text).first().waitFor();
    assert.equal(posts.length, count);
    const {event, headers, response} = posts.at(-1);
    assert.equal(event.id, "firmware-files." + action);
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.equal(event.registryRevision, snapshot.revision);
    assert.equal(headers["x-csrf-token"], boot.csrf);
    assert.equal(response.status, 200);
    const result = JSON.parse(response.body).result;
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.ok(await raw.evaluate(el => el.compareDocumentPosition(
      document.querySelector('[aria-label="Image and backup evidence"]')) & Node.DOCUMENT_POSITION_FOLLOWING));
    return result;
  }
  const inspect = page.getByRole("button", {name: "Inspect without saving"});
  async function choose(body) {
    await file.setInputFiles({name: "example.hex", mimeType: "text/plain", buffer: Buffer.from(body)});
    await page.locator('button:enabled').filter({hasText: "Inspect without saving"}).waitFor();
  }
  const first = ":020010000102EB\n";
  const second = ":01002000AA35\n";
  const eof = ":00000001FF\n";
  await choose(first + second + eof);
  await selectCommand(page, "Inspect without saving");
  const result = await check(1, "inspect", "0x00000020");
  assert.deepEqual(result.ranges, [{start: 16, end: 18}, {start: 32, end: 33}]);
  assert.equal(result.withheldBytes, 3);
  await choose(first + first + eof);
  await inspect.click();
  await check(2, "inspect", /Record 2.*overlaps/);
  await choose(second + eof);
  await inspect.click();
  assert.deepEqual((await check(3, "inspect", "0x00000020")).ranges, [{start: 32, end: 33}]);

  await page.getByRole("button", {name: "Refresh backups"}).click();
  const left = page.getByLabel("Left backup");
  const right = page.getByLabel("Right backup");
  await left.locator("option").nth(3).waitFor({state: "attached"});
  assert.match(await left.locator("option").nth(3).innerText(), /private description/);
  assert.equal(posts.length, 4);
  await left.selectOption({index: 3});
  await right.selectOption({index: 2});
  await page.getByLabel("Left board ID").fill("alpha");
  await page.getByLabel("Right board ID").fill("alpha");
  await selectCommand(page, "Compare backups");
  const compared = await check(5, "compare", "0x00000002");
  assert.deepEqual(compared.comparison.changed, [{start: 2, end: 4}]);
  assert.equal(compared.comparison.restore_compatibility, "unknown");
  assert.ok(!(await raw.textContent()).includes("alpha"));
  const proof = process.env.WIRE_IMAGES_PROOF && await page.screenshot();

  await page.evaluate(() => { document.body.dataset.theme = "light"; });
  await right.selectOption({index: 1});
  assert.equal(await page.getByLabel("Right board ID").inputValue(), "");
  assert.ok(await page.getByRole("button", {name: "Compare backups"}).isDisabled());
  assert.equal(await raw.textContent(), "");
  await page.getByLabel("Right board ID").fill("alpha");
  await page.getByRole("button", {name: "Compare backups"}).click();
  const refused = await check(6, "compare", /flash size was assumed/);
  assert.equal(refused.comparison.verified, false);
  assert.deepEqual(refused.comparison.changed, []);
  assert.deepEqual(savedReads.sort(), ["firmware-files.downloads", "firmware-files.files"]);
  await page.setViewportSize({width: 640, height: 600});
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  const next = {documentId: boot.documentId, revision: boot.revision + 1};
  assert.equal(await page.evaluate(change => workspace.update(change), next), true);
  assert.equal(await raw.textContent(), "");
  assert.equal(await left.locator("option").count(), 1);
  await choose(first + eof);
  await inspect.click();
  await page.locator("#command-announcement").filter({hasText: /document changed/}).waitFor();
  assert.equal(posts.at(-1).response.status, 409);
  assert.equal(await raw.textContent(), "");
  await page.evaluate(() => workspace.destroy());
  assert.equal(await file.count(), 0);
  await page.keyboard.press("Control+k");
  assert.equal(posts.length, 7);
  assert.deepEqual(errors, []);
  if (proof) await writeFile(process.env.WIRE_IMAGES_PROOF, proof, {flag: "wx"});
});
