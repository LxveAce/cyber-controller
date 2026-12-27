"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {createRegistry} = require("../../src/ui/web/workspace/kit/registry.js");
const parent = require("../../src/ui/web/workspace/pages/devices/accessories.json");
const extension = require("../../src/ui/web/workspace/pages/devices/accessories/wire-accessories.json");
const {bindings} = require("../../src/ui/web/workspace/handlers/wire_accessories.json");

test("accessory bindings match the registry and fixture access cannot unlock saved reports", () => {
  const commands = [...parent.commands, ...extension.commands];
  const registry = createRegistry({version: 1, revision: "current", commands, disabled: {}}, {
    handlers: commands.map(command => command.handler), pages: ["accessories"],
    roles: ["viewer", "operator"], contexts: ["document"], capabilities: ["madeHere", "local"]
  });
  const current = {role: "viewer", host: "browser", context: "document", capabilities: {fixture: true}};
  for (const binding of bindings) {
    const command = registry.commands.find(item => item.id === binding.id);
    assert.equal(command.handler, binding.handler);
    assert.deepEqual(command.dangerClass, ["READ"]);
    assert.deepEqual(command.dangerClass, binding.classes);
    assert.deepEqual(new Set(binding.freeText), new Set(Object.keys(command.requestSchema)));
    assert.equal(command.confirmation, "none");
  }
  assert.match(registry.reason("accessories.saved", current), /this computer/);
  assert.equal(registry.reason("accessories.saved", {...current, capabilities: {local: true}}), null);
});

function observation(level) {
  const lines = [
    {report_version: 2, analyzers: [{name: "cell"}]},
    {packet_timestamp: "2026-01-01T00:01:00Z", subscriber: "private",
      events: [{event_type: level, message: "sensitive observation"}]},
    "malformed"
  ];
  return {name: "synthetic.ndjson", mimeType: "application/x-ndjson",
    buffer: Buffer.from(lines.map(line => JSON.stringify(line)).join("\n"))};
}

test("keyboard and page reads reach the signed-in Flask app once per action", {timeout: 45000}, async t => {
  const {chromium} = require("playwright-core");
  const browser = await chromium.launch({
    channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]
  });
  t.after(() => browser.close());
  const child = spawn(process.platform === "win32" ? "py" : "python3",
    [...(process.platform === "win32" ? ["-3.12"] : []), "-m", "tests.workspace.test_wire_accessories"],
    {stdio: ["pipe", "pipe", "inherit"], windowsHide: true});
  const closed = once(child, "close");
  t.after(async () => {
    child.stdin.end();
    assert.deepEqual(await closed, [0, null]);
  });
  const replies = createInterface({input: child.stdout})[Symbol.asyncIterator]();
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 900}});
  page.setDefaultTimeout(10000);
  const errors = [];
  const posts = [];
  page.on("pageerror", e => errors.push(e.message));
  await require("./workspace-route.cjs")(page, "http://localhost", async route => {
    const request = route.request();
    const {origin, pathname: path, search} = new URL(request.url());
    if (origin !== "http://localhost" || !(path.startsWith("/work/assets/") ||
        ["/work/devices/accessories", "/api/work/commands", "/api/work/invoke", "/api/work/describe"].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([name]) =>
      ["x-workspace-document", "x-workspace-request", "x-csrf-token", "content-type"].includes(name)));
    const data = request.postData();
    const event = data && JSON.parse(data);
    if (event) posts.push(event);
    child.stdin.write(JSON.stringify({method: request.method(), path: path + search, headers, data}) + "\n");
    const reply = await replies.next();
    if (reply.done) return route.abort();
    const response = JSON.parse(reply.value);
    if (event) event.response = response;
    await route.fulfill(response);
  });
  await page.goto("http://localhost/work/devices/accessories");
  const panel = page.locator("#document .accessories");
  const raw = page.locator(".work-results pre");
  const button = name => panel.getByRole("button", {name, exact: true});
  await panel.waitFor();
  assert.equal(await panel.count(), 1);
  assert.equal(await page.getByRole("button", {name: "Review saved reports"}).count(), 1);
  const boot = JSON.parse(await page.locator("#workspace-config").textContent())[0];
  await page.waitForLoadState("networkidle");
  assert.deepEqual(errors, []);
  assert.equal(posts[0]?.response?.status, 200, JSON.stringify(posts.map(e => [e.id, e.response?.body])));
  assert.match(await page.locator('[data-result="accessories.flipper.backups"]').innerText(), /No backups saved here/);
  assert.deepEqual(posts.map(e => e.id), ["accessories.flipper.backups"]);
  let deliveries = 1;
  async function read(id, perform) {
    const changed = page.evaluate(() => new Promise(resolve => {
      document.querySelector("#document").addEventListener("result", e => resolve(e.detail), {once: true});
    }));
    await perform();
    const result = await changed;
    assert.equal(posts.length, ++deliveries);
    const event = posts.at(-1);
    assert.equal(event.id, id);
    assert.equal(event.documentId, boot.documentId);
    assert.equal(event.revision, boot.revision);
    assert.equal(event.response.status, 200);
    assert.deepEqual(result, JSON.parse(event.response.body).result);
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.ok(await raw.evaluate(node => !!(node.compareDocumentPosition(
      document.querySelector(".accessories [aria-live]")) & Node.DOCUMENT_POSITION_FOLLOWING)));
    return result;
  }
  async function choose(id) {
    await page.locator("main").focus();
    await page.keyboard.press("Control+k");
    await page.getByRole("combobox", {name: "Find a page or command"}).fill(id);
    await page.keyboard.press("Enter");
  }
  const capabilities = await read("accessories.capabilities", async () => {
    await page.keyboard.press("F10");
    await page.keyboard.press("End");
    await page.keyboard.press("ArrowLeft");
    await page.keyboard.press("Enter");
    for (const name of ["Devices", "Accessories", "Read device capabilities"]) {
      await page.locator(".ws-menu-panel").getByRole("menuitem", {name, exact: true}).press("Enter");
    }
  });
  assert.deepEqual(capabilities.devices[0].runtime_capabilities, ["ble", "gps"]);
  assert.match(await panel.textContent(), /Disconnected.*Capabilities unknown/);
  const status = await read("accessories.flipper.status", () => button("Check qFlipper").click());
  assert.equal(status.cli, true);
  assert.doesNotMatch(await raw.textContent(), /private/);

  const board = panel.getByRole("combobox", {name: "Board"});
  await board.selectOption("Cardputer-Adv");
  await panel.getByLabel("Expansion card").fill("CardConverter");
  await panel.getByLabel("Card revision").fill("2");
  const revision = panel.getByLabel("Printed revision");
  await revision.fill("K132-Adv");
  const known = await read("accessories.reference", () => choose("accessories.reference"));
  assert.equal(known.card.name, "CardConverter V2");
  await revision.fill("K132");
  const unknown = await read("accessories.reference", () => button("Look up hardware").click());
  assert.equal(unknown.card, null);
  assert.match(await panel.textContent(), /No record matches/);
  await revision.fill("K132-Adv");

  const file = panel.locator('input[type="file"]');
  const review = button("Review saved reports");
  await panel.getByLabel("Start UTC").fill("2026-01-01T00:00");
  await panel.getByLabel("End UTC").fill("2026-01-01T00:05");
  for (const level of ["Low", "High"]) {
    await file.setInputFiles(observation(level));
    await panel.getByText("1 ready for local review.").waitFor();
    const result = await read("accessories.saved", () =>
      level === "Low" ? choose("accessories.saved") : review.click());
    assert.equal(result.warning_classes[level], 1);
    assert.deepEqual(result.timeline[0].coverage_reasons, ["malformed-line"]);
    assert.doesNotMatch(await raw.textContent(), /private|sensitive observation/);
    assert.match(await panel.textContent(), /Incomplete coverage/);
  }
  assert.equal(await page.locator("dialog[open]").count(), 0);
  if (process.env.WIRE_ACCESSORIES_PROOF) {
    await writeFile(process.env.WIRE_ACCESSORIES_PROOF, await page.screenshot(), {flag: "wx"});
  }
  await page.evaluate(() => document.body.dataset.theme = "light");
  assert.equal(await page.evaluate(({documentId, revision}) =>
    window.workspace.update({documentId, revision: revision + 1}), boot), true);
  assert.equal(await review.isDisabled(), true);
  assert.equal(await panel.locator("[aria-live]").textContent(), "");
  assert.equal(await raw.textContent(), "");
  await page.evaluate(async () => {
    for (let i = 0; i < 4; i++) {
      const response = await fetch(location.pathname);
      if (!response.ok) throw new Error("Could not open another document.");
    }
  });
  await button("Read device capabilities").click();
  await page.locator("#command-announcement").filter({hasText: /^Refused\./}).waitFor({state: "attached"});
  assert.equal(posts.at(-1).response.status, 409);
  assert.equal(posts.at(-1).documentId, boot.documentId);
  assert.equal(await raw.textContent(), "");
  await page.evaluate(() => {
    const oldButton = document.querySelector(".accessories button");
    window.workspace.destroy();
    oldButton.click();
  });
  assert.equal(await panel.count(), 0);
  assert.deepEqual(posts.slice(deliveries).map(e => e.id),
    ["accessories.flipper.backups", "accessories.capabilities"]);
  assert.equal(posts.length, deliveries + 2);
  assert.deepEqual(errors, []);
});
