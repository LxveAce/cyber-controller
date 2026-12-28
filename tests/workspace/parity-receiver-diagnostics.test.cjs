"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("Receivers reviews two clocks, keeps cancelled values and rejects a superseded report", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const server = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_receiver_diagnostics"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "exit");
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  const errors = [];
  const writes = [];
  t.after(async () => {
    await browser.close();
    server.stdin.end();
    assert.equal((await closed)[0], 0);
    assert.deepEqual(errors, []);
  });

  const origin = "https://workspace.invalid";
  const page = await browser.newPage({serviceWorkers: "block", hasTouch: true});
  page.setDefaultTimeout(10000);
  page.on("pageerror", error => errors.push(error.message));
  let remeasure = false;
  let temporary = false;
  let delay, dropReply = false;
  const reads = [];
  let oldReport;
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (!path.startsWith("/work/assets/") && !["/work/devices/receivers", "/api/work/invoke",
      "/api/work/commands", "/api/work/query"].includes(path)) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["x-csrf-token", "content-type"].includes(key)));
    const confirmed = !!headers["x-workspace-decision"];
    server.stdin.write(JSON.stringify({path, method: request.method(), data: request.postData(),
      headers, remeasure: remeasure && path === "/api/work/invoke",
      temporary: confirmed && temporary}) + "\n");
    if (path === "/api/work/invoke") remeasure = false;
    const line = await lines.next();
    assert.ok(!line.done);
    const reply = JSON.parse(line.value);
    if (confirmed) {
      writes.push(reply.status);
      if (dropReply) return route.abort();
    }
    if (path === "/api/work/invoke") assert.doesNotMatch(reply.body, /private-/);
    if (path === "/api/work/invoke" && request.postDataJSON().id === "receivers.diagnostics") {
      reads.push(request.postDataJSON().request.receiver);
      const result = JSON.parse(reply.body).result;
      if (result?.estimate === -13) oldReport = result;
      if (delay) {
        const wait = delay;
        delay = null;
        await wait();
      }
    }
    await route.fulfill(reply);
  });

  await page.goto(origin + "/work/devices/receivers");
  const panel = page.getByRole("region", {name: "Receiver diagnostics"});
  const refresh = panel.getByRole("button", {name: "Review cached reports"});
  const receiver = panel.getByLabel("Cached receiver");
  const replace = panel.getByRole("button", {name: /Replace correction.*WRITES/});
  const reset = panel.getByRole("button", {name: /Reset to 0 ppm.*WRITES/});
  const text = pattern => panel.locator("p").filter({hasText: pattern}).first().waitFor();
  const dialog = page.getByRole("dialog");
  const confirm = dialog.getByRole("button", {name: "Confirm"});
  async function review(button, from, to) {
    await button.press("Enter");
    await dialog.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    assert.match(await dialog.innerText(), new RegExp(from + " ppm to " + to + " ppm"));
  }
  await refresh.press("Enter");
  await text(/Choose a receiver/);
  assert.ok(await replace.isDisabled() && await reset.isDisabled());
  let release, arrived;
  const paused = new Promise(resolve => { arrived = resolve; });
  delay = () => new Promise(resolve => { release = resolve; arrived(); });
  await receiver.selectOption({index: 1});
  await paused;
  await receiver.selectOption({index: 2});
  await text(/Estimate 21 ppm/);
  const selected = await receiver.inputValue();
  const late = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
    r.request().postDataJSON().request.receiver !== selected);
  release();
  await (await late).finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await receiver.inputValue(), selected);
  assert.match(await panel.innerText(), /Estimate 21 ppm/);
  assert.deepEqual(writes, []);
  await receiver.press("ArrowUp");
  await text(/Estimate -13 ppm/);
  await text(/Passed.*Samples received/);
  await text(/6 readings/);
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Devices", "Receivers"]) {
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  }
  await page.getByRole("menuitem", {name: /^Replace correction/}).waitFor();
  assert.equal(await page.getByRole("menuitem", {name: /^Apply correction/}).count(), 0);
  await page.mouse.click(1, 1);
  await page.keyboard.press("Control+k");
  const search = page.getByRole("combobox", {name: "Find a page or command"});
  await search.fill("receivers.diagnostics.replace");
  await search.press("Enter");
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /0 ppm to -13 ppm/);
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  assert.deepEqual(writes, []);
  await review(replace, 0, -13);
  await page.keyboard.press("Escape");
  await text(/cancelled/i);
  await text(/Current 0 ppm/);
  assert.deepEqual(writes, []);
  await refresh.press("Enter");
  await text(/Estimate -13 ppm/);
  await review(replace, 0, -13);
  await confirm.press("Space");
  await text(/Saved -13 ppm/);
  // A shell read sent before confirmation may arrive after the new correction.
  await page.evaluate(detail => document.querySelector("#document")
    .dispatchEvent(new CustomEvent("result", {detail})), oldReport);
  assert.ok(await replace.isDisabled());
  await text(/Current -13 ppm/);
  await review(reset, -13, 0);
  await dialog.getByRole("button", {name: "Cancel"}).press("Enter");
  await text(/cancelled/i);
  await refresh.press("Space");
  await text(/Current -13 ppm/);
  assert.deepEqual(writes, [200]);

  await receiver.press("ArrowDown");
  await text(/Estimate 21 ppm/);
  await review(replace, 0, 21);
  await confirm.click();
  await text(/Saved 21 ppm/);
  await review(reset, 21, 0);
  await confirm.click();
  await text(/Saved 0 ppm/);
  await receiver.press("ArrowUp");
  await text(/Current -13 ppm/);
  await review(reset, -13, 0);
  remeasure = true;
  await confirm.click();
  await text(/refused/i);
  assert.match(await page.locator("#command-announcement").innerText(), /Refused.*report changed/i);
  assert.deepEqual(writes, [200, 200, 200, 409]);
  await refresh.click();
  await text(/Estimate 16 ppm/);
  await text(/Current -13 ppm/);
  await review(replace, -13, 16);
  remeasure = true;
  await confirm.click();
  await text(/refused/i);
  await refresh.click();
  await text(/Estimate 16 ppm/);
  await text(/Current -13 ppm/);
  await review(reset, -13, 0);
  await confirm.click();
  await text(/Saved 0 ppm/);
  remeasure = true;
  await refresh.click();
  await text(/Estimate 16 ppm/);
  await review(replace, 0, 16);
  temporary = true;
  await confirm.click();
  await text(/Temporary until the app closes.*16 ppm/);
  assert.deepEqual(writes, [200, 200, 200, 409, 409, 200, 200]);
  temporary = false;
  dropReply = true;
  const before = reads.length;
  await reset.tap();
  await dialog.waitFor();
  await confirm.tap();
  await text(/Current 0 ppm/);
  assert.equal(reads.length, before + 1);
  assert.equal(reads.at(-1), await receiver.inputValue());
  assert.equal(writes.length, 8);
  assert.ok(await replace.isDisabled() && await reset.isDisabled());
});
