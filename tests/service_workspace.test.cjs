"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs");
const path = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {withOfflinePage} = require("./workspace/headless.cjs");
const base = path.resolve(__dirname, "../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(base, name), "utf8");
const panel = JSON.parse(read("pages/devices/receivers/service.json"));
const ready = {version: "1.4.2", installed: true, operations: ["sweep"], owner: "user", missing_permissions: []};
const headless = {skip: !process.env.SERVICE_PROOF && !process.env.SERVICE_HEADLESS};

test("Receivers discovers the read and reviewed session commands together", () => {
  assert.equal(panel.extends, "receivers");
  assert.equal(panel.name, "service");
  const {bindings} = JSON.parse(read("handlers/route_service.json"));
  assert.deepEqual(bindings, panel.commands.map(c =>
    ({scope: c.page, id: c.id, handler: c.handler, classes: c.dangerClass})));
  assert.deepEqual(panel.commands.map(c => c.confirmation), ["none", "required"]);
  assert.deepEqual(panel.commands[1].roles, ["operator"]);
});

async function launch(t) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  return browser;
}

const check = page => page.getByRole("button", {name: "Check service", exact: true});
const report = page => page.getByRole("region", {name: "Radio service details"});
const change = page => page.getByRole("button", {name: /^(Connect|Disconnect) helper · WRITES$/});

test("offline keyboard, viewer, stale result and teardown", headless, async t => {
  const browser = await launch(t);
  const html = '<html lang="en" data-workspace data-theme="dark"><main id="document"></main></html>';
  const fixtures = {routes: {"GET /service": {body: {radioService: {
    ...ready, state: "ready", connected: false, desktop: ["adapters", "sweep"]
  }}}}};
  await withOfflinePage(browser, {}, {html, fixtures, mount() {}}, async (page, harness) => {
    for (const name of ["kit/tokens.css", "pages/devices/receivers.css"]) {
      await page.addStyleTag({content: read(name)});
    }
    for (const name of ["kit/routes.js", "pages/devices/receivers/service.js"]) {
      await page.addScriptTag({content: read(name)});
    }
    await page.evaluate(async ({harness, routes, panel}) => {
      routes.modules = [{slug: "receivers", page: "receivers", panels: [panel]}];
      const context = {documentId: "test", revision: 1, requests: {}, role: "viewer",
        registry: {reason: () => null},
        attempt: async () => ({state: "done", result: await (await harness.fetch("/service")).json()})};
      window.view = await WorkspaceRoutes.createRouter(routes).mountPage("receivers", null,
        document.getElementById("document"), context);
      window.update = changes => view.update({...context, ...changes});
    }, {harness, routes: JSON.parse(read("kit/routes.json")), panel});
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    await page.keyboard.press("Tab");
    assert.ok(await check(page).evaluate(node => node.matches(":focus-visible")));
    await page.keyboard.press("Enter");
    await report(page).getByText("1.4.2").waitFor();
    assert.ok(await change(page).isDisabled());
    await page.evaluate(() => update({revision: 2, role: "operator",
      attempt: () => new Promise(resolve => { window.finish = resolve; })}));
    await check(page).press("Space");
    await page.evaluate(() => {
      update({revision: 3, denied: true});
      finish({state: "done", result: {radioService: {state: "ready"}}});
    });
    assert.equal(await report(page).innerText(), "");
    assert.ok(await check(page).isDisabled());
    await page.evaluate(() => view.destroy());
    assert.equal(await check(page).count(), 0);
  });
});

test("real shell checks helper metadata, changes both sources and refuses lost access", headless, async t => {
  const browser = await launch(t);
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_route_service"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "close");
  t.after(() => app.stdin.end());
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop test client closed early");
    return JSON.parse(line.value);
  }
  const {html, assets} = await receive();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1440, height: 960}});
  page.setDefaultTimeout(8000);
  let description, refuse = false;
  const errors = [], replies = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const key = url.pathname;
    if (key === home) return route.fulfill({contentType: "text/html", body: html});
    if (Object.hasOwn(assets, key)) return route.fulfill({body: assets[key],
      contentType: key.endsWith(".css") ? "text/css" : "application/javascript"});
    if (!["/api/work/commands", "/api/work/invoke"].includes(key)) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      name.startsWith("x-workspace-") || name === "x-csrf-token"));
    const message = {headers, description, refuse};
    if (key === "/api/work/invoke") message.event = request.postDataJSON();
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) replies.push(reply);
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const body = report(page);
  for (const [input, expected, state] of [
    [null, "No local helper configured", "absent"],
    [{...ready, installed: false}, "Helper not installed", "missing"],
    [{...ready, version: "2.1"}, "Incompatible version. Requires 1.x", "incompatible"],
    [{...ready, operations: []}, "Helper does not support Wi-Fi sweeps", "unsupported"],
    [{...ready, missing_permissions: ["CAP_NET_RAW"]}, "CAP_NET_RAW", "denied"],
    [ready, "Ready", "ready"]
  ]) {
    description = input;
    await check(page).press("Enter");
    await body.getByText(expected, {exact: true}).waitFor();
    assert.equal(replies.at(-1).json.result.radioService.state, state);
    assert.equal(await change(page).isDisabled(), state !== "ready");
    assert.match(await body.innerText(), /Adapter checks, Wi-Fi sweeps/);
  }

  async function review(connected, deny = false) {
    await change(page).press("Space");
    const dialog = page.locator("dialog[open]");
    await dialog.getByText(/future Wi-Fi sweeps/).waitFor();
    assert.ok(await dialog.getByText("Cancel").evaluate(node => node === document.activeElement));
    assert.match(await dialog.innerText(), connected ? /Connect the local helper/ : /Disconnect the helper/);
    refuse = deny;
    await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  }

  await review(true);
  await page.getByText("Helper connected", {exact: true}).waitFor();
  assert.equal(replies.at(-1).json.result.radioService.connected, true);
  for (const value of ["1.4.2", "user", "None reported", "Local helper"]) {
    assert.ok((await body.innerText()).includes(value));
  }
  await change(page).evaluate(node => node.closest("section").scrollIntoView({block: "center"}));
  const proof = await page.screenshot();
  await review(false);
  await page.getByText("Direct desktop", {exact: true}).waitFor();
  assert.equal(replies.at(-1).json.result.radioService.connected, false);
  refuse = true;
  await check(page).press("Enter");
  await page.getByText(/Request cancelled or refused/).waitFor();
  assert.equal(replies.at(-1).status, 403);
  assert.equal(await body.innerText(), "");
  assert.ok(await change(page).isDisabled());
  refuse = false;
  await check(page).press("Space");
  await body.getByText("Ready", {exact: true}).waitFor();
  await review(true, true);
  await page.getByText(/Request cancelled or refused/).waitFor();
  assert.equal(await body.innerText(), "");
  assert.ok(await change(page).isDisabled());
  assert.deepEqual(replies.slice(-8).map(r => r.status), [428, 200, 428, 200, 403, 200, 428, 409]);
  assert.deepEqual(errors, []);
  app.stdin.end();
  assert.equal((await closed)[0], 0);
  if (process.env.SERVICE_PROOF) fs.writeFileSync(process.env.SERVICE_PROOF, proof, {flag: "wx"});
});
