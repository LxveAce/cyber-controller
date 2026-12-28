"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const home = "/work/capture/listen";
const list = "listen.recordings", play = "listen.previewAudio", save = "listen.exportClip";

test("Listen reads, plays and saves only the reviewed range in the signed-in shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"
  ]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_audio"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "close");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1440, height: 960}});
  page.setDefaultTimeout(8000);
  const errors = [], posts = [];
  page.on("pageerror", e => errors.push(e.message));
  let registry, remote = false, queue = Promise.resolve();
  await page.addInitScript(() => {
    window.framesPlayed = [];
    const start = AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start = function (...args) {
      window.framesPlayed.push(this.buffer.length);
      return start.apply(this, args);
    };
  });
  await page.route("**/*", async route => {
    const req = route.request();
    const {origin: host, pathname, search} = new URL(req.url());
    const path = pathname === "/api/work/describe" ? pathname + search : pathname;
    if (host !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", "/api/work/invoke", "/api/work/describe?page=listen"].includes(path))) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const input = {path, method: req.method(), headers};
    if (remote) headers["X-Forwarded-For"] = "192.0.2.1";
    if (path === "/api/work/invoke") input.json = req.postDataJSON();
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(input) + "\n");
      const line = await lines.next();
      assert.ok(!line.done);
      const reply = JSON.parse(line.value);
      if (path === "/api/work/commands") registry = JSON.parse(reply.body);
      if (input.json && !["listen.discover", "listen.watch"].includes(input.json.id)) {
        posts.push({headers, event: input.json, code: reply.status, body: JSON.parse(reply.body)});
      }
      await route.fulfill(reply);
    });
    await queue;
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Recorded audio"});
  const button = name => panel.getByRole("button", {name, exact: true});
  const status = panel.getByRole("status");
  const raw = page.locator("#work-raw");
  const end = panel.getByLabel("End sample (exclusive)");
  const exportButton = button("Export clip · WRITES");
  const dialog = page.getByRole("dialog");
  const boot = await page.evaluate(() =>
    JSON.parse(document.getElementById("workspace-config").textContent)[0]);
  await panel.waitFor();
  await page.getByRole("region", {name: "Live listening"}).getByRole("status")
    .filter({hasText: "No RTL-SDR"}).waitFor();
  async function keyboard(id) {
    await page.locator("main").focus();
    await page.keyboard.press("Control+k");
    const search = page.getByRole("combobox", {name: "Find a page or command"});
    await search.fill(id);
    await search.press("Enter");
  }
  async function check(id, count) {
    assert.equal(posts.length, count);
    const {headers, event, code, body} = posts.at(-1);
    assert.equal(code, 200);
    assert.equal(event.id, id);
    assert.equal(headers["x-csrf-token"], boot.csrf);
    assert.equal(event.registryRevision, registry.revision);
    assert.equal(event.revision, boot.revision);
    assert.equal(event.documentId, boot.documentId);
    assert.deepEqual(JSON.parse(await raw.textContent()), body.result);
    assert.ok(await raw.evaluate((node, summary) => !node.hidden &&
      node.getBoundingClientRect().bottom <= summary.getBoundingClientRect().top,
      await status.elementHandle()));
    return body.result;
  }
  await page.locator(".ws-raw-toggle").click();
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Capture", "Listen", "List recordings"]) {
    await page.getByRole("menuitem", {name, exact: true}).focus();
    await page.keyboard.press("Enter");
  }
  await status.filter({hasText: "2 recordings"}).waitFor();
  const choices = await check(list, 1);
  assert.equal(choices.withheld, 0);
  const select = panel.getByRole("combobox", {name: "Recording", exact: true});
  await select.selectOption(choices.recordings.find(item => item.format === "SigMF").record);
  await panel.getByRole("combobox", {name: "Decoder"}).selectOption("am");
  await end.fill("5000");
  await keyboard(play);
  await status.filter({hasText: "5000 frames"}).waitFor();
  const first = await check(play, 2);
  assert.equal(first.missing, 0);
  await end.fill("9000");
  await button("Play selection").click();
  await status.filter({hasText: "120 missing"}).waitFor();
  const second = await check(play, 3);
  assert.equal(second.frames, 9000);
  assert.deepEqual(second.gaps, [{at: 6000, missing: 120}]);
  assert.notEqual(first.pcm16, second.pcm16);
  assert.deepEqual(await page.evaluate(() => window.framesPlayed), [5000, 9000]);

  const endpoint = await end.elementHandle();
  await keyboard(save);
  await dialog.getByText("Confirm", {exact: true}).waitFor();
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  assert.match(await dialog.innerText(), /WRITES/);
  await endpoint.evaluate(node => {
    node.value = "8500";
    node.dispatchEvent(new Event("input", {bubbles: true}));
  });
  await dialog.waitFor({state: "hidden"});
  assert.equal(posts.length, 4);
  for (const [limit, count] of [[5000, 6], [9000, 8]]) {
    await end.fill(String(limit));
    await exportButton.click();
    await dialog.getByText("Confirm", {exact: true}).click();
    await status.filter({hasText: "Saved " + limit + " samples"}).waitFor();
    const clip = await check(save, count);
    assert.equal(posts.at(-2).code, 428);
    assert.deepEqual(posts.at(-2).event, posts.at(-1).event);
    assert.equal(clip.samples, limit);
    assert.equal(clip.missing, limit === 5000 ? 0 : 120);
  }
  if (process.env.WIRE_AUDIO_PROOF) await page.screenshot({path: process.env.WIRE_AUDIO_PROOF});
  await select.selectOption(choices.recordings.find(item => item.format === "WAV").record);
  await panel.getByLabel("Start sample").fill("100");
  await end.fill("600");
  await button("Play selection").click();
  await status.filter({hasText: "500 frames"}).waitFor();
  assert.equal((await check(play, 9)).missing, null);
  remote = true;
  for (const control of [button("List recordings"), button("Play selection"), exportButton]) {
    const denied = page.waitForResponse(response => response.url().endsWith("/api/work/invoke") &&
      response.request().postDataJSON().id !== "listen.watch");
    await control.click();
    assert.equal((await denied).status(), 403);
    await status.filter({hasText: /Refused/}).waitFor();
  }
  remote = false;
  assert.deepEqual(posts.slice(9).map(post => post.event.id), [list, play, save]);
  await page.evaluate(boot => window.workspace.update({
    documentId: boot.documentId, revision: boot.revision + 1
  }), boot);
  await button("List recordings").click();
  await status.filter({hasText: "1 unavailable"}).waitFor();
  assert.equal(JSON.parse(await raw.textContent()).withheld, 1);
  const stale = page.waitForResponse(response => response.url().endsWith("/api/work/invoke") &&
      response.request().postDataJSON().id !== "listen.watch");
  await exportButton.click();
  assert.equal((await stale).status(), 409);
  assert.equal(posts.length, 14);
  assert.equal(posts.at(-1).code, 409);
  await button("List recordings").evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await panel.count(), 0);
  assert.equal(posts.length, 14);
  assert.deepEqual(errors, []);
});
