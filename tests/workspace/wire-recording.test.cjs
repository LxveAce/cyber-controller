"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const save = "capture-packets.saveOffline";
const read = "capture-packets.readSamples";

async function selectCommand(page, label) {
  await page.locator("main").focus();
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", {name: "Find a page or command"});
  await search.fill(label);
  assert.equal(await page.locator('.ws-palette [aria-selected="true"] .palette-name').textContent(), label);
  await search.press("Enter");
}

function pair(count) {
  const meta = {global: {"core:version": "1.2.6", "core:sample_rate": 8000,
    "core:datatype": "ci8"}, captures: [{"core:sample_start": 0}], annotations: []};
  return [
    {name: "tone.sigmf-meta", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(meta))},
    {name: "tone.sigmf-data", mimeType: "application/octet-stream", buffer: Buffer.alloc(count, 8)}
  ];
}

test("review and inspect saved inputs through the signed-in offline workspace", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_recording"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(client, "close");
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    client.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 720}});
  page.setDefaultTimeout(10000);
  const errors = [], posts = [];
  const origin = "http://localhost";
  let registry;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname + url.search;
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/capture/capture-packets", "/api/work/commands", "/api/work/invoke"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = req.headers();
    client.stdin.write(JSON.stringify({path, headers, method: req.method(), data: req.postData()}) + "\n");
    const reply = JSON.parse((await replies.next()).value);
    if (path === "/api/work/commands") registry = JSON.parse(reply.body);
    if (path === "/api/work/invoke") {
      const event = req.postDataJSON();
      if ([save, read].includes(event.id)) {
        posts.push({event, headers, status: reply.status, body: JSON.parse(reply.body)});
      }
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + "/work/capture/capture-packets");
  const panel = page.getByRole("region", {name: "Saved inputs"});
  await panel.waitFor();
  const boot = await page.evaluate(() => JSON.parse(document.querySelector("#workspace-config").textContent)[0]);
  assert.equal(boot.openFiles.length, 2);
  assert.ok(!registry.commands.some(c => c.id === "capture-packets.start"));
  assert.ok(await page.getByRole("button", {name: "Start capture", exact: true}).isDisabled());
  const raw = panel.getByLabel("Offline output");
  const status = panel.getByRole("status");
  async function check(text, id, count) {
    await status.filter({hasText: text}).waitFor();
    assert.equal(posts.length, count);
    const {event, headers, body} = posts.at(-1);
    assert.equal(event.id, id);
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.equal(event.registryRevision, registry.revision);
    assert.equal(headers["x-csrf-token"], boot.csrf);
    assert.deepEqual(JSON.parse(await raw.textContent()), body.result);
    assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), body.result);
    assert.ok(await raw.evaluate(el => el.compareDocumentPosition(el.nextElementSibling) &
      Node.DOCUMENT_POSITION_FOLLOWING));
    return body.result;
  }

  const input = panel.getByLabel("SigMF pair");
  const inspect = panel.getByRole("button", {name: "Inspect saved samples"});
  await input.setInputFiles(pair(3));
  await inspect.click();
  await panel.getByText("Could not inspect the selected pair.").waitFor();
  assert.equal(posts[0].status, 400);
  await input.setInputFiles(pair(6));
  await panel.getByText("Read only", {exact: true}).waitFor();
  await selectCommand(page, "Inspect saved samples");
  const small = await check(/3 samples/, read, 2);
  await input.setInputFiles(pair(14));
  await inspect.click();
  const larger = await check(/7 samples/, read, 3);
  assert.notEqual(small.sha256, larger.sha256);

  const button = panel.getByRole("button", {name: /Save offline recording/});
  const limit = panel.getByLabel("Frame limit");
  const bytes = panel.getByLabel("Payload byte limit");
  const dialog = page.locator("dialog[open]");
  const confirm = dialog.getByRole("button", {name: "Confirm"});
  await limit.fill("1");
  await button.click();
  await confirm.waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  assert.match(await dialog.innerText(), /WRITES.*PCAPNG/s);
  await limit.evaluate(el => {
    el.value = "2";
    el.dispatchEvent(new Event("input", {bubbles: true}));
  });
  await dialog.waitFor({state: "detached"});
  assert.equal(posts.length, 4);
  await selectCommand(page, "Save offline recording");
  await confirm.click();
  const first = await check(/Stopped · frame limit/, save, 6);
  assert.equal(first.frames, 2);
  assert.equal(first.omittedFrames, 1);
  await panel.getByLabel("Open capture").selectOption(boot.openFiles[1]);
  await panel.getByLabel("Merge with").selectOption(boot.openFiles[0]);
  await limit.fill("5");
  await bytes.fill("6");
  await button.click();
  await confirm.click();
  const merged = await check(/Stopped · byte limit/, save, 8);
  assert.equal(merged.sources[0].reportedDrops, "7");
  assert.notEqual(first.sha256, merged.sha256);
  assert.equal(merged.withheldBytes, 6);
  assert.deepEqual(posts.slice(3).map(p => p.status), [428, 428, 200, 428, 200]);
  for (const i of [5, 7]) {
    assert.deepEqual(posts[i].event, posts[i - 1].event);
    assert.equal(posts[i].headers["x-workspace-decision"], posts[i - 1].body.decision);
  }
  if (process.env.RECORDING_PROOF) await page.screenshot({path: process.env.RECORDING_PROOF});

  const changed = {documentId: boot.documentId, revision: boot.revision + 1};
  assert.equal(await page.evaluate(next => window.workspace.update(next), changed), true);
  assert.equal(await raw.textContent(), "");
  const stale = page.waitForResponse(response => response.url().endsWith("/api/work/invoke") &&
    response.request().postDataJSON().id === save);
  await button.click();
  assert.equal((await stale).status(), 409);
  await page.waitForLoadState("networkidle");
  assert.equal(posts.at(-1).status, 409);
  assert.ok(posts.at(-1).body.stale);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  await page.keyboard.press("Control+k");
  assert.equal(await page.locator(".ws-palette:visible").count(), 0);
  assert.equal(posts.length, 9);
  assert.deepEqual(errors, []);
});
