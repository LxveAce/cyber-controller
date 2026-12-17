"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const { withOfflinePage } = require("./workspace/headless.cjs");
const workspace = path.resolve(__dirname, "../src/ui/web/workspace");
const read = file => fs.readFileSync(path.join(workspace, file), "utf8");
const base = "pages/devices/receivers";
const panel = JSON.parse(read(base + "/power.json"));

test("the power panel belongs to Receivers and reuses its read command", () => {
  assert.deepEqual(panel, {version: 1, extends: "receivers", name: "power", title: "USB power guard"});
  const command = JSON.parse(read(base + ".json")).commands.find(c => c.id === "receivers.refresh");
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.deepEqual(command.requestSchema, {});
});

function report() {
  return { hostradio: {
    wifi: {
      power: { enabled: true, primary: "Survey A", hubs: [
        { hub: "Field hub", measured_ma: 580, estimated_ma: 640, budget_ma: 500,
          stale: false, age_s: 2, headroom_ma: -80, resume_ma: {"Survey B": 120} }
      ] },
      workers: [
        { interface: "Survey A", power_state: "running" },
        { interface: "Survey B", power_state: "paused", hub: "Field hub",
          power_reason: "Field hub measured 580 mA against a 500 mA budget." },
      ],
      ports: { next_start: "Board B", connections: [
        { port: "Board A", connected: true, owners: ["Terminal", "Drive"] },
        { port: "Board B", connected: false, owners: [] }
      ] },
      deep_records: [{ interface: "Listener C", reason: "CPU load limit", frames: 118,
        dropped: 2, uncertain: false, restored: false }]
    },
    deepscan: { available: true, running: false, listeners: [] },
    health: { restoration_uncertain: false }
  } };
}

const headless = process.env.POWER_PROOF || process.env.POWER_HEADLESS;
test("offline keyboard, pause evidence, recovery, access and teardown", { skip: !headless }, async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const html = `<!doctype html><html lang="en" data-workspace data-theme="dark">
    <title>Cyber Controller</title><main class="receivers">
    <h2>Devices / Receivers<span class="ws-secondary">Offline · Synthetic data</span></h2>
    <section id="document"></section></main></html>`;
  const fixtures = { routes: { "GET /fixture/receivers": { body: report() } } };
  await withOfflinePage(browser, {viewport: {width: 1080, height: 540}},
    { html, fixtures, mount() {} }, async (page, harness) => {
      for (const file of ["kit/tokens.css", base + ".css"]) await page.addStyleTag({content: read(file)});
      for (const file of ["kit/routes.js", base + "/power.js"]) await page.addScriptTag({content: read(file)});
      await page.evaluate(async ({harness, manifest, panel}) => {
        const root = document.getElementById("document");
        manifest.modules = [{slug: "receivers", page: "receivers", panels: [panel]}];
        const router = WorkspaceRoutes.createRouter(manifest);
        const context = { documentId: "inputs", revision: 1, connected: true,
          devices: [{port: "Board A", id: "a"}], currentDevice: "a",
          registry: { reason: id => id === "receivers.refresh" ? "" : "Denied" },
          invoke: async (id, request) => {
            if (id !== "receivers.refresh" || Object.keys(request).length) throw Error("Unexpected command");
            return (await harness.fetch("/fixture/receivers")).json();
          } };
        window.view = await router.mountPage("receivers", null, root, context);
        window.update = delta => view.update({...context, ...delta});
        window.deliver = detail => root.dispatchEvent(new CustomEvent("result", {detail}));
      }, {harness, manifest: JSON.parse(read("kit/routes.json")), panel});
      const text = () => page.locator("#document").innerText();
      const button = page.getByRole("button", {name: "Check power and readers"});
      assert.equal(await page.evaluate(() => navigator.onLine), false);
      await page.keyboard.press("Tab");
      assert.ok(await button.evaluate(el => el.matches(":focus-visible")));
      await page.keyboard.press("Enter");
      await page.getByText("80 mA over budget").waitFor();
      assert.equal(await harness.evaluate(h => h.calls.length), 1);
      for (const word of ["Measured load", "580 mA", "Estimated load", "640 mA", "Survey A",
        "Protected", "Survey B", "Paused to protect recording", "Terminal and Drive",
        "Pending · Board B", "Selected now", "CPU load limit", "2 dropped", "Restoration unconfirmed"]) {
        assert.ok((await text()).includes(word), word);
      }
      assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight));
      const next = report();
      const wifi = next.hostradio.wifi;
      const hub = wifi.power.hubs[0];
      const send = () => page.evaluate(value => window.deliver(value), next);
      Object.assign(hub, {measured_ma: 0, headroom_ma: 500, stale: true});
      await send();
      assert.match(await text(), /Stale/);
      assert.doesNotMatch(await text(), /Headroom looks sufficient/);
      Object.assign(hub, {measured_ma: null, stale: false});
      await send();
      assert.match(await text(), /No automatic change/);
      Object.assign(hub, {measured_ma: 0, hub: "<img src=x>"});
      wifi.workers[1].hub = hub.hub;
      await send();
      assert.match(await text(), /0 mA · Budget/);
      assert.match(await text(), /two fresh readings/);
      assert.equal(await page.locator("img").count(), 0);
      wifi.workers[1].power_state = "verifying";
      wifi.deep_records[0].restored = true;
      next.hostradio.health.restoration_uncertain = true;
      await send();
      assert.match(await text(), /Waiting for a new measurement/);
      assert.doesNotMatch(await text(), /Resumed|Managed mode confirmed/);
      wifi.workers[1].power_state = "restored";
      next.hostradio.health.restoration_uncertain = false;
      await send();
      assert.match(await text(), /Resumed/);
      assert.match(await text(), /Managed mode confirmed/);
      await page.setViewportSize({width: 360, height: 540});
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
      await page.evaluate(() => window.update({revision: 2, denied: true}));
      await send();
      assert.ok(await button.isDisabled());
      assert.doesNotMatch(await text(), /Survey A/);
      await page.evaluate(() => window.update({revision: 3, connected: false}));
      assert.match(await text(), /Reconnect/);
      await page.evaluate(() => window.update({revision: 4, invoke: async () => null}));
      await button.focus();
      await page.keyboard.press("Space");
      assert.match(await text(), /report unavailable/);
      await page.evaluate(() => window.view.destroy());
      await send();
      assert.equal(await text(), "");
    });
});

test("Receivers shows engine decisions and clears a refused read", { skip: !headless }, async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_route_power"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(app, "close");
  t.after(() => app.stdin.end());
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function response() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop test client closed early");
    return JSON.parse(line.value);
  }

  const { html, assets } = await response();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1440, height: 1080 } });
  page.setDefaultTimeout(10000);
  const errors = [];
  const replies = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (path === home) return route.fulfill({contentType: "text/html", body: html});
    if (Object.hasOwn(assets, path)) {
      return route.fulfill({body: assets[path],
        contentType: path.endsWith(".css") ? "text/css" : "application/javascript"});
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = {document: headers["x-workspace-document"]};
    if (path === "/api/work/invoke") {
      message.event = request.postDataJSON();
      message.csrf = headers["x-csrf-token"];
    }
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await response();
    if (message.event) replies.push(reply);
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const button = page.getByRole("button", {name: "Check power and readers"});
  const report = page.getByRole("region", {name: "USB power report"});
  async function check(key, expected) {
    await button.press(key);
    await report.getByText(expected).waitFor();
    const result = replies.at(-1).json.result.hostradio.wifi;
    assert.ok((await report.innerText()).includes(result.power.primary));
    return result;
  }

  const unknown = await check("Enter", /No automatic change/);
  assert.equal(unknown.power.hubs[0].measured_ma, null);
  assert.ok(unknown.workers.every(row => row.power_state === "running"));
  const overload = await check("Space", /80 mA over budget/);
  assert.equal(overload.power.listeners.Listener.state, "stopped");
  const text = await report.innerText();
  for (const term of ["Bus-powered", "640 mA upstream", "580 mA", "Recorder", "Protected",
    "Side reader", "Paused to protect recording", "Stopped to protect recording",
    "Terminal and Drive", "Pending · USB-B", "2 dropped", "Restoration unconfirmed"]) {
    assert.ok(text.includes(term), term + " missing from " + text);
  }
  await button.evaluate(node => node.closest("section").scrollIntoView({block: "start"}));
  const proof = await page.screenshot();
  const available = await check("Enter", /two fresh readings/);
  assert.equal(available.power.hubs[0].estimated_ma, 40);
  assert.match(await report.innerText(), /Self-powered/);
  assert.match(await report.innerText(), /40 mA upstream/);
  const confirmed = await check("Space", /Resumed · Sweep and load confirmed/);
  assert.equal(confirmed.workers[1].power_state, "restored");
  await button.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /^Refused/}).waitFor();
  await page.getByText(/Power report unavailable/).waitFor();
  assert.equal(await report.innerText(), "");
  assert.deepEqual(replies.map(r => r.status), [200, 200, 200, 200, 409]);
  assert.deepEqual(errors, []);
  app.stdin.end();
  assert.equal((await closed)[0], 0);
  if (process.env.POWER_PROOF) fs.writeFileSync(process.env.POWER_PROOF, proof, {flag: "wx"});
});
