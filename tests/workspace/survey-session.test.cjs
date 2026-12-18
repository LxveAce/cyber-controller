"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

test("Evidence reviews, switches and follows a passive survey across navigation", async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_survey_session"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(server, "exit");
  t.after(async () => {
    server.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  async function app(request) {
    server.stdin.write(JSON.stringify(request) + "\n");
    const line = await lines.next();
    assert.ok(!line.done);
    return JSON.parse(line.value);
  }

  const origin = "http://localhost";
  const path = "/work/analyze/evidence";
  const invoke = "/api/work/invoke";
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  const errors = [], posts = [];
  let forwarded = false;
  page.setDefaultTimeout(8000);
  page.on("pageerror", e => errors.push(e.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, invoke, "/api/work/commands", "/api/work/query"].includes(url.pathname))) {
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["content-type", "x-csrf-token", "x-workspace-document", "x-workspace-decision",
        "x-workspace-confirm", "x-workspace-refresh"].includes(key)));
    if (forwarded) headers.forwarded = "for=192.0.2.1";
    const data = request.postData();
    const reply = await app({path: url.pathname, method: request.method(), headers, data});
    if (url.pathname === invoke && JSON.parse(data).id.startsWith("surveySession.")) {
      posts.push([JSON.parse(data).id, reply.status]);
    }
    await route.fulfill(reply);
  });

  const panel = page.getByRole("region", {name: "Passive survey", exact: true});
  const button = name => panel.getByRole("button", {name});
  const check = button("Check survey");
  const start = button(/^Start survey/);
  const change = button(/^Save drive and start survey/);
  const stop = button("Stop survey");
  const visible = text => panel.getByText(text, {exact: false}).first().waitFor();
  const review = page.locator("dialog[open]").filter({hasText: "WRITES"});
  const confirm = review.getByRole("button", {name: "Confirm", exact: true});
  const cancelled = review.getByRole("button", {name: "Cancel", exact: true});
  async function open() {
    await page.goto(origin + path);
    await visible("Detector connected");
    assert.ok(await start.isDisabled() && await stop.isDisabled());
    await check.click();
    await visible("Detector available");
    assert.deepEqual(posts.at(-1), ["surveySession.check", 200]);
  }

  await open();
  await visible("No usable fix");
  await visible("Tones on");
  await visible("Previous reports grant no access");
  await visible("alerts/recon/");
  await start.press("Enter");
  await review.waitFor();
  assert.ok(await cancelled.evaluate(el => el === document.activeElement));
  assert.match(await review.innerText(), /Board inputs 1 · detector links 1/);
  await cancelled.click();
  await visible("Cancelled or refused");
  assert.deepEqual(await app({input: "position"}), {survey: false, drive: false});
  await start.click();
  await page.locator("#command-announcement").filter({hasText: "Survey inputs changed"}).waitFor();
  assert.deepEqual(posts.at(-1), ["surveySession.start", 409]);
  await check.click();
  await visible("Tones off");
  await visible("Usable · trusted");
  await visible("alert from high");
  assert.deepEqual(await app({input: "drive"}), {survey: false, drive: true});
  await start.click();
  await page.locator("#command-announcement").filter({hasText: "active drive"}).waitFor();
  await check.click();
  await visible("is active");
  assert.ok(await start.isDisabled());
  await change.click();
  await review.waitFor();
  assert.match(await review.innerText(), /Save and stop drive/);
  await cancelled.click();
  await visible("Cancelled or refused");
  await check.click();
  await visible("is active");
  await change.click();
  await review.waitFor();
  assert.deepEqual(await app({input: "automatic"}), {survey: false, drive: true});
  await confirm.click();
  await page.locator("#command-announcement").filter({hasText: "automatic uploads"}).waitFor();
  assert.deepEqual(posts.at(-1), ["surveySession.switch", 409]);
  assert.deepEqual(await app({input: "local"}), {survey: false, drive: true});
  await change.click();
  await confirm.click();
  await visible("saved. Survey running");
  assert.deepEqual(posts.at(-1), ["surveySession.switch", 200]);
  assert.ok(await change.isHidden());
  await stop.click();
  await visible("Survey stopped. Report inputs released.");
  assert.deepEqual(posts.at(-1), ["surveySession.stop", 200]);
  await start.click();
  await confirm.click();
  await visible("Survey running. You can leave Evidence.");
  assert.deepEqual(posts.at(-1), ["surveySession.start", 200]);

  await page.goto("about:blank");
  assert.deepEqual(await app({input: "reports"}), {survey: true, drive: false});
  await open();
  await visible("2 processed · 1 from detectors");
  await visible("1 · limit 10000");
  await visible("2 saved · 0 missed");
  await app({input: "low"});
  await check.click();
  await visible("2 saved · 1 missed · 1 low space");
  await visible("2 · limit 10000");
  assert.doesNotMatch(await panel.innerText(), /02:00|private/);
  assert.deepEqual(await app({input: "stopAll"}), {survey: false, drive: false});
  await stop.click();
  await visible("Cancelled or refused");
  assert.deepEqual(posts.at(-1), ["surveySession.stop", 409]);
  await check.click();
  await visible("Survey stopped. Report inputs released.");
  assert.ok(await stop.isDisabled());
  forwarded = true;
  await check.click();
  await visible("Survey state unknown");
  assert.deepEqual(posts.at(-1), ["surveySession.check", 403]);
  assert.ok(await start.isDisabled());
  assert.deepEqual(errors, []);
});
