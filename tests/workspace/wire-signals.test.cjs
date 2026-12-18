"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("keyboard and page decode the current blocks once through the signed-in shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_signals"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const [first, second, broadcast] = JSON.parse((await replies.next()).value);
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 900}});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const path = "/work/capture/decoders";
  const posts = [], errors = [];
  let snapshot, expire = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    const address = url.pathname + url.search;
    if (url.origin !== origin || !(address.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke"].includes(address))) return route.abort();
    const message = {path: address, method: req.method(), headers: req.headers(), body: req.postData()};
    const invoke = address === "/api/work/invoke";
    if (invoke && expire) message.body = JSON.stringify({...req.postDataJSON(), revision: -1});
    client.stdin.write(JSON.stringify(message) + "\n");
    const {calls, ...reply} = JSON.parse((await replies.next()).value);
    if (address === "/api/work/commands") snapshot = JSON.parse(reply.body);
    if (invoke) posts.push({calls, event: JSON.parse(message.body), headers: message.headers,
      status: reply.status, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });

  await page.goto(origin + path);
  const input = page.getByLabel(/Recorded blocks/);
  const button = page.getByRole("button", {name: "Decode saved blocks"});
  const rows = page.getByRole("region", {name: "Decoded records"});
  const raw = page.locator("#work-raw");
  await input.waitFor();
  const boot = await page.locator("#workspace-config").evaluate(el => JSON.parse(el.textContent)[0]);
  assert.equal(await button.count(), 1);
  assert.ok(await button.isDisabled());
  assert.equal(posts.length, 0);

  async function check(count, blocks, calls, visible) {
    await rows.getByText(visible).waitFor();
    assert.equal(posts.length, count);
    const post = posts.at(-1);
    assert.equal(post.status, 200);
    assert.equal(post.headers["x-csrf-token"], boot.csrf);
    assert.deepEqual(post.event, {id: "decoders.decodeBlocks", registryRevision: snapshot.revision,
      documentId: boot.documentId, revision: boot.revision, request: {blocks}});
    assert.deepEqual(post.calls, calls);
    assert.ok(await raw.isVisible());
    assert.deepEqual(JSON.parse(await raw.textContent()), post.result);
    assert.ok(await raw.evaluate(el => el.compareDocumentPosition(
      document.querySelector('[aria-label="Decoded records"]')) & Node.DOCUMENT_POSITION_FOLLOWING));
    return post.result.records;
  }

  await input.fill(first);
  await button.focus();
  await page.keyboard.press("Control+k");
  const palette = page.getByRole("combobox", {name: "Find a page or command"});
  await palette.fill("Decode saved blocks");
  await palette.press("Enter");
  const a = await check(1, first, [1, 0], /Sensor 17 .* 21\.5 °C/);
  assert.equal(a.rejected, 0);

  await input.fill(second);
  assert.equal(await raw.textContent(), "");
  await button.press("Enter");
  const b = await check(2, second, [3, 0], /Sensor 31 .* -7\.2 °C/);
  assert.equal(b.rejected, 2);
  assert.deepEqual(b.blocks.map(r => r.line), [1, 2, 3, 4, 5]);
  assert.match(await rows.innerText(), /2 blocks lost.*complete 36-bit frames.*1 block withheld.*No decoder/s);
  assert.notDeepEqual(a.blocks[0].reading, b.blocks[0].reading);
  assert.equal(await input.evaluate(el => el.scrollLeft), 0);
  if (process.env.SIGNALS_PROOF) await page.screenshot({path: process.env.SIGNALS_PROOF});

  await input.fill(broadcast);
  await button.click();
  const c = await check(3, broadcast, [3, 2], /Station .* Sky/);
  assert.equal(c.rejected, 1);
  assert.equal(c.blocks[0].rejected_groups, 1);
  assert.equal(c.blocks[1].status, "unavailable");
  assert.match(await rows.innerText(), /No valid RDS group/);

  expire = true;
  await input.fill(first);
  await button.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /document changed/i}).waitFor();
  assert.equal(posts.length, 4);
  assert.equal(posts[3].status, 409);
  assert.deepEqual(posts[3].calls, [3, 2]);
  assert.equal(await rows.textContent(), "");
  await button.evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await input.count(), 0);
  assert.equal(posts.length, 4);
  assert.deepEqual(errors, []);
});
