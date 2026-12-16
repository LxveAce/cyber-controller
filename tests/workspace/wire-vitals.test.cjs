"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const panel = require("../../src/ui/web/workspace/pages/devices/inventory/wire-vitals.json");
const handlers = require("../../src/ui/web/workspace/handlers/wire_vitals.json");

test("Inventory offers one standalone read in the grid and document", () => {
  const registry = createRegistry({
    version: 1, commands: panel.commands, revision: "test", disabled: {},
  }, {
    pages: ["inventory"], handlers: ["inventory.vitals"], roles: ["operator", "viewer"],
    contexts: ["grid", "document"], capabilities: [],
  });
  assert.equal(registry.commands.length, 1);
  const [command] = registry.commands;
  assert.deepEqual(handlers.bindings, [{
    scope: panel.extends, id: command.id, handler: command.handler, classes: ["READ"],
    freeText: Object.keys(command.requestSchema),
  }]);
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.equal(command.confirmation, "none");
  for (const context of ["grid", "document"]) {
    assert.equal(registry.reason(command.id, { context, host: "browser", role: "viewer" }), null);
  }
});

test("keyboard and panel submit saved replies through the signed-in workspace", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch {
    return t.skip("Could not load playwright-core");
  }
  let browser;
  try {
    browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  } catch (error) {
    if (/distribution 'chrome' is not found|executable doesn't exist|spawn .*ENOENT/i.test(error.message)) {
      return t.skip("Chrome is not installed");
    }
    throw error;
  }
  t.after(() => browser.close());
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_vitals"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(python, "close");
  t.after(() => python.stdin.end());
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The Flask test client stopped before replying");
    return JSON.parse(line.value);
  }
  const { html, assets } = await receive();
  const page = await browser.newPage({ viewport: { width: 1360, height: 900 },
    serviceWorkers: "block", reducedMotion: "reduce" });
  page.setDefaultTimeout(6000);
  const origin = "https://workspace.invalid";
  const home = "/work/devices/inventory";
  const errors = [];
  const deliveries = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const req = route.request();
    const path = req.url().slice(origin.length);
    if (!req.url().startsWith(origin + "/")) return route.abort();
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) {
      const type = path.endsWith(".css") ? "text/css" : "application/javascript";
      return route.fulfill({ contentType: type, body: assets[path] });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = req.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      assert.equal(req.method(), "POST");
      message.event = req.postDataJSON();
      // Other Inventory panels can refresh on mount and after a revision change.
      if (message.event.id !== panel.commands[0].id) return route.abort("blockedbyclient");
      message.csrf = headers["x-csrf-token"];
    }
    python.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) deliveries.push(reply);
    return route.fulfill(reply);
  });
  await page.goto(origin + home);
  const load = page.getByRole("button", { name: "Review system health", exact: true });
  await load.waitFor();
  // Exercise an unrelated read even when no other extension is installed.
  await page.evaluate(() => window.workspace.invoke("context.filter", { expression: "" }));
  assert.equal(deliveries.length, 0);
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  const report = page.getByRole("region", { name: "Health evidence" });
  const clock = page.getByLabel("Clock reply", { exact: true });
  const peripheral = page.getByLabel("Peripheral reply", { exact: true });
  const time = seconds => new Date(seconds * 1000).toISOString();
  async function fill(epoch, fields) {
    await clock.fill("CLOCK_STATUS rtc=1 valid=1 epoch=" + epoch + " offset=0");
    await peripheral.fill(JSON.stringify({
      supported: true, mode: "field", exclusiveModes: true, dropped: 3, ...fields,
    }) + "\n");
    await load.focus();
  }
  await page.getByLabel("Connection label").fill("saved-a");
  await page.getByLabel("Clock capture time").fill(time(1700000095));
  await page.getByLabel("Peripheral capture time").fill(time(1700000000));
  await page.getByLabel("Recorded firmware").fill("0.6.0");
  await fill(1700000095, { wifiReady: false, bleReady: true });
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Find a page or command" }).fill("Review system health");
  await page.keyboard.press("Enter");
  await report.getByText(/Matches host/).waitFor();
  assert.equal(deliveries.length, 1);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[0].json.result);
  assert.match(await report.innerText(), /bleReady.*true/);
  assert.match(await report.innerText(), /wifiReady.*false/);

  await fill(1700000120, { wifiReady: false });
  assert.match(await page.locator(".inventory-vitals [role=status]").innerText(), /Inputs changed/);
  await load.click();
  await report.getByText(/Differs from host/).waitFor();
  assert.equal(deliveries.length, 2);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[1].json.result);
  assert.equal(await raw.evaluate(node => !!(node.compareDocumentPosition(
    document.querySelector('[aria-label="Health evidence"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  const text = await report.innerText();
  assert.match(text, /25 s/);
  assert.match(text, /Stale.*100 s/);
  assert.match(text, /Missing.*bleReady/);
  assert.match(text, /dropped.*3/);
  assert.doesNotMatch(text, /bleReady.*true/);
  assert.match(await raw.textContent(), /\[withheld\]/);
  assert.doesNotMatch(await raw.textContent(), /saved-a/);
  await page.locator("main").evaluate(node => { node.scrollTop = 0; });
  if (process.env.VITALS_PROOF) await page.screenshot({ path: process.env.VITALS_PROOF });

  await load.click();
  await page.locator("#command-announcement").filter({ hasText: /^Refused\./ }).waitFor();
  assert.deepEqual(deliveries.map(item => item.status), [200, 200, 409]);
  assert.equal(deliveries[2].json.refused, true);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[1].json.result);
  assert.equal((await closed)[0], 0);
  assert.equal(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({ documentId: boot.documentId, revision: boot.revision + 1 });
  }), true);
  assert.equal(await report.textContent(), "");
  await page.evaluate(() => {
    const button = document.querySelector('[aria-label="Health evidence"]').parentElement
      .querySelector("button");
    window.workspace.destroy();
    button.click();
  });
  assert.equal(await load.count(), 0);
  assert.equal(await report.count(), 0);
  assert.equal(deliveries.length, 3);
  assert.deepEqual(errors, []);
});
