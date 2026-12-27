"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");

const origin = "https://workspace.invalid";
const inventory = origin + "/work/devices/inventory";
const intent = "/api/broadcast/intent";

async function workspace(t) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_shell_access"], {
    windowsHide: true, stdio: ["pipe", "pipe", "inherit"]
  });
  const closed = once(app, "close");
  const errors = [];
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.deepEqual(await closed, [0, null]);
    assert.deepEqual(errors, []);
  });
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function send(message) {
    if (message) app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await replies.next();
    assert.ok(!reply.done);
    return JSON.parse(reply.value);
  }
  const capture = Buffer.from(await send(), "base64");
  const context = await browser.newContext({serviceWorkers: "block"});
  context.setDefaultTimeout(6000);
  context.on("page", page => page.on("pageerror", error => errors.push(error.message)));
  await require("./workspace-route.cjs")(context, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) {
      errors.push(url.pathname);
      return route.abort();
    }
    const reply = await send({method: request.method(), path: url.pathname + url.search,
      headers: request.headers(), body: request.postData()});
    return route.fulfill(reply);
  });
  return {page: await context.newPage(), send, capture};
}

test("Inventory detaches from the toolbar and View, shares STOP ALL and re-docks", async t => {
  const app = await workspace(t);
  const {page} = app;
  await page.addInitScript(() => localStorage.setItem("cc.appearance.theme", "light"));
  await page.goto(inventory);
  const toolbar = page.locator("#tools button").filter({hasText: "Detach"});
  await toolbar.waitFor();
  assert.equal(await toolbar.isEnabled(), true, await toolbar.getAttribute("title"));
  const menu = name => page.getByRole("menuitem", {name, exact: true});
  async function detach(button) {
    const [child] = await Promise.all([page.waitForEvent("popup"), button.click()]);
    await child.locator("main #document").waitFor();
    assert.equal(await child.locator("body").getAttribute("data-theme"), "light");
    assert.equal(await child.locator("body").evaluate(el => getComputedStyle(el).colorScheme), "light");
    return child;
  }
  const child = await detach(toolbar);
  const actions = [() => child.locator(".ws-detach-bar .ws-danger").click(),
    () => child.keyboard.press("Control+Shift+F12"), () => page.locator("#stop-all").click()];
  for (const [index, act] of actions.entries()) {
    const [response] = await Promise.all([page.waitForResponse(origin + intent), act()]);
    assert.deepEqual(response.request().postDataJSON(), {verb: "stop_all"});
    assert.equal(response.status(), 409);
    const {error} = await response.json();
    assert.match(error, /Nothing was sent/);
    await page.locator("#presses").getByText("Press " + (index + 1)).first().waitFor({state: "attached"});
    const receipt = child.locator(".ws-detach-receipt");
    await receipt.filter({hasText: error}).waitFor();
    assert.equal(await receipt.textContent(), await page.locator("#stop-status").textContent());
    assert.doesNotMatch(await receipt.textContent(), /unknown|refused/i);
  }
  await child.getByRole("button", {name: "Re-dock"}).click();
  await page.locator("#document").waitFor();
  assert.equal(await page.locator("body").getAttribute("data-theme"), "light");
  await menu("View").click();
  await detach(menu("Detach"));
  await page.locator(".ws-detach-home button").click();
  await page.locator("#document").waitFor();
  await page.addInitScript(() => { window.open = null; });
  await page.reload();
  await toolbar.waitFor();
  assert.ok(await toolbar.isDisabled());
  await menu("View").click();
  const disabled = page.getByRole("menuitem", {name: /^Detach\b/});
  assert.equal(await disabled.getAttribute("aria-disabled"), "true");
});

test("Targets reads the current pool on each visit and reports a refused read", async t => {
  const app = await workspace(t);
  const {page, send} = app;
  await page.goto(inventory);
  const targets = page.locator("[data-list=targets]");
  const list = page.locator("#target-list");
  await targets.click();
  await list.getByText("0 targets in this session.", {exact: true}).waitFor();
  await page.locator("[data-list=devices]").click();
  await send({addTarget: true});
  await page.keyboard.press("ArrowRight");
  await list.getByText("1 target in this session.", {exact: true}).waitFor();
  await send({addTarget: true});
  await targets.click();
  await list.getByText("2 targets in this session.", {exact: true}).waitFor();
  await page.route(origin + "/api/targets/state", route => route.fulfill({status: 401}));
  await targets.click();
  await list.getByText("Target count unavailable.", {exact: true}).waitFor();
  assert.doesNotMatch(await list.innerText(), /2 targets/);
});

test("A session list chosen while the page starts stays chosen", async t => {
  const app = await workspace(t);
  const {page} = app;
  let reached, release;
  const asked = new Promise(resolve => { reached = resolve; });
  const held = new Promise(resolve => { release = resolve; });
  await page.route(origin + "/api/work/commands", async route => {
    reached();
    await held;
    await route.fallback();
  });
  await page.goto(inventory, {waitUntil: "domcontentloaded"});
  await asked;
  const files = page.locator("[data-list=files]");
  await files.click();
  release();
  await page.locator("#file-list .ws-empty").waitFor({state: "attached"});
  assert.equal(await files.getAttribute("aria-selected"), "true");
  assert.equal(await page.locator("#file-list").isVisible(), true);
  assert.equal(await page.locator("#device-list").isVisible(), false);
});

for (const change of ["viewer", "renew"]) {
  test("Files and tabs recheck access after " + change, async t => {
    const app = await workspace(t);
    const {page, send, capture} = app;
    await page.goto(origin + "/work/analyze/packets");
    const name = "operator-private.pcap";
    await page.getByLabel("Local capture").setInputFiles({name, mimeType: "application/octet-stream",
      buffer: capture});
    await page.getByRole("button", {name: "Open capture", exact: true}).click();
    const link = page.locator("#file-list a").filter({hasText: name});
    await link.waitFor({state: "attached"});
    const href = await link.getAttribute("href");
    await page.goto(origin + href);
    await page.locator("#tabs").getByText(name, {exact: false}).first().waitFor();
    const tabs = page.locator("#tabs");
    if (change === "viewer") {
      await page.goto(inventory);
      await page.locator("[data-list=files]").click();
      await link.waitFor();
    }
    const before = await tabs.textContent();
    await send({[change]: true});
    await page.reload();
    await page.locator("[data-list=files]").click();
    // Storage is pruned when the shell starts, so it is read only after the list is drawn.
    await page.locator("#file-list").getByText("No files opened in this session.").waitFor();
    assert.equal(await page.locator("#file-list a").count(), 0);
    assert.doesNotMatch(await page.evaluate(() => sessionStorage.getItem("workspace.files")), /operator-private/);
    assert.doesNotMatch(await tabs.textContent(), /operator-private/);
    if (change === "renew") assert.equal(await tabs.getByRole("tab").count(), 1);
    else assert.ok(!await page.evaluate(href => history.state.documents.some(d => d.href === href), href));
    assert.match(before, /operator-private/);
  });
}
