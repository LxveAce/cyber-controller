"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const command = "receivers.hardwareChanges";
const origin = "https://workspace.invalid";
const home = "/work/devices/receivers";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const child = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_hardware_changes"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(child, "exit");
  const lines = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1024, height: 768}});
  const calls = [];
  const errors = [];
  let stage, hold;
  t.after(async () => {
    hold?.resolve();
    await browser.close();
    child.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(10000);
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin: site, pathname: path} = new URL(request.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", "/api/work/invoke"].includes(path))) return route.abort();
    const body = request.postData();
    const event = path === "/api/work/invoke" && JSON.parse(body);
    if (event && event.id !== command) return route.abort();
    child.stdin.write(JSON.stringify({path, headers: request.headers(), body, stage}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, "Desktop closed before returning a report");
    const reply = JSON.parse(line.value);
    if (event) {
      calls.push({...event, ...JSON.parse(reply.body), status: reply.status});
      if (hold) await hold.promise;
    }
    await route.fulfill(reply);
  });
  await page.goto(origin + home);
  const panel = page.getByRole("region", {name: "Receiver changes"});
  const button = panel.getByRole("button", {name: "Check receiver changes"});
  const choice = panel.getByLabel("Driver recheck");
  await button.waitFor();
  async function check(input, expected = 200, viaPalette = false) {
    stage = input;
    const count = calls.length;
    if (viaPalette) {
      await page.keyboard.press("Control+k");
      const palette = page.getByRole("combobox", {name: "Find a page or command"});
      await palette.fill("Check receiver changes");
      await palette.press("Enter");
      await panel.getByRole("status").filter({hasText: /Removed/}).waitFor();
    } else {
      await button.press("Enter");
      await panel.locator('[aria-busy="false"]').waitFor({state: "attached"});
    }
    assert.equal(calls.length, count + 1);
    const call = calls.at(-1);
    assert.equal(call.status, expected);
    if (expected === 200) {
      assert.deepEqual(JSON.parse(await page.locator(".work-results pre").textContent()), call.result);
    }
    return call.result;
  }
  async function cancel(input, key) {
    stage = input;
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    hold = {promise, resolve};
    const done = page.waitForResponse(response => response.url().endsWith("/api/work/invoke"));
    const submitted = page.waitForRequest(req => req.url().endsWith("/api/work/invoke"));
    await button.click();
    await submitted;
    const cancel = panel.getByRole("button", {name: "Cancel wait"});
    await cancel.waitFor();
    if (key) await cancel.press(key);
    else await cancel.click();
    await panel.getByText(/Wait cancelled/).waitFor();
    resolve();
    await (await done).finished();
    hold = null;
  }
  return {page, panel, button, choice, calls, check, cancel};
}

test("Attachment history groups changes without duplicate announcements or lost focus", async t => {
  const {page, panel, button, check, cancel} = await mount(t);
  const notices = panel.getByRole("status");
  const history = panel.getByRole("article");
  await check("empty");
  assert.match(await panel.innerText(), /No receivers reported/);
  const {devices: [a, b]} = await check("both");
  assert.match(await notices.innerText(), /Attached/);
  assert.equal(await history.count(), 2);
  assert.equal(await button.evaluate(node => node === document.activeElement), true);
  const previous = await history.allInnerTexts();
  await check("both");
  assert.equal(await notices.textContent(), "");
  assert.deepEqual(await history.allInnerTexts(), previous);
  await check("gone", 200, true);
  assert.match(await notices.innerText(), /Removed/);
  assert.match(await history.filter({hasText: a.key}).innerText(), /Missing from inventory/);
  assert.doesNotMatch(await history.filter({hasText: b.key}).innerText(), /Removed/);
  await check("both");
  assert.match(await notices.innerText(), /Reattached/);
  const group = history.filter({hasText: a.key});
  assert.match(await group.innerText(), /Attached.*Removed.*Reattached/s);
  const before = await panel.locator("article").allInnerTexts();
  await cancel("empty", "Escape");
  await cancel("gone");
  assert.deepEqual(await history.allInnerTexts(), before);
  await check("expired", 409);
  assert.match(await panel.innerText(), /Stale/);
  assert.deepEqual(await history.allInnerTexts(), before);
  assert.equal(page.url(), origin + home);
});

test("Driver recheck distinguishes stalled, missing and recovered receivers", async t => {
  const {page, panel, choice, calls, check} = await mount(t);
  const {devices: [a, b]} = await check("both");
  await choice.press("ArrowDown");
  assert.equal(await choice.inputValue(), a.key);
  await check("fault");
  assert.equal(calls.at(-1).request.receiver, a.key);
  assert.match(await panel.innerText(), /Stalled.*driver did not recognize the Blog V4/s);
  assert.match(await panel.innerText(), /Last driver check/);
  await choice.selectOption(b.key);
  await check("fault");
  assert.equal(calls.at(-1).request.receiver, b.key);
  assert.match(await panel.innerText(), /No samples reported/);
  await choice.selectOption(a.key);
  await check("gone", 409);
  await page.locator("#command-announcement").filter({hasText: /Refused/}).waitFor();
  assert.match(await panel.innerText(), /Stale/);
  await choice.selectOption("");
  await check("gone");
  const group = panel.getByRole("article").filter({hasText: a.key});
  assert.match(await group.innerText(), /Missing from inventory.*Last driver check/s);
  await check("both");
  assert.match(await group.innerText(), /Recheck after attachment/);
  await choice.selectOption(a.key);
  const latest = await check("fixed");
  assert.equal(latest.devices[0].check.state, "samples");
  assert.match(await group.innerText(), /Samples received/);
  assert.match(await panel.getByRole("status").innerText(), /Samples received/);
  await check("expired", 409);
  assert.match(await panel.innerText(), /Stale/);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});
