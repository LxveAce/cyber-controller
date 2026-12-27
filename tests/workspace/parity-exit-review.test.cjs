"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

async function openDesktop(t) {
  const origin = "https://workspace.invalid";
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_exit_review"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function send(data) {
    app.stdin.write(JSON.stringify(data) + "\n");
    const next = await lines.next();
    assert.ok(!next.done);
    return JSON.parse(next.value);
  }
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(10000);
  const commands = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.addInitScript(() => {
    window.screenPermission = "denied";
    const query = navigator.permissions.query.bind(navigator.permissions);
    navigator.permissions.query = value => value.name === "screen-wake-lock"
      ? window.permission || Promise.resolve({state: window.screenPermission}) : query(value);
  });
  let held;
  function hold(id) {
    return new Promise(resolve => { held = {id, resolve}; });
  }
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || !(path.startsWith("/work/assets/") ||
        ["/work/settings/preferences", "/api/work/commands", "/api/work/invoke", "/api/work/describe"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      name.startsWith("x-workspace-") || ["content-type", "x-csrf-token"].includes(name)));
    const reply = await send({path: path + url.search, method: request.method(), headers, data: request.postData()});
    if (path === "/api/work/invoke") {
      assert.ok(headers["x-csrf-token"]);
      commands.push({event: request.postDataJSON(), status: reply.status,
        result: JSON.parse(reply.body).result, confirmed: headers["x-workspace-confirm"]});
      if (held?.id === request.postDataJSON().id) {
        await new Promise(resolve => { held.resolve(resolve); });
        held = null;
      }
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + "/work/settings/preferences");
  const panel = page.getByRole("region", {name: "Exit review"});
  const status = panel.getByRole("status");
  const dialog = page.getByRole("dialog");
  const last = () => commands.at(-1);
  const button = name => panel.getByRole("button", {name});
  const check = button("Review exit");
  const close = button("Save and exit");
  async function review() {
    await check.press("Enter");
    await status.filter({hasText: /Ready to review/}).waitFor();
    assert.equal(last().event.id, "preferences.reviewExit");
    const plan = last().result;
    const text = await panel.innerText();
    for (const value of [plan.sleep, ...plan.unsaved]) assert.ok(text.includes(value));
    return plan;
  }
  async function request(plan) {
    await close.press("Space");
    await dialog.waitFor();
    assert.equal(last().event.id, "preferences.saveAndExit");
    assert.equal(last().event.request.proof, plan.proof);
    assert.equal(last().status, 428);
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
    const message = await dialog.innerText();
    for (const value of ["WRITES", plan.sleep, ...plan.unsaved]) assert.ok(message.includes(value));
  }
  async function confirm(pattern) {
    await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await status.filter({hasText: pattern}).waitFor();
    assert.equal(last().confirmed, "true");
    return last();
  }
  return {page, hold, panel, status, check, close, last, commands, errors, review, request, confirm,
    change: change => send({change})};
}

test("Review shows background work and refuses an outdated desktop document", async t => {
  const ui = await openDesktop(t);
  await ui.change("busy");
  try {
    await ui.check.press("Enter");
    await ui.status.filter({hasText: /Finish or save/}).waitFor();
    assert.ok(await ui.close.isDisabled());
    assert.deepEqual(ui.last().result.work, ["Report export"]);
    assert.match(await ui.panel.innerText(), /Report export/);
    assert.match(await ui.panel.innerText(), /Screen wake lock denied/);
  } finally {
    await ui.change("finished");
  }
  await ui.review();
  await ui.page.evaluate(() => { window.screenPermission = "prompt"; });
  const count = ui.commands.length;
  await ui.close.press("Enter");
  await ui.status.filter({hasText: /permission changed/}).waitFor();
  assert.equal(ui.commands.length, count);
  assert.ok(await ui.close.isDisabled());
  await ui.change("revision");
  await ui.check.press("Enter");
  await ui.status.filter({hasText: /Reopen Preferences/}).waitFor();
  assert.equal(ui.last().status, 409);
  assert.ok(await ui.close.isDisabled());
  assert.equal((await ui.change("status")).closed, 0);
  assert.deepEqual(ui.errors, []);
});

test("Desktop Preferences keeps work on Escape, stale review and disk failure, then saves and exits", async t => {
  const ui = await openDesktop(t);
  await ui.page.route("**/api/broadcast/intent", route => route.fulfill({json: {}}));
  for (const button of [ui.check, ui.close]) {
    if (button === ui.close) await ui.review();
    await ui.page.evaluate(() => {
      window.permission = new Promise(resolve => { window.release = resolve; });
    });
    const count = () => ui.commands.filter(c => ["preferences.reviewExit", "preferences.saveAndExit"].includes(c.event.id)).length;
    const before = count();
    await button.press("Enter");
    await ui.page.keyboard.press("Control+Shift+F12");
    await ui.page.evaluate(() => { release({state: screenPermission}); window.permission = null; });
    await ui.page.waitForFunction(() => !document.querySelector('[aria-label="Exit review"] button').disabled ||
      !!document.querySelector("dialog[open]"));
    assert.equal(count(), before);
    assert.ok(await ui.close.isDisabled());
  }
  const checking = ui.hold("preferences.reviewExit");
  await ui.check.press("Enter");
  const release = await checking;
  await ui.page.keyboard.press("Control+Shift+F12");
  release();
  await ui.status.filter({hasText: /Cancelled or refused/}).waitFor();
  assert.ok(await ui.close.isDisabled());
  await ui.review();
  await ui.page.keyboard.press("Control+Shift+F12");
  assert.ok(await ui.close.isDisabled());
  const first = await ui.review();
  assert.equal(first.unsaved.length, 1);
  assert.match(first.sleep, /denied.*system sleep/i);
  await ui.request(first);
  const before = ui.commands.length;
  await ui.page.keyboard.press("Escape");
  await ui.status.filter({hasText: /Cancelled or refused/}).waitFor();
  assert.equal(ui.commands.length, before);
  assert.deepEqual(await ui.change("status"), {closed: 0, held: first.unsaved});
  assert.ok(await ui.check.evaluate(node => document.activeElement === node));

  await ui.request(await ui.review());
  const changed = await ui.change("second");
  assert.equal((await ui.confirm(/Cancelled or refused/)).status, 409);
  assert.ok(await ui.close.isDisabled());
  assert.deepEqual(await ui.change("status"), changed);

  await ui.page.evaluate(() => { window.screenPermission = "granted"; });
  const second = await ui.review();
  assert.deepEqual(second.unsaved, changed.held);
  assert.match(second.sleep, /permitted.*system sleep/i);
  assert.notEqual(first.proof, second.proof);
  await ui.request(second);
  const failure = await ui.confirm(/Save failed/);
  assert.deepEqual(failure.result.failed, first.unsaved);
  assert.ok((await ui.status.innerText()).includes(first.unsaved[0]));
  assert.deepEqual(await ui.change("retry"), {closed: 0, held: first.unsaved});
  await ui.request(await ui.review());
  const sent = ui.hold("preferences.saveAndExit");
  const pending = ui.confirm(/Close requested/);
  const finish = await sent;
  await ui.page.keyboard.press("Control+Shift+F12");
  finish();
  const success = await pending;
  assert.ok(success.result.closing);
  assert.deepEqual(await ui.change("status"), {closed: 1, held: []});
  assert.deepEqual(ui.errors, []);
});
