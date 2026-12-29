"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const path = "/work/reports/sharing";
const invoke = "/api/work/invoke";

async function mount(t) {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_parity_radio_file_sharing"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  const errors = [], calls = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exit)[0], 0);
    assert.deepEqual(errors, []);
  });

  async function request(message) {
    app.stdin.write(JSON.stringify(message) + "\n");
    const line = await replies.next();
    assert.ok(!line.done);
    return JSON.parse(line.value);
  }

  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(8000);
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, invoke, "/api/work/commands"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      key.startsWith("x-workspace-") || ["content-type", "x-csrf-token"].includes(key)));
    const data = req.postData();
    const response = await request({path: url.pathname, method: req.method(), data, headers});
    if (url.pathname === invoke) {
      calls.push({event: JSON.parse(data), headers, status: response.status, ...JSON.parse(response.body)});
    }
    await route.fulfill(response);
  });
  await page.goto(origin + path);
  const panel = page.getByRole("region", {name: "Saved radio summaries"});
  await panel.waitFor();
  const [boot] = JSON.parse(await page.locator("#workspace-config").textContent());
  assert.ok(!boot.capabilities.fixture);
  const file = panel.getByRole("combobox", {name: "Recording and summary"});
  const destination = panel.getByRole("combobox", {name: "Share with"});
  const load = panel.getByRole("button", {name: "List saved summaries"});
  const review = panel.getByRole("button", {name: "Review summary"});
  const share = panel.getByRole("button", {name: /Queue summary .* SHARES/});
  const dialog = page.getByRole("dialog");
  const status = text => panel.getByRole("status").filter({hasText: text}).waitFor();
  const progress = () => request({progress: true});
  function last(id, code) {
    const call = calls.at(-1);
    assert.equal(call.event.id, "sharing." + id);
    assert.equal(call.status, code);
    assert.equal(call.event.documentId, boot.documentId);
    assert.equal(call.headers["x-csrf-token"], boot.csrf);
    return call;
  }
  async function list(total = 2) {
    await load.press("Enter");
    await status("Select a summary");
    const items = last("radioFiles", 200).result.summaries;
    assert.equal(await file.locator("option").count(), total);
    assert.equal(Object.keys(items).length, total);
    assert.deepEqual(await destination.locator("option").allTextContents(), ["WDG Wars", "Wardrift"]);
    assert.match(await panel.innerText(), /WiGLE does not accept/);
    return Object.fromEntries(Object.entries(items).map(([id, item]) => [item.family, id]));
  }
  async function preview(summary, service) {
    await file.selectOption(summary);
    await destination.selectOption(service);
    await review.press("Enter");
    await panel.locator("strong").waitFor();
    const call = last("radioReview", 200);
    assert.deepEqual(call.event.request, {summary, destination: service});
    const plan = call.result;
    assert.ok((await panel.innerText()).includes(plan.sha256));
    assert.deepEqual(JSON.parse(await page.locator("#work-raw").textContent()), plan);
    assert.equal(await share.isVisible(), !plan.reason);
    return plan;
  }
  async function open(plan) {
    await share.press("Enter");
    await dialog.waitFor();
    const call = last("radioQueue", 428);
    assert.equal(call.event.request.proof, plan.proof);
    const text = await dialog.innerText();
    assert.ok(text.includes(plan.sha256));
    assert.match(text, /SHARES/);
    assert.ok(text.includes(plan.destination === "wardrift" ? "Wardrift" : "WDG Wars"));
    assert.equal(await page.locator(":focus").textContent(), "Cancel");
  }
  async function confirm(code = 200) {
    await dialog.getByRole("button", {name: "Confirm"}).press("Enter");
    await status(code === 200 ? "Queued." : "Cancelled or refused");
    const call = last("radioQueue", code);
    assert.ok(call.headers["x-workspace-decision"]);
    assert.equal(call.headers["x-workspace-confirm"], "true");
    assert.equal(await share.isVisible(), false);
    return progress();
  }
  return {page, panel, list, preview, open, confirm, calls, file, load, destination, review, share,
    status, progress, request};
}

test("Sharing uses the saved summary and the receipt in the mounted workspace", async t => {
  const ui = await mount(t);
  const {page, panel, file, destination, review, share} = ui;
  const ids = await ui.list();
  await ui.load.focus();
  for (const control of [file, destination, review]) {
    await page.keyboard.press("Tab");
    assert.ok(await control.evaluate(node => node === document.activeElement));
  }

  await t.test("compressed aircraft, cancelled review and changed destination", async () => {
    const plan = await ui.preview(ids.Aircraft, "wdgwars");
    assert.match(await panel.innerText(), /5001 eligible .* 0 excluded/);
    await ui.open(plan);
    const count = ui.calls.length;
    await page.keyboard.press("Escape");
    await ui.status("Cancelled or refused");
    assert.equal(ui.calls.length, count);
    assert.equal((await ui.progress()).archives, 0);
    await ui.preview(ids.Aircraft, "wdgwars");
    await destination.selectOption("wardrift");
    assert.ok(!await share.isVisible());
    assert.ok(!(await panel.innerText()).includes(plan.sha256));
    await ui.open(await ui.preview(ids.Aircraft, "wdgwars"));
    assert.equal((await ui.confirm()).archives, 1);
    const uncertain = await ui.preview(ids.Aircraft, "wdgwars");
    assert.equal(uncertain.receipt, "unconfirmed");
    assert.match(await panel.innerText(), /Answered without confirming/);
    await ui.open(uncertain);
    assert.match(await page.getByRole("dialog").innerText(), /Sending again can make a second copy/);
    await page.keyboard.press("Escape");
    await ui.status("Cancelled or refused");
    assert.equal((await ui.progress()).archives, 1);
    await ui.open(await ui.preview(ids.Aircraft, "wdgwars"));
    assert.equal((await ui.confirm()).archives, 2);
    await ui.preview(ids.Aircraft, "wdgwars");
    assert.match(await panel.innerText(), /Accepted/);
  });

  await t.test("aircraft ages before confirmation and both batches", async () => {
    const plan = await ui.preview(ids.Aircraft, "wardrift");
    assert.match(await panel.innerText(), /1 older than 72 hours .* 1 undated/);
    await ui.open(plan);
    assert.deepEqual((await ui.confirm()).air, [5000, 1]);
    await ui.preview(ids.Aircraft, "wardrift");
    assert.match(await panel.innerText(), /5001 confirmed .* 0 unresolved/);
  });

  await t.test("node-reported positions and separate provider results", async () => {
    const plan = await ui.preview(ids.Mesh, "wdgwars");
    assert.match(await panel.innerText(), /4 eligible .* 98 excluded/);
    assert.match(await panel.innerText(), /97 lack a node-reported position/);
    await ui.open(plan);
    assert.equal((await ui.confirm()).placed, 4);
    await ui.preview(ids.Mesh, "wdgwars");
    assert.match(await panel.innerText(), /2 new or merged .* 1 already seen .* 1 refused/);
  });

  await t.test("missing positions and the unresolved suffix", async () => {
    const plan = await ui.preview(ids.Mesh, "wardrift");
    assert.match(await panel.innerText(), /97 eligible without positions/);
    await ui.open(plan);
    assert.deepEqual((await ui.confirm()).mesh, [100, 1]);
    const retry = await ui.preview(ids.Mesh, "wardrift");
    assert.match(await panel.innerText(), /100 confirmed .* 1 unresolved/);
    await ui.open(retry);
    assert.deepEqual((await ui.confirm()).mesh, [100, 1, 1]);
    await ui.preview(ids.Mesh, "wardrift");
    assert.match(await panel.innerText(), /101 confirmed .* 0 unresolved/);
    await page.setViewportSize({width: 640, height: 720});
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  });
});

test("a receipt arriving during consent invalidates the reviewed request", async t => {
  const ui = await mount(t);
  const ids = await ui.list();
  await ui.open(await ui.preview(ids.Mesh, "wardrift"));
  await ui.request({advance: true});
  assert.deepEqual((await ui.confirm(409)).mesh, []);
  assert.match(ui.calls.at(-1).error, /receipt changed/);
  await ui.preview(ids.Mesh, "wardrift");
  assert.match(await ui.panel.innerText(), /100 confirmed .* 1 unresolved/);
  const {recording} = await ui.request({another: true});
  await ui.list(3);
  assert.ok((await ui.file.innerText()).includes(recording));
  assert.ok(!await ui.share.isVisible());
  await ui.page.evaluate(() => window.workspace.destroy());
  assert.equal(await ui.panel.count(), 0);
});
