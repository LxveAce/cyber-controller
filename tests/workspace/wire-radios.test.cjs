"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const pageManifest = require("../../src/ui/web/workspace/pages/devices/lora.json");
const panel = require("../../src/ui/web/workspace/pages/devices/lora/wire-radios.json");
const server = require("../../src/ui/web/workspace/handlers/wire_radios.json");

test("the peer report shares the LoRa registry without changing listener access", () => {
  const commands = [...pageManifest.commands, ...panel.commands];
  const registry = createRegistry({ version: 1, commands, revision: "current", disabled: {} }, {
    pages: ["lora"], handlers: commands.map(c => c.handler), roles: ["operator", "viewer"],
    capabilities: [], contexts: ["document"],
  });
  const viewer = { role: "viewer", host: "browser", context: "document" };
  for (const id of ["lora.refresh", "lora.peers"]) assert.equal(registry.reason(id, viewer), null);
  for (const id of ["lora.listen", "lora.stop"]) assert.ok(registry.reason(id, viewer));
  const [command] = panel.commands;
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.deepEqual(server.bindings, [{
    scope: panel.extends, id: command.id, handler: command.handler, classes: command.dangerClass,
    freeText: ["radio_id"],
  }]);
});

test("keyboard and button read the live session once each and refuse an expired document", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch (error) {
    if (process.env.RADIOS_PROOF || error.code !== "MODULE_NOT_FOUND") throw error;
    return t.skip("playwright-core is unavailable");
  }
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_radios"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(python, "close");
  t.after(() => python.stdin.end());
  const lines = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Flask test client ended before replying");
    return JSON.parse(line.value);
  }
  const { html, assets } = await receive();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/lora";
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1360, height: 960 } });
  page.setDefaultTimeout(6000);
  const errors = [];
  const deliveries = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const path = request.url().slice(origin.length);
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) {
      return route.fulfill({ body: assets[path],
        contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      assert.equal(request.method(), "POST");
      message.event = request.postDataJSON();
      message.csrf = headers["x-csrf-token"];
    }
    python.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event?.id === "lora.peers") deliveries.push(reply);
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const button = page.getByRole("button", { name: "Refresh radios and peers", exact: true });
  const report = page.getByRole("region", { name: "LoRa session report" });
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  await page.getByText(/Listening on lora:2-4/).waitFor();
  await button.focus();
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Find a page or command" }).fill("Refresh radios and peers");
  await page.keyboard.press("Enter");
  await report.getByText("1 of 1 peer shown").waitFor();
  assert.equal(deliveries.length, 1);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[0].json.result);
  assert.equal(await raw.evaluate(node => !!(node.compareDocumentPosition(
    document.querySelector('[aria-label="LoRa session report"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  assert.match(await report.innerText(), /In use by lora-listener/);
  assert.match(await report.innerText(), /Ridge/);

  const pin = page.getByRole("checkbox", { name: "Require listener on lora:2-4" });
  await pin.check();
  await button.click();
  await page.locator("#command-announcement").filter({ hasText: /still reserved/ }).waitFor();
  assert.equal(deliveries[1].status, 409);
  assert.equal(await report.textContent(), "");
  await pin.uncheck();
  await button.click();
  await report.getByText("2 of 2 peers shown").waitFor();
  assert.equal(deliveries.length, 3);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[2].json.result);
  assert.match(await raw.textContent(), /\[withheld\]/);
  const text = await report.innerText();
  assert.match(text, /absent from the USB list/);
  assert.match(text, /lora:2-8/);
  assert.match(text, /In use by survey/);
  assert.match(text, /Valley/);
  assert.match(text, /3 updates dropped/);
  assert.equal(await report.locator("tbody tr").count(), 2);
  assert.equal(await page.getByText(/Reception unverified · lora:2-4/).count(), 1);
  if (process.env.RADIOS_PROOF) await page.screenshot({ path: process.env.RADIOS_PROOF });

  await button.click();
  await page.locator("#command-announcement").filter({ hasText: /^Refused/ }).waitFor();
  assert.deepEqual(deliveries.map(reply => reply.status), [200, 409, 200, 409]);
  assert.equal(deliveries[3].json.refused, true);
  assert.equal(await report.textContent(), "");
  assert.equal((await closed)[0], 0);
  assert.equal(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({ documentId: boot.documentId, revision: boot.revision + 1, connected: false });
  }), true);
  assert.equal(await button.isDisabled(), true);
  await button.evaluate(node => {
    window.workspace.destroy();
    node.disabled = false;
    node.click();
  });
  assert.equal(await button.count(), 0);
  assert.equal(await report.count(), 0);
  assert.equal(deliveries.length, 4);
  assert.deepEqual(errors, []);
});
