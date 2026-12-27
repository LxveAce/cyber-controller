"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Live notices change on the same drive through the Notifications shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const page = await browser.newPage({offline: true, serviceWorkers: "block"});
  page.setDefaultTimeout(8000);
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_alert_switch"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  t.after(async () => {
    await page.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  let queue = Promise.resolve();
  function send(item) {
    queue = queue.then(async () => {
      app.stdin.write(JSON.stringify(item) + "\n");
      const line = await replies.next();
      assert.ok(!line.done);
      return JSON.parse(line.value);
    });
    return queue;
  }

  const origin = "http://localhost";
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      name.startsWith("x-workspace-") || name === "x-csrf-token" || name === "content-type"));
    const reply = await send({path: url.pathname + url.search, headers,
      data: request.postData(), method: request.method()});
    if (url.pathname === "/api/work/invoke") {
      const {id, request: data} = request.postDataJSON();
      if (id.startsWith("driveNotices.")) calls.push({id, mode: data.mode, status: reply.status});
    }
    await route.fulfill(reply);
  });

  const panel = page.getByRole("region", {name: "Live drive notices", exact: true});
  const check = panel.getByRole("button", {name: "Check live notices", exact: true});
  const change = panel.getByRole("button", {name: "Change live notices · WRITES", exact: true});
  const select = panel.getByRole("combobox", {name: "Notice delivery", exact: true});
  const status = panel.getByRole("status", {name: "Live notice status"});
  const dialog = page.locator("body > dialog[open]");
  const cancel = dialog.getByRole("button", {name: "Cancel", exact: true});
  const confirm = dialog.getByRole("button", {name: "Confirm", exact: true});
  const shown = text => status.filter({hasText: text}).waitFor();
  async function choose(mode) {
    await select.selectOption(mode);
    await change.press("Enter");
    await dialog.waitFor();
    assert.ok(await cancel.evaluate(el => el.ownerDocument.activeElement === el));
    assert.match(await dialog.innerText(), /next item processed on this drive/);
  }
  async function sample(n, count) {
    const result = await send({sample: n});
    assert.equal(result.count, count);
    await check.click();
    await panel.getByText(n + " observations · " + count + " recorded alerts · " +
      (2 * n) + " evidence records saved during this run", {exact: true}).waitFor();
    await shown(result.record);
    return result.record;
  }

  assert.equal((await replies.next()).value, "ready");
  await page.goto(origin + "/work/settings/notifications");
  await page.getByRole("region", {name: "Drive alert policy", exact: true})
    .getByText("Drive preferences loaded.", {exact: true}).waitFor();
  assert.ok(await panel.isVisible());
  assert.ok(await change.isDisabled());
  const record = await sample(1, 2);
  assert.equal(await select.inputValue(), "all");
  await choose("local");
  await page.keyboard.press("Escape");
  await shown("Cancelled or refused");
  assert.equal(calls.at(-1).status, 428);
  assert.equal(await sample(2, 4), record);
  await choose("local");
  await confirm.press("Enter");
  await shown("External detector notices detached by choice");
  assert.equal(await sample(3, 5), record);
  await choose("paused");
  await confirm.click();
  await shown("All notices paused by choice");
  assert.equal(await sample(4, 5), record);
  await choose("all");
  await confirm.click();
  await shown("Local and external detector notices enabled");
  assert.equal(await sample(5, 7), record);
  await panel.getByText("0 dropped · 0 watch errors including 0 missed evidence records").waitFor();
  assert.deepEqual(calls.filter(c => c.id === "driveNotices.apply" && c.status === 200)
    .map(c => c.mode), ["local", "paused", "all"]);

  const hours = page.getByRole("region", {name: "Quiet hours", exact: true});
  await hours.getByLabel("Use quiet hours").check();
  await hours.getByRole("button", {name: /Save quiet hours/}).click();
  await confirm.click();
  await hours.getByText("Quiet hours saved.").waitFor();
  const until = /Quiet hours on until 2026-01-06 06:00$/;
  const notices = page.locator("section:has(> h2:text-is('Notices'))");
  const scheduled = notices.getByText("Quiet hours until 2026-01-06 06:00", {exact: true});
  await scheduled.waitFor();
  await notices.getByRole("button", {name: /Quiet detections for 10 minutes/}).waitFor();
  assert.equal(await page.locator('[data-command="notifications.resume"]').count(), 0);
  await check.click();
  await panel.getByText(until).waitFor();
  await page.goto(origin + "/work/capture/drive");
  await page.getByText(/Detection alerts quiet.*Quiet hours on until 2026-01-06 06:00$/).waitFor();
  await page.goto(origin + "/work/settings/notifications");
  await page.getByText("Preferences loaded.", {exact: true}).waitFor();
  await scheduled.waitFor();
  await notices.getByRole("button", {name: /Quiet detections for 10 minutes/}).waitFor();
  assert.equal(await page.locator('[data-command="notifications.resume"]').count(), 0);
  await check.click();
  await shown(record);
  await choose("local");
  assert.equal((await send({finish: true})).state, "stopped");
  await confirm.click();
  await shown("Cancelled or refused");
  assert.equal(calls.at(-1).status, 409);
  await check.press("Enter");
  await shown("No active recording");
  assert.ok(await select.isDisabled());
  assert.ok(await change.isDisabled());
});
