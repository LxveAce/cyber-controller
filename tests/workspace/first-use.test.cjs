"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const home = "/work/devices/inventory";
const legacy = "/reform?workspace=legacy";

async function until(check) {
  for (const end = Date.now() + 5000; !check(); await new Promise(done => setTimeout(done, 20))) {
    assert.ok(Date.now() < end, "Timed out: " + check);
  }
}

// A signed-in prerelease whose profile has not accepted the notice, in its own settings folder.
// STOP ALL and the existing pages never reach it: the page records them and answers here.
async function open(t, options = {}) {
  let chromium;
  try {
    ({chromium} = require("playwright-core"));
  } catch {
    t.skip("playwright-core is unavailable");
    return null;
  }
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_first_use"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(client, "close");
  t.after(async () => {
    client.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    client.stdin.write(JSON.stringify(message) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "The signed-in app ended before replying");
    return JSON.parse(line.value);
  }
  const context = await browser.newContext({serviceWorkers: "block",
    viewport: {width: 1280, height: 860}, ...options});
  const page = await context.newPage();
  page.setDefaultTimeout(10000);
  const seen = {stops: [], accepts: [], existing: [], policies: [], unexpected: [], errors: []};
  page.on("pageerror", error => seen.errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const address = url.pathname + url.search;
    if (url.origin !== origin) {
      seen.unexpected.push(request.url());
      return route.abort();
    }
    if (address === "/api/broadcast/intent") {
      seen.stops.push(JSON.parse(request.postData()));
      return route.fulfill({status: 200, contentType: "application/json",
        body: JSON.stringify({results: [], skipped_boards: []})});
    }
    if (address === legacy) {
      seen.existing.push(address);
      return route.fulfill({status: 200, contentType: "text/html",
        body: "<!doctype html><title>Existing pages</title>"});
    }
    if (!(address === home || address === "/api/first-run" ||
          url.pathname.startsWith("/work/assets/") || url.pathname.startsWith("/api/work/"))) {
      seen.unexpected.push(address);
      return route.abort();
    }
    const reply = await send({path: address, method: request.method(),
      headers: request.headers(), body: request.postData()});
    if (address === "/api/first-run") seen.accepts.push(reply.status);
    if (address === home) seen.policies.push(reply.headers["Content-Security-Policy"]);
    await route.fulfill(reply);
  });
  return {page, send, seen};
}

test("the notice holds every part of the workspace until it is accepted, and STOP ALL still works",
  async t => {
    const opened = await open(t);
    if (!opened) return;
    const {page, seen} = opened;
    await page.goto(origin + home);
    const notice = page.locator("#first-use");
    const status = page.locator("#first-use-status");
    await page.waitForFunction(() => document.getElementById("first-use")?.matches(":modal"));
    assert.match(await notice.innerText(), /Authorized use only/);
    if (process.env.FIRST_USE_PROOF) await page.screenshot({path: process.env.FIRST_USE_PROOF});
    assert.equal(await page.evaluate(() => document.activeElement.id), "first-use-text");
    // Nothing behind the notice takes the keyboard: not the menus, and Escape never closes it.
    await notice.evaluate(node => {
      window.noticeCloses = 0;
      node.addEventListener("close", () => ++window.noticeCloses);
    });
    for (const key of ["F10", "F6", "Escape", "Escape", "Control+k"]) {
      await page.keyboard.press(key);
      assert.equal(await notice.evaluate(node => node.matches(":modal") &&
        node.contains(document.activeElement)), true, key);
    }
    assert.equal(await page.evaluate(() => window.noticeCloses), 0);
    assert.equal(await page.locator("#popup").isHidden(), true);
    await page.locator("#first-use-stop").click();
    await until(() => seen.stops.length === 1);
    assert.match(await status.innerText(), /STOP ALL requested \(press 1\)/);
    await notice.getByText(/No boards reported/).waitFor({timeout: 3000});
    await page.keyboard.press("Control+Shift+F12");
    await page.waitForFunction(() => /press 2/.test(document.getElementById("first-use-status").textContent));
    await until(() => seen.stops.length === 2);
    assert.equal(await notice.evaluate(node => node.matches(":modal")), true);
    assert.deepEqual(seen.accepts, []);

    await page.getByRole("button", {name: "Accept", exact: true}).click();
    await notice.waitFor({state: "detached"});
    assert.deepEqual(seen.accepts, [200]);
    assert.equal(await page.evaluate(() => document.activeElement.tagName), "MAIN");
    assert.equal(await page.locator("dialog:modal").count(), 0);
    for (let step = 0; step < 60; step++) {
      await page.keyboard.press("Tab");
      if (await page.locator("#stop-all:focus").count()) break;
    }
    assert.equal(await page.locator("#stop-all:focus").count(), 1);
    await page.keyboard.press("Enter");
    await until(() => seen.stops.length === 3);
    await page.reload();
    await page.locator("#stop-all").waitFor();
    assert.equal(await notice.count(), 0);
    assert.deepEqual(seen.stops.map(stop => stop.verb), ["stop_all", "stop_all", "stop_all"]);
    // The page ran under the app's own policy: nonce scripts, inline styles allowed.
    assert.equal(seen.policies.length, 2);
    for (const policy of seen.policies) assert.match(policy, /script-src 'self' 'nonce-/);
    assert.deepEqual(seen.unexpected, []);
    assert.deepEqual(seen.errors, []);
  });

test("without any script, the notice still covers the workspace and the existing pages are a link away",
  async t => {
    const opened = await open(t, {javaScriptEnabled: false});
    if (!opened) return;
    const {page, send, seen} = opened;
    await page.goto(origin + home);
    const notice = page.locator("#first-use");
    assert.equal(await notice.isVisible(), true);
    const box = await notice.boundingBox();
    assert.deepEqual([box.x, box.y, box.width, box.height], [0, 0, 1280, 860]);
    await notice.getByRole("link", {name: "Open the existing pages"}).click();
    await page.waitForURL(origin + legacy);

    assert.equal(await send({accept: true}), 200);
    await page.goto(origin + home);
    assert.equal(await notice.count(), 0);
    await page.locator("header").getByRole("link", {name: "Existing pages", exact: true}).click();
    await page.waitForURL(origin + legacy);
    assert.deepEqual(seen.existing, [legacy, legacy]);
    assert.deepEqual(seen.stops, []);
    assert.deepEqual(seen.unexpected, []);
  });
