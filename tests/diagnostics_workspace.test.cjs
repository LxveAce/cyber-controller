"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const fs = require("node:fs/promises");
const path = require("node:path");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {withOfflinePage} = require("./workspace/headless.cjs");
const manifest = require("../src/ui/web/workspace/pages/reports/drive-report/diagnostics.json");
const workspace = path.resolve(__dirname, "../src/ui/web/workspace");

async function launch(t) {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  return browser;
}

test("offline harness discards a late read after editing and closes the extension", async t => {
  const browser = await launch(t);
  const endpoint = "/api/drive/sessions?view=diagnostics&limit=500&cursor=0";
  const fixtures = {routes: {["GET " + endpoint]: {body: {rows: []}}}};
  const html = '<!doctype html><main id="document"></main>';
  await withOfflinePage(browser, {}, {html, fixtures, mount(harness) { window.offline = harness; }},
    async page => {
      for (const file of ["kit/routes.js", "pages/reports/drive-report/diagnostics.js"]) {
        await page.addScriptTag({path: path.join(workspace, file)});
      }
      await page.evaluate(async ({routes, manifest}) => {
        const router = WorkspaceRoutes.createRouter({...routes, modules: [
          {slug: manifest.extends, page: manifest.extends, panels: [manifest]}
        ]});
        window.state = {documentId: "test", revision: 1, fetch: offline.fetch,
          registry: {reason: () => null}, requests: {}, emit() {},
          invoke: () => new Promise(resolve => { window.finish = resolve; })};
        window.view = await router.mountPage(manifest.extends, null, document.querySelector("main"), state);
      }, {routes: require("../src/ui/web/workspace/kit/routes.json"), manifest});
      await page.getByText(/needs two completed/).waitFor();
      const check = page.getByRole("button", {name: "Check drive readiness"});
      await check.press("Enter");
      await page.getByLabel("UART").selectOption("free");
      await page.evaluate(() => finish({kind: "driveDiagnostics"}));
      assert.equal(await page.getByRole("link").count(), 0);
      await page.evaluate(() => view.update({...state, revision: 2, registry: {reason: () => "Denied"}}));
      assert.equal(await check.isDisabled(), true);
      await page.evaluate(() => view.destroy());
      assert.deepEqual(await page.evaluate(() => Object.keys(state.requests)), []);
      assert.equal(await check.count(), 0);
    });
});

test("Drive checks two saved pairs through the desktop, downloads exact reports and refuses duplicates", async t => {
  const browser = await launch(t);
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_route_diagnostics"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(client, "close");
  t.after(() => client.stdin.end());
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  async function receive() {
    const line = await replies.next();
    assert.equal(line.done, false, "Desktop client ended early");
    return JSON.parse(line.value);
  }
  const shell = await receive();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1440, height: 1080}});
  const origin = "https://workspace.invalid";
  const errors = [], results = [];
  page.setDefaultTimeout(7000);
  page.on("pageerror", error => errors.push(error.message));
  let queue = Promise.resolve();
  await page.route("**/*", route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const url = request.url().slice(origin.length);
    if (url === shell.page) return route.fulfill({contentType: "text/html", body: shell.html});
    if (Object.hasOwn(shell.assets, url)) {
      return route.fulfill({body: shell.assets[url],
        contentType: url.endsWith(".css") ? "text/css" : "application/javascript"});
    }
    if (![shell.list, "/api/work/commands", "/api/work/invoke"].includes(url)) return route.abort();
    queue = queue.then(async () => {
      const headers = request.headers();
      const message = {path: url, document: headers["x-workspace-document"]};
      if (url === "/api/work/invoke") {
        message.event = request.postDataJSON();
        message.csrf = headers["x-csrf-token"];
      }
      client.stdin.write(JSON.stringify(message) + "\n");
      const response = await receive();
      if (message.event) results.push(response);
      await route.fulfill(response);
    });
    return queue;
  });
  await page.goto(origin + shell.page);
  const panel = page.locator(".drive-diagnostics");
  const check = panel.getByRole("button", {name: "Check drive readiness"});
  const report = panel.getByRole("region", {name: "Readiness report"});
  const save = report.getByRole("link", {name: /Save redacted/});
  const select = label => panel.getByLabel(label, {exact: true});
  await panel.getByText(/Choose two saved surveys/).waitFor();
  async function choose(label, option) {
    await select(label).selectOption(option);
    assert.equal(await save.count(), 0);
  }
  async function compare(a, b, size, expected) {
    await choose("Survey A", {label: a});
    await choose("Survey B", {label: b});
    await choose("Synthetic rows", String(size));
    await check.press("Enter");
    await save.waitFor();
    const result = results.at(-1).json.result;
    assert.deepEqual(result.saved.rows, expected);
    assert.equal(result.synthetic.samples, size);
    const shown = await report.innerText();
    assert.ok(shown.includes("A " + expected[0] + " rows · B " + expected[1] + " rows"));
    assert.match(shown, /3000\.00 ms mean interval/);
    assert.match(shown, /1 row · Interval unknown/);
    assert.match(shown, /No rows/);
    assert.ok(shown.includes(size + " samples · " + result.synthetic.bytes + " bytes"));
    assert.ok(shown.includes((result.synthetic.ns_per_sample / 1000).toFixed(3) + " µs per sample"));
    assert.match(shown, /Accessory presence unverified/);
    const pending = page.waitForEvent("download");
    await save.press("Enter");
    const file = await pending;
    assert.equal(file.suggestedFilename(), "drive-diagnostics.json");
    const text = await fs.readFile(await file.path(), "utf8");
    assert.deepEqual(JSON.parse(text), result);
    assert.doesNotMatch(text, /private|USB-|02:00:|[0-9]{8}-[0-9]{6}|C:\//);
    return shown;
  }

  const labels = await select("Survey A").locator("option").allTextContents();
  const a = labels.find(label => label.endsWith("4 rows"));
  const b = labels.find(label => label.endsWith("2 rows"));
  await check.press("Enter");
  await save.waitFor();
  assert.equal(results.at(-1).json.result.synthetic, null);
  assert.match(await report.innerText(), /Incomplete report/);
  for (const [label, value] of Object.entries({"Adapter": "missing", "Host driver": "missing",
    "Route": "other", "UART": "occupied", "Power": "insufficient"})) await choose(label, value);
  const blocked = await compare(a, b, 128, [4, 2]);
  assert.match(blocked, /Unmet prerequisites · Adapter, Host driver, Route, UART, Power/);
  assert.match(blocked, /UART occupied/);
  if (process.env.DIAGNOSTICS_PROOF) {
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path: process.env.DIAGNOSTICS_PROOF});
  }
  for (const [label, value] of Object.entries({"Adapter": "available", "Host driver": "installed",
    "Route": "expansion", "UART": "free", "Power": "sufficient"})) await choose(label, value);
  assert.match(await compare(b, a, 1024, [2, 4]), /Reported prerequisites met/);
  await choose("Survey B", {label: b});
  await check.press("Space");
  await page.locator("#command-announcement").filter({hasText: /Refused.*two different/}).waitFor();
  assert.equal(await save.count(), 0);
  assert.deepEqual(results.map(r => r.status), [200, 200, 200, 400]);
  assert.deepEqual(errors, []);
  client.stdin.end();
  assert.equal((await closed)[0], 0);
});
