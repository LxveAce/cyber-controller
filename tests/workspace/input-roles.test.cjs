"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {readFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const site = "https://workspace.invalid";
const home = "/work/devices/receivers";
const invoke = "/api/work/invoke";

test("Review synthetic input, cancel, save, then recheck changed reader roles", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_input_roles"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce"});
  page.on("pageerror", error => errors.push(error.message));
  let stage = "idle", writes = 0;
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin, pathname: path} = new URL(request.url());
    if (origin !== site || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", invoke].includes(path))) return route.abort();
    const headers = request.headers();
    if (headers["x-workspace-decision"]) writes++;
    app.stdin.write(JSON.stringify({path, headers, stage, body: request.postData()}) + "\n");
    const line = await replies.next();
    assert.ok(!line.done);
    await route.fulfill(JSON.parse(line.value));
  });
  await page.goto(site + home);
  const panel = page.getByRole("region", {name: "Survey input roles"});
  const review = panel.getByRole("button", {name: "Review input roles"});
  const save = panel.getByRole("button", {name: "Save listener choices · WRITES"});
  const plan = panel.getByRole("combobox", {name: "Listener plan"});
  const adapter = panel.getByRole("combobox", {name: "Optional adapter"});
  const samples = panel.getByRole("textbox", {name: "Synthetic observations"});
  const load = panel.getByRole("textbox", {name: "CPU samples"});
  const link = panel.getByRole("link", {name: "Download survey report"});
  const dialog = page.getByRole("dialog");
  const confirm = dialog.getByRole("button", {name: "Confirm"});
  const cancel = dialog.getByRole("button", {name: "Cancel"});

  async function submit(button, expected = 200) {
    const sent = page.waitForResponse(site + invoke);
    await button.press("Enter");
    const response = await sent;
    assert.equal(response.status(), expected);
    const result = (await response.json()).result;
    if (expected === 200) {
      await panel.getByText(/review complete|choices saved/i).first().waitFor();
      assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), result);
    }
    return result;
  }

  async function report(omitted, band) {
    const ready = page.waitForEvent("download");
    await link.click();
    const file = await ready;
    assert.equal(file.suggestedFilename(), "synthetic-survey.json");
    const data = JSON.parse(await readFile(await file.path(), "utf8"));
    assert.equal(data.omitted, omitted);
    assert.equal(data.records[0].band, band);
    assert.equal(data.synthetic, true);
  }

  await review.waitFor();
  assert.ok(await save.isDisabled());
  await samples.fill("beacon 20 7 2412 -48\nbroken");
  await load.fill("8");
  const first = await submit(review);
  assert.equal(first.work.length, 2);
  assert.match(await panel.innerText(), /Direct desktop/);
  assert.match(await panel.innerText(), /Temporary tuning.*unavailable/is);
  assert.match(await panel.innerText(), /1 omitted/);
  await report(1, "2.4");
  await samples.fill("response 21 3 5180 -72");
  await load.fill("80");
  assert.equal(await link.count(), 0);
  await submit(review);
  assert.match(await panel.innerText(), /Lost coverage.*5, 6 GHz/is);
  await report(0, "5");

  await plan.selectOption("flock");
  await adapter.selectOption("wifi1");
  await load.fill("");
  await submit(review);
  await submit(save, 428);
  await dialog.waitFor();
  assert.ok(await cancel.evaluate(node => document.activeElement === node));
  assert.match(await dialog.innerText(), /flock.*wifi1/i);
  await cancel.press("Enter");
  await dialog.waitFor({state: "hidden"});
  assert.equal(writes, 0);
  const pending = await submit(review);
  assert.deepEqual(pending.saved, {plan: "balanced", adapter: "auto"});
  await submit(save, 428);
  await submit(confirm);
  assert.equal(writes, 1);
  await plan.selectOption("balanced");
  await adapter.selectOption("auto");
  const again = await submit(review);
  assert.deepEqual(again.saved, {plan: "flock", adapter: "wifi1"});
  await submit(save, 428);
  stage = "busy";
  await submit(confirm, 409);
  await panel.getByText(/refused/i).first().waitFor();
  const locked = await submit(review);
  assert.equal(locked.saved.adapter, "wifi1");
  assert.match(await panel.innerText(), /Drive/);
  assert.match(await panel.innerText(), /Pending.*balanced.*auto/is);
  assert.ok(await plan.isDisabled() && await adapter.isDisabled() && await save.isDisabled());

  stage = "loss";
  await submit(review);
  assert.match(await panel.innerText(), /Removed.*wifi2/is);
  assert.ok(await plan.isEnabled());
  await samples.fill("broken");
  await submit(review, 400);
  await panel.getByText(/refused/i).first().waitFor();
  assert.ok(await save.isDisabled());
  assert.equal(await link.count(), 0);
  await page.evaluate(() => window.workspace.destroy());
  assert.equal(await panel.count(), 0);
});
