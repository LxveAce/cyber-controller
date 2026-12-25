"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { writeFile } = require("node:fs/promises");
const { createInterface } = require("node:readline");
const test = require("node:test");

function capture(last) {
  const header = Buffer.from("d4c3b2a1020004000000000000000000ffff000001000000", "hex");
  const rows = Array.from({length: 21}, (_, index) => {
    const frame = Buffer.alloc(16);
    frame.writeUInt32LE(index, 0);
    frame.writeUInt32LE(16, 8);
    frame.writeUInt32LE(18, 12);
    return Buffer.concat([frame, Buffer.from([2, 0, 0, 0, 0, 1, 2, 0, 0, 0, 0, 2, 8, 0, index, last])]);
  });
  return Buffer.concat([header, ...rows]);
}

async function keyboardOpen(page) {
  await page.keyboard.press("F10");
  await page.keyboard.press("ArrowDown");
  const menu = page.locator(".ws-menu-panel");
  const items = await menu.getByRole("menuitem").allTextContents();
  const index = items.indexOf("Open capture");
  assert.ok(index >= 0, "File menu offers Open capture");
  for (let i = 0; i < index; i++) await page.keyboard.press("ArrowDown");
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Open capture");
  await page.keyboard.press("Enter");
}

test("keyboard, file review and paging use the signed-in workspace once per action", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch {
    return t.skip("Cannot load playwright-core for the browser test.");
  }
  let browser;
  try {
    browser = await chromium.launch({channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  } catch (error) {
    if (/chrome.*not (found|installed)|executable doesn't exist|spawn .*ENOENT/i.test(error.message)) {
      return t.skip("Google Chrome is not installed.");
    }
    throw error;
  }
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_frames"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const multi = Buffer.from((await replies.next()).value, "base64");
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1280, height: 800}});
  const errors = [];
  const posts = [];
  const origin = "http://localhost";
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        ["/work/analyze/packets", "/api/work/commands", "/api/work/invoke"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = request.headers();
    const message = {path: url.pathname, method: request.method(), data: request.postData(), headers};
    client.stdin.write(JSON.stringify(message) + "\n");
    const reply = JSON.parse((await replies.next()).value);
    if (request.method() === "POST") {
      posts.push({event: request.postDataJSON(), headers, reply});
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/analyze/packets");
  const file = page.getByLabel("Local capture");
  const open = page.getByRole("button", {name: "Open capture", exact: true});
  await file.waitFor({timeout: 8000});
  const boot = await page.evaluate(() => JSON.parse(document.querySelector("#workspace-config").textContent)[0]);
  const raw = page.locator(".work-results pre");
  const choose = async (buffer, name = "sample.pcap") => {
    await file.setInputFiles({name, mimeType: "application/octet-stream", buffer});
    await page.waitForFunction(() => document.querySelector('input[type="file"]').closest("section")
      .querySelector("button").disabled === false);
  };
  async function check(count, tail) {
    await page.waitForFunction(hex => document.querySelector('[aria-label="Frame bytes"]')
      ?.textContent.trim().endsWith(hex), tail);
    assert.equal(posts.length, count);
    const {event, headers, reply} = posts.at(-1);
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.equal(headers["x-csrf-token"], boot.csrf);
    assert.ok(event.registryRevision);
    const result = JSON.parse(reply.body).result;
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.ok(result.capturedHex.endsWith(tail.replaceAll(" ", "")));
    assert.equal(await raw.evaluate(el => Boolean(el.compareDocumentPosition(
      document.querySelector('[aria-label="Capture frames"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
    assert.ok(await page.evaluate(() => workspace && document.querySelectorAll('input[type="file"]').length === 1));
  }
  await choose(capture(170));
  assert.ok(await page.getByText(/sample\.pcap .*30 minutes of inactivity/).isVisible());
  assert.equal(posts.length, 0);
  await keyboardOpen(page);
  await check(1, "00 aa");
  assert.equal(posts[0].event.id, "packets.open");
  const ref = JSON.parse(posts[0].reply.body).result.fileRef;
  await page.getByRole("button", {name: "Next page"}).click();
  await check(2, "14 aa");
  assert.equal(posts[1].event.request.fileRef, ref);
  assert.equal(posts[1].event.request.data, "");
  assert.equal(JSON.parse(posts[1].reply.body).result.frames[0].offset, 664);
  await choose(capture(171));
  await open.click();
  await check(3, "00 ab");
  await page.getByRole("button", {name: "Frame 3", exact: true}).press("Enter");
  await check(4, "02 ab");
  const decoded = page.getByRole("link", {name: "Open decoded fields of this capture"});
  const accepted = await decoded.getAttribute("href");
  const protocols = page.getByRole("link", {name: "Open protocols", exact: true});
  assert.equal(await protocols.getAttribute("href"), accepted + "&pane=protocols");
  assert.equal(await page.locator('[aria-selected="true"] button').textContent(), "3");
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  if (process.env.WIRE_FRAMES_PROOF) {
    await writeFile(process.env.WIRE_FRAMES_PROOF, await page.screenshot(), {flag: "wx"});
  }
  const damaged = Buffer.from(multi);
  damaged[damaged.length - 1] ^= 0xff;
  await choose(damaged, "damaged.pcapng");
  await open.click();
  await page.getByText(/Cannot open this capture/, {exact: false}).last().waitFor();
  assert.equal(posts.length, 5);
  assert.equal(await page.getByLabel("Frame bytes").count(), 0);
  assert.ok(JSON.parse(await raw.textContent()).error);
  assert.equal(await decoded.count(), 0);
  assert.equal(await protocols.count(), 0);
  await page.getByText("View", {exact: true}).first().click();
  await page.locator('[role=menu]:visible').getByText("Packets", {exact: true}).click();
  await page.locator('[role=menu]:visible').getByText("View packets").click();
  await page.getByLabel("Frame bytes").waitFor();
  assert.equal(posts[5].event.id, "packets.view");
  assert.equal(await page.locator('a[href="' + accepted + '"]').first().textContent(), "sample.pcap");
  assert.equal(await decoded.getAttribute("href"), accepted);
  await page.evaluate(() => { document.body.dataset.theme = "light"; });
  await choose(multi, "sections.pcapng");
  await keyboardOpen(page);
  await check(7, "61 62 63");
  assert.equal(JSON.parse(await raw.textContent()).reportedDrops, "7");
  await page.getByRole("button", {name: "Frame 2", exact: true}).click();
  await check(8, "78 79 7a");
  assert.equal(JSON.parse(await raw.textContent()).frames[1].section, 1);
  const frame = Buffer.alloc(16);
  frame.writeUInt32LE(50000, 8);
  frame.writeUInt32LE(50000, 12);
  await choose(Buffer.concat([capture(0).subarray(0, 24), frame, Buffer.alloc(50000, 0xcd)]));
  await open.click();
  await check(10, "cd cd");
  assert.notEqual(await decoded.getAttribute("href"), accepted);
  assert.equal(posts[9].event.request.fileRef, JSON.parse(posts[8].reply.body).result.fileRef);
  assert.equal(posts[9].event.request.offset, 46080);
  assert.equal(JSON.parse(await raw.textContent()).remaining, 50000 - 4096);
  await page.setViewportSize({width: 640, height: 600});
  assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
  await choose(multi.subarray(0, -1), "cut.pcapng");
  await open.click();
  await page.getByText(/Showing complete frames before a truncated record at offset \d+/).last().waitFor();
  const cut = JSON.parse(await raw.textContent());
  assert.match(cut.format, /complete frames before a truncated record at offset \d+$/);
  assert.ok(cut.frames.length >= 1 && !cut.error);
  assert.equal(posts.length, 11);
  const refreshed = page.waitForResponse("**/api/work/status");
  await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
  await refreshed;
  await check(11, "61 62 63");
  const next = {documentId: boot.documentId, revision: boot.revision + 1};
  assert.equal(await page.evaluate(change => workspace.update(change), next), true);
  assert.equal(await page.getByLabel("Frame bytes").count(), 0);
  assert.equal(await raw.textContent(), "");
  await choose(capture(172));
  await open.click();
  await page.getByText(/The capture document changed/).waitFor();
  assert.equal(posts.at(-1).event.revision, next.revision);
  assert.equal(posts.at(-1).reply.status, 409);
  assert.equal(await raw.textContent(), "");
  assert.equal(await page.getByLabel("Frame bytes").count(), 0);
  await page.evaluate(() => workspace.destroy());
  assert.equal(await file.count(), 0);
  await page.keyboard.press("F10");
  assert.equal(posts.length, 12);
  assert.deepEqual(errors, []);
});
