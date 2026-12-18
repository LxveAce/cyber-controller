"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {once} = require("node:events");
const {spawn} = require("node:child_process");
const {createInterface} = require("node:readline");
const {withOfflinePage} = require("./workspace/headless.cjs");
const read = file => fs.readFileSync(path.join(__dirname, "../src/ui/web/workspace", file), "utf8");
const base = "pages/devices/receivers";
const manifest = JSON.parse(read(base + "/throttle.json"));
const proof = process.env.THROTTLE_PROOF;
const options = {skip: !proof && !process.env.THROTTLE_HEADLESS};
const button = page => page.getByRole("button", {name: "Check reader recovery"});
const report = page => page.getByRole("region", {name: "Reader recovery report"});

test("recovery uses the Receivers read command", () => {
  assert.deepEqual(manifest, {version: 1, extends: "receivers", name: "throttle", title: "Reader recovery"});
  const command = JSON.parse(read(base + ".json")).commands.find(c => c.id === "receivers.refresh");
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.deepEqual(command.requestSchema, {});
});

async function browser(t) {
  const {chromium} = require("playwright-core");
  const chrome = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => chrome.close());
  return chrome;
}

test("offline keyboard, unresolved checks, access changes and teardown", options, async t => {
  const html = '<!doctype html><html data-workspace data-theme="dark"><main id="document"></main></html>';
  const fixtures = {routes: {"GET /report": {body: {hostradio: {
    wifi: {power: {hubs: [{hub: "Dock", stale: true, measured_ma: 0, budget_ma: 500}]}},
    ble: {available: false, reason: "Service unavailable"},
    deepscan: {active: 0, completed: [{interface: "<img src=x>", prior_mode: "managed",
      check: {verified: false, reason: "Adapter identity changed."}}]}
  }}}}};
  await withOfflinePage(await browser(t), {viewport: {width: 360, height: 640}},
    {html, fixtures, mount() {}}, async (page, harness) => {
      for (const file of ["kit/tokens.css", base + ".css"]) await page.addStyleTag({content: read(file)});
      for (const file of ["kit/routes.js", base + "/throttle.js"]) await page.addScriptTag({content: read(file)});
      await page.evaluate(async ({harness, routes, manifest}) => {
        routes.modules = [{slug: "receivers", page: "receivers", panels: [manifest]}];
        const router = WorkspaceRoutes.createRouter(routes);
        const context = {documentId: "offline", revision: 1, connected: true,
          registry: {reason: id => id === "receivers.refresh" ? "" : "Denied"},
          invoke: async () => (await harness.fetch("/report")).json()};
        window.view = await router.mountPage("receivers", null, document.querySelector("main"), context);
        window.change = delta => view.update({...context, ...delta});
      }, {harness, routes: JSON.parse(read("kit/routes.json")), manifest});
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      await page.keyboard.press("Tab");
      assert.ok(await button(page).evaluate(node => node.matches(":focus-visible")));
      await page.keyboard.press("Enter");
      await report(page).getByText(/Unresolved/).waitFor();
      assert.match(await report(page).innerText(), /Stale reading/);
      assert.doesNotMatch(await report(page).innerText(), /Verified|0 mA/);
      assert.equal(await page.locator("img").count(), 0);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.evaluate(() => change({revision: 2, connected: false}));
      assert.ok(await button(page).isDisabled());
      assert.equal(await report(page).innerText(), "");
      await page.evaluate(() => change({revision: 3, invoke: () => new Promise(done => {window.done = done;})}));
      await button(page).press("Space");
      await page.evaluate(async harness => {
        change({revision: 4, denied: true});
        done(await (await harness.fetch("/report")).json());
      }, harness);
      assert.ok(await button(page).isDisabled());
      assert.equal(await report(page).innerText(), "");
      await page.evaluate(() => view.destroy());
      assert.equal(await button(page).count(), 0);
    });
});

test("mounted control reads changing engine results and clears a refused request", options, async t => {
  const chrome = await browser(t);
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_route_throttle"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(app, "close");
  t.after(() => app.stdin.end());
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop client ended early");
    return JSON.parse(line.value);
  }
  const {html, assets} = await receive();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const page = await chrome.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1440, height: 1080}});
  page.setDefaultTimeout(8000);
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
    const headers = request.headers();
    const message = {document: headers["x-workspace-document"]};
    if (key === "/api/work/invoke") {
      message.event = request.postDataJSON();
      message.csrf = headers["x-csrf-token"];
    }
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) replies.push(reply);
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const control = button(page);
  const body = report(page);
  async function check(key, expected) {
    await control.press(key);
    await body.getByText(expected, {exact: true}).waitFor();
    return replies.at(-1).json.result.hostradio;
  }
  const high = await check("Enter", "Paused");
  assert.equal(high.wifi.workers[1].power_state, "paused");
  assert.equal(high.deepscan.cap, 1);
  const text = await body.innerText();
  for (const value of ["580 mA of 500 mA", "4 of 4", high.ble.reason, "Retries ended",
      "Prior mode", high.deepscan.released[0].relief, "Verified · Managed mode"]) {
    assert.ok(text.includes(value), value + " missing from " + text);
  }
  assert.equal((await check("Space", "300 mA of 500 mA")).wifi.workers[1].power_state, "paused");
  assert.equal((await check("Enter", "Waiting for a new load reading")).deepscan.cap, 1);
  const restored = await check("Space", "Resumed after a sweep and load check");
  assert.equal(restored.deepscan.cap, 3);
  assert.match(await body.innerText(), /3 low CPU readings/);
  await control.evaluate(el => el.closest("section").scrollIntoView({block: "start"}));
  const screenshot = await page.screenshot();
  const stopped = await check("Enter", "Listener · Last job");
  assert.equal(stopped.deepscan.running, false);
  assert.doesNotMatch(await body.innerText(), /Resumed after/);
  await control.press("Space");
  await page.locator("#command-announcement").filter({hasText: /^Refused/}).waitFor();
  await page.getByText(/Recovery report unavailable/).waitFor();
  assert.equal(await body.innerText(), "");
  assert.deepEqual(replies.map(reply => reply.status), [200, 200, 200, 200, 200, 409]);
  assert.deepEqual(errors, []);
  app.stdin.end();
  assert.equal((await closed)[0], 0);
  if (proof) fs.writeFileSync(proof, screenshot);
});
