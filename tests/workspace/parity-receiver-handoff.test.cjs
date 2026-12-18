"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Receivers reviews the latest drive, retries on release and forgets a closed screen", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_receiver_handoff"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const end = once(app, "close");
  t.after(async () => {
    app.stdin.end();
    assert.equal((await end)[0], 0);
  });
  const responses = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.setDefaultTimeout(8000);
  const errors = [];
  const decisions = [];
  let release = false;
  let country = "US";
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (![home, "/api/work/commands", "/api/work/invoke"].includes(path) &&
        !path.startsWith("/work/assets/")) return route.abort();
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([name]) =>
      ["x-workspace-document", "x-workspace-refresh", "content-type", "x-csrf-token",
        "x-workspace-confirm", "x-workspace-decision"].includes(name)));
    app.stdin.write(JSON.stringify({path, headers, method: req.method(), data: req.postData(),
      release, country}) + "\n");
    release = false;
    const answer = await responses.next();
    assert.ok(!answer.done, "Workspace client closed early");
    const reply = JSON.parse(answer.value);
    if (headers["x-workspace-decision"]) decisions.push(reply.status);
    await route.fulfill(reply);
  });

  const panel = page.getByRole("region", {name: "Receiver drive", exact: true});
  const status = panel.getByRole("status");
  const message = text => status.filter({hasText: text}).waitFor();
  const mesh = panel.getByLabel("Mesh", {exact: true});
  const planes = panel.getByLabel(/Include aircraft/);
  const check = panel.getByRole("button", {name: "Check drive sources"});
  const request = panel.getByRole("button", {name: /^(Request|Retry) receiver drive/});
  const cancel = panel.getByRole("button", {name: "Cancel receiver drive"});
  const dialog = page.locator("dialog[open]");
  const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
  async function review() {
    await request.press("Enter");
    await dialog.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  }
  async function queue(expected) {
    await check.press("Enter");
    await message(/Waiting for receiver release/);
    await review();
    assert.match(await dialog.innerText(), /Replace the waiting choice/);
    await confirm.click();
    await message(/Closing this screen/);
    assert.ok((await panel.innerText()).includes("Waiting choice · " + expected));
  }

  await page.goto(origin + home);
  assert.ok(await mesh.isChecked());
  assert.ok(!await planes.isChecked());
  await check.press("Enter");
  await message(/Ready for review · Mesh$/);
  await review();
  assert.doesNotMatch(await dialog.innerText(), /rtl_adsb/);
  await page.keyboard.press("Escape");
  await message(/Cancelled or refused/);
  assert.deepEqual(decisions, []);

  await planes.press("Space");
  assert.ok(await request.isDisabled());
  await check.click();
  await message(/Mesh \+ Aircraft/);
  await review();
  assert.match(await dialog.innerText(), /automatically with rtl_adsb/);
  await confirm.click();
  await message(/Recording locally/);
  await check.click();
  await panel.getByText(/Aircraft recorded · 1/).waitFor();
  assert.match(await panel.innerText(), /Aircraft · Listening/);
  assert.match(await panel.innerText(), /Mesh · Pending/);
  await cancel.press("Enter");
  await message(/stopped and saved locally/);

  await page.reload();
  await queue("Mesh");
  await planes.check();
  await queue("Mesh + Aircraft");
  release = true;
  country = "CA";
  await check.click();
  await message(/Sources changed/);
  await review();
  country = "US";
  await confirm.click();
  await message(/Cancelled or refused/);
  await page.locator("#command-announcement").filter({hasText: /sources changed/}).waitFor();
  assert.deepEqual(decisions, [200, 200, 200, 409]);

  await check.click();
  await message(/Receiver released/);
  assert.match(await request.innerText(), /Retry/);
  await review();
  await confirm.click();
  await message(/Recording locally/);
  await cancel.click();
  await message(/stopped and saved locally/);
  await mesh.uncheck();
  await queue("Aircraft");
  await cancel.click();
  await message(/Request cancelled/);
  await mesh.check();
  await planes.uncheck();
  await queue("Mesh");
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
  release = true;
  await page.reload();
  await check.click();
  await message(/Ready for review · Mesh$/);
  assert.ok(await cancel.isDisabled());
  assert.doesNotMatch(await panel.innerText(), /Retry|Waiting choice/);
  assert.deepEqual(decisions, [200, 200, 200, 409, 200, 200, 200]);
  assert.deepEqual(errors, []);
});
