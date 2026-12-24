"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const panel = require("../../src/ui/web/workspace/pages/devices/nodes/wire-gateways.json");
const declaration = require("../../src/ui/web/workspace/handlers/wire_gateways.json");

const [command] = panel.commands;
const home = "/work/devices/nodes";
const origin = "https://workspace.invalid";

test("gateway comparison has one read and no operation input", () => {
  assert.equal(panel.commands.length, 1);
  assert.deepEqual(command.requestSchema, {});
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.deepEqual(command.qualifiers, []);
  assert.equal(command.confirmation, "none");
  assert.deepEqual(declaration.bindings, [
    { scope: panel.extends, id: command.id, handler: command.handler, classes: ["READ"] },
  ]);
});

test("keyboard and button compare live controller reports through the Nodes document", async t => {
  let browser;
  try {
    const { chromium } = require("playwright-core");
    browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  } catch (error) {
    if (/Cannot find module 'playwright-core'|distribution .*not found|executable doesn't exist/i.test(error.message)) {
      return t.skip("Headless Chrome and playwright-core are required.");
    }
    throw error;
  }
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_gateways"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(client, "close");
  t.after(async () => {
    await browser.close();
    client.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const replies = createInterface({ input: client.stdout })[Symbol.asyncIterator]();
  async function request(message) {
    client.stdin.write(JSON.stringify(message) + "\n");
    const line = await replies.next();
    assert.ok(!line.done, "The Flask test client stopped");
    return JSON.parse(line.value);
  }

  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1440, height: 900 } });
  page.setDefaultTimeout(8000);
  const errors = [];
  const deliveries = [];
  let snapshot;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const req = route.request();
    const { origin: site, pathname: path } = new URL(req.url());
    if (site !== origin || !(path.startsWith("/work/assets/") ||
        [home, "/api/work/commands", "/api/work/invoke", "/api/device/relayed-firmware"].includes(path))) {
      errors.push(req.url());
      return route.abort();
    }
    const body = req.postData();
    const response = await request({ path, body, headers: req.headers() });
    if (path === "/api/work/commands") snapshot = JSON.parse(response.body);
    if (path === "/api/work/invoke") {
      assert.equal(req.method(), "POST");
      const event = JSON.parse(body);
      if (event.id === command.id) {
        assert.equal(event.registryRevision, snapshot.revision);
        deliveries.push({ event, status: response.status, reply: JSON.parse(response.body) });
      }
    }
    await route.fulfill(response);
  });

  await page.goto(origin + home);
  const button = page.getByRole("button", { name: command.label, exact: true });
  const region = page.getByRole("region", { name: "Gateway comparison" });
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  await button.waitFor();
  await page.getByLabel("Stored node", { exact: true }).waitFor();
  assert.equal(await button.count(), 1);
  assert.equal(deliveries.length, 0);
  const boot = await page.evaluate(() =>
    JSON.parse(document.getElementById("workspace-config").textContent)[0]);
  await button.focus();
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Find a page or command" }).fill(command.label);
  await page.keyboard.press("Enter");
  await region.getByText(/Names differ/).waitFor();
  assert.equal(deliveries.length, 1);
  assert.deepEqual(deliveries[0].event, { id: command.id, revision: boot.revision,
    documentId: boot.documentId, registryRevision: snapshot.revision, request: {} });
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Gateway comparison"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  const first = JSON.parse(await raw.textContent());
  assert.deepEqual(first, deliveries[0].reply.result);
  assert.equal(first.relays[0].last_link.dropped_evt, 7);
  const nodes = region.getByRole("table", { name: "Stored nodes" });
  const relays = region.getByRole("table", { name: "Far boards" });
  assert.match(await nodes.getByRole("row").filter({ hasText: "Hill" }).innerText(), /Stale.*Unverified/);
  const conflict = await nodes.getByRole("row").filter({ hasText: "Creek" }).innerText();
  assert.match(conflict, /ID conflict with node 17.*Unverified/);
  assert.doesNotMatch(conflict, /USB-A/);
  assert.match(await nodes.getByRole("row").filter({ hasText: "Ridge" }).innerText(), /USB-A.*Authenticated/);
  assert.match(await relays.innerText(), /Stale.*7 \/ 0.*generic.*esp_at.*Unverified/);
  await page.locator("main").evaluate(main => { main.scrollTop = 0; });
  if (process.env.GATEWAYS_PROOF) await page.screenshot({ path: process.env.GATEWAYS_PROOF });

  await request({ target: "relay-b", dropped: 12 });
  await button.click();
  await relays.getByText("relay-b").waitFor();
  assert.equal(deliveries.length, 2);
  const second = JSON.parse(await raw.textContent());
  assert.deepEqual(second, deliveries[1].reply.result);
  assert.notDeepEqual(first, second);
  assert.equal(second.relays[0].last_link.dropped_evt, 12);
  assert.match(await relays.innerText(), /Simulated.*12 \/ 0.*relay-b.*Unavailable.*Unverified/);
  assert.doesNotMatch(await nodes.innerText(), /Authenticated/);
  assert.doesNotMatch(await raw.textContent(), /never-return-this/);
  await page.locator("#workspace").evaluate(node => { node.dataset.theme = "light"; });
  await page.setViewportSize({ width: 640, height: 768 });
  await page.emulateMedia({ forcedColors: "active" });
  assert.ok(await button.isVisible());
  assert.equal(await region.evaluate(node => node.scrollWidth <= node.clientWidth), true);

  await request({ expire: true });
  await button.click();
  await page.locator("#command-announcement").filter({ hasText: /^Refused\./ }).waitFor();
  assert.deepEqual(deliveries.map(item => item.status), [200, 200, 409]);
  assert.equal(deliveries[2].reply.refused, true);
  assert.deepEqual(JSON.parse(await raw.textContent()), second);
  assert.equal(await page.evaluate(boot => window.workspace.update({
    documentId: boot.documentId, revision: boot.revision + 1, connected: false,
  }), boot), true);
  assert.equal(await region.textContent(), "");
  assert.equal(await button.isDisabled(), true);
  await button.evaluate(node => {
    window.workspace.destroy();
    node.disabled = false;
    node.click();
  });
  assert.equal(await button.count(), 0);
  assert.equal(await region.count(), 0);
  assert.equal(deliveries.length, 3);
  assert.deepEqual(errors, []);
});
