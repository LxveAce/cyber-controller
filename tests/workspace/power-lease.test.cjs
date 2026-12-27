"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("desktop sleep follows the reviewed duration and work scope in Receivers", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_power_lease"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exit = once(app, "close");
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.setDefaultTimeout(10000);
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const errors = [];
  const calls = [];
  const last = () => calls.at(-1);
  let deny = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || (!path.startsWith("/work/assets/") &&
        ![home, "/api/work/commands", "/api/work/invoke"].includes(path))) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["x-csrf-token", "content-type"].includes(key)));
    app.stdin.write(JSON.stringify({path, method: request.method(), data: request.postData(),
      headers, deny}) + "\n");
    const next = await replies.next();
    assert.ok(!next.done);
    const {flags, ...reply} = JSON.parse(next.value);
    if (path === "/api/work/invoke") {
      assert.ok(headers["x-csrf-token"]);
      calls.push({id: request.postDataJSON().id, status: reply.status, flags,
        result: JSON.parse(reply.body).result, confirmed: headers["x-workspace-confirm"]});
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Computer sleep", exact: true});
  const status = panel.getByRole("status");
  const minutes = panel.getByLabel(/Time limit in minutes/);
  const jobs = panel.getByLabel("Include tracked background jobs");
  const check = panel.getByRole("button", {name: "Check sleep request"});
  const start = panel.getByRole("button", {name: /Keep computer awake/});
  const cancel = panel.getByRole("button", {name: "Cancel sleep request"});
  const dialog = page.locator("dialog[open]");
  async function visible(pattern) {
    await status.filter({hasText: pattern}).waitFor();
    assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), last().result);
  }
  async function review(duration, include) {
    await start.press("Enter");
    await dialog.waitFor();
    assert.equal(last().status, 428);
    assert.equal(last().id, "receivers.sleep.enable");
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
    const text = await dialog.innerText();
    assert.ok(text.includes("WRITES") && text.includes(duration + " minutes"));
    assert.equal(text.includes("tracked background jobs"), include);
  }
  async function confirm(pattern) {
    await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await visible(pattern);
    assert.equal(last().confirmed, "true");
  }

  await panel.waitFor();
  const background = () => panel.evaluate(node => getComputedStyle(node).backgroundColor);
  const dark = await background();
  await check.click();
  await visible(/Off\./);
  assert.equal(last().id, "receivers.sleep.check");
  assert.ok(await cancel.isDisabled());
  await minutes.fill("121");
  assert.ok(await start.isDisabled());
  await minutes.fill("5");
  await jobs.uncheck();
  await review(5, false);
  await page.keyboard.press("Escape");
  await status.filter({hasText: /Cancelled or refused/}).waitFor();
  assert.ok(await start.evaluate(node => node === document.activeElement));
  assert.deepEqual(calls.map(row => row.status), [200, 428]);
  await review(5, false);
  await confirm(/Waiting for work.*Background jobs excluded.*300 seconds/);
  assert.deepEqual(last().flags, []);
  await cancel.press("Enter");
  await visible(/request cancelled/);
  assert.equal(last().id, "receivers.sleep.cancel");

  await minutes.fill("15");
  await jobs.check();
  await review(15, true);
  await confirm(/Windows accepted.*Tracked jobs · 1.*900 seconds/);
  assert.deepEqual(last().flags, [0x80000001]);
  assert.ok(await minutes.isDisabled() && await jobs.isDisabled());
  await page.reload();
  await panel.waitFor();
  await page.evaluate(() => window.localStorage.setItem("cc.appearance.theme", "light"));
  await page.reload();
  await panel.waitFor();
  assert.notEqual(await background(), dark);
  const before = calls.length;
  for (const name of ["Tools", "Devices", "Receivers", "Check sleep request"]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  await visible(/Windows accepted.*900 seconds/);
  assert.equal(calls.length, before + 1);
  assert.equal(last().id, "receivers.sleep.check");
  assert.equal(await minutes.inputValue(), "15");
  await cancel.click();
  await visible(/request cancelled/);
  assert.deepEqual(last().flags, [0x80000001, 0x80000000]);

  deny = true;
  await page.emulateMedia({forcedColors: "active"});
  await page.setViewportSize({width: 512, height: 384});
  await minutes.fill("7");
  await review(7, true);
  await confirm(/Windows denied/);
  assert.ok(await cancel.isDisabled());
  assert.deepEqual(last().flags, [0x80000001, 0x80000000, 0x80000001]);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  assert.deepEqual(errors, []);
});
