"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("the offline shell submits one current report and shows the redacted reply first", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_metadata"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const samples = JSON.parse((await replies.next()).value);
  const page = await browser.newPage({offline: true, serviceWorkers: "block",
    viewport: {width: 1440, height: 1360}});
  page.setDefaultTimeout(10000);
  const origin = "http://localhost";
  const path = "/work/analyze/offline";
  const posts = [], errors = [];
  let snapshot;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const address = url.pathname + url.search;
    if (url.origin !== origin || !(address.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke"].includes(address))) return route.abort();
    const message = {path: address, method: request.method(), headers: request.headers(),
      data: request.postData()};
    const invoke = address === "/api/work/invoke";
    client.stdin.write(JSON.stringify(message) + "\n");
    const {tags, ...reply} = JSON.parse((await replies.next()).value);
    if (address === "/api/work/commands") snapshot = JSON.parse(reply.body);
    if (invoke) posts.push({...message, tags, status: reply.status, result: JSON.parse(reply.body).result});
    await route.fulfill(reply);
  });

  await page.goto(origin + path);
  const format = page.getByRole("combobox", {name: "Metadata format"});
  const input = page.getByLabel(/Pasted metadata/);
  const check = page.getByRole("button", {name: "Check metadata", exact: true});
  const summary = page.getByRole("region", {name: "Metadata summary"});
  const raw = page.locator("#work-raw");
  await input.waitFor();
  const boot = await page.locator("#workspace-config").evaluate(el => JSON.parse(el.textContent)[0]);
  assert.equal(await check.count(), 1);
  assert.ok(await check.isDisabled());
  assert.equal(posts.length, 0);
  assert.equal(await format.locator("option").count(), Object.keys(samples).length);
  const expected = {
    tag: [/parsed/, /proxmark3/],
    tunnel: [/Dropped\s+3/, /Dropped\s+Unknown/],
    memory: [/Covered \(bytes\)\s+4/, /Invalid metadata.*non-overlapping/s],
    pulses: [/Duration \(us\)\s+180/, /Partial result.*Tail complete\s+false/s],
    sigmf: [/cf32_le/, /Unsupported format.*unsupported_version/s],
    ble: [/iBeacon/, /Unsupported format/],
    subghz: [/EV1527/, /Invalid metadata/]
  };
  let count = 0;
  for (const [name, pair] of Object.entries(samples)) {
    await format.selectOption(name);
    let previous;
    for (const [index, text] of pair.entries()) {
      await input.fill(text);
      assert.equal(await raw.textContent(), "");
      assert.ok(await check.isEnabled());
      if (!count) {
        await check.focus();
        await page.keyboard.press("Control+k");
        const palette = page.getByRole("combobox", {name: "Find a page or command"});
        await palette.fill("Check metadata");
        await palette.press("Enter");
      } else {
        await check.press("Enter");
      }
      await summary.getByRole("status").filter({hasText: /Metadata checked|Partial result|Invalid metadata|Unsupported format/}).waitFor();
      assert.equal(posts.length, ++count);
      const post = posts.at(-1);
      assert.equal(post.status, 200);
      assert.equal(post.method, "POST");
      assert.equal(post.headers["x-csrf-token"], boot.csrf);
      assert.deepEqual(JSON.parse(post.data), {id: "offline.metadata", registryRevision: snapshot.revision,
        documentId: boot.documentId, revision: boot.revision, request: {format: name, input: text}});
      assert.equal(post.tags, Math.min(count, 2));
      assert.ok(await raw.isVisible());
      assert.deepEqual(JSON.parse(await raw.textContent()), post.result);
      assert.doesNotMatch(await raw.textContent(), /private-|DEADBEEF|00010203-0405/);
      assert.ok(await raw.evaluate(el => el.compareDocumentPosition(
        document.querySelector('[aria-label="Metadata summary"]')) & Node.DOCUMENT_POSITION_FOLLOWING));
      assert.match(await summary.innerText(), expected[name][index]);
      assert.deepEqual(await summary.locator("dd").allTextContents(),
        Object.values(post.result.summary || {}).map(value =>
          Array.isArray(value) ? value.join(", ") : String(value ?? "Unknown")));
      assert.notDeepEqual(post.result, previous);
      previous = post.result;
      if (count === 1 && process.env.METADATA_PROOF) {
        await page.screenshot({path: process.env.METADATA_PROOF});
      }
    }
  }

  await format.selectOption("tag");
  assert.equal(await raw.textContent(), "");
  await input.fill("x".repeat(45 * 1024 + 1));
  assert.ok(await check.isDisabled());
  assert.match(await summary.innerText(), /Nothing was shortened/);
  await input.fill(samples.tag[0]);
  assert.ok(await page.evaluate(({documentId, revision}) =>
    window.workspace.update({documentId, revision: revision + 1}), boot));
  await check.click();
  await summary.getByText(/document changed/i).waitFor();
  assert.equal(posts.length, count + 1);
  assert.equal(JSON.parse(posts.at(-1).data).revision, boot.revision + 1);
  assert.equal(posts.at(-1).status, 409);
  assert.equal(posts.at(-1).tags, 2);
  assert.equal(await raw.textContent(), "");
  await check.evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await input.count(), 0);
  assert.equal(posts.length, count + 1);
  assert.deepEqual(errors, []);
});
