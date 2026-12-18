"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const panel = require("../../src/ui/web/workspace/pages/reports/drive-report/wire-mobile-files.json");
const binding = require("../../src/ui/web/workspace/handlers/wire_mobile_files.json");
const [command] = panel.commands;

test("one local read covers both text fields and requires no fixture", () => {
  const registry = createRegistry({
    version: 1, revision: "current", commands: panel.commands, disabled: {}
  }, {
    pages: ["drive-report"], handlers: [command.id], roles: ["viewer", "operator"],
    contexts: ["document"], capabilities: ["local"]
  });
  assert.equal(registry.commands.length, 1);
  assert.deepEqual(binding.bindings, [{
    scope: panel.extends, id: command.id, handler: command.handler, classes: ["READ"],
    freeText: Object.keys(command.requestSchema)
  }]);
  const viewer = { host: "browser", role: "viewer", context: "document", capabilities: {} };
  assert.ok(registry.reason(command.id, viewer));
  viewer.capabilities.local = true;
  assert.equal(registry.reason(command.id, viewer), null);
});

test("Drive reads mobile files through the signed-in shell and drops stale selections", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch (error) {
    if (process.env.MOBILE_FILES_PROOF || error.code !== "MODULE_NOT_FOUND") throw error;
    return t.skip("Install playwright-core to run the headless shell.");
  }
  const browser = await chromium.launch({ headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_mobile_files"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(client, "close");
  t.after(() => client.stdin.end());
  const lines = createInterface({ input: client.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The signed-in test client closed before replying");
    return JSON.parse(line.value);
  }

  const shell = await receive();
  const page = await browser.newPage({ viewport: { width: 1440, height: 1000 },
    serviceWorkers: "block", reducedMotion: "reduce" });
  page.setDefaultTimeout(8000);
  const origin = "https://workspace.invalid";
  const posts = [], errors = [];
  let file, stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const path = request.url().slice(origin.length);
    if (path === shell.page) return route.fulfill({ contentType: "text/html", body: shell.html });
    if (Object.hasOwn(shell.assets, path)) {
      return route.fulfill({ contentType: path.endsWith(".css") ? "text/css" : "application/javascript",
        body: shell.assets[path] });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      const event = request.postDataJSON();
      if (event.id !== command.id) return route.abort();
      assert.equal(request.method(), "POST");
      Object.assign(message, { file, stale, event, csrf: headers["x-csrf-token"] });
    }
    client.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) posts.push(reply);
    await route.fulfill(reply);
  });

  await page.goto(origin + shell.page);
  const format = page.getByRole("combobox", { name: "Survey format" });
  const picker = page.getByLabel("Mobile survey file", { exact: true });
  const submit = page.getByRole("button", { name: command.label, exact: true });
  const report = page.getByRole("region", { name: "Mobile survey coverage" });
  const raw = page.locator("#work-raw");
  const status = page.locator(".mobile-survey [role=status]");
  const announcement = page.locator("#command-announcement");
  await picker.waitFor();
  assert.equal(await picker.count(), 1);
  assert.ok(await submit.isDisabled());
  assert.equal(await page.getByText("Synthetic fixture").count(), 0);

  async function choose(name, buffer = Buffer.from(shell.files[name])) {
    file = name;
    const json = (await format.inputValue()).endsWith("JSON");
    await picker.setInputFiles({ name: name + (json ? ".json" : ".csv"),
      mimeType: json ? "application/json" : "text/csv", buffer });
    await report.waitFor({ state: "hidden" });
    if (buffer.length <= 48000) await page.locator(".mobile-survey button:enabled").waitFor();
  }

  async function read(name, keyboard, rows) {
    await choose(name);
    const before = posts.length;
    if (keyboard) {
      await page.keyboard.press("Control+k");
      await page.getByRole("combobox", { name: "Find a page or command" }).fill(command.label);
      await page.keyboard.press("Enter");
    } else {
      await submit.click();
    }
    await report.waitFor();
    assert.equal(posts.length, before + 1);
    const result = posts.at(-1).json.result;
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.equal(result.format, await format.inputValue());
    assert.equal(result.mobileSurvey.accepted, rows);
    assert.match(await report.innerText(), new RegExp("Accepted rows\\s+" + rows));
    assert.doesNotMatch(await raw.textContent(), /private|02:00:|23\.4567|recording_ref/);
    return result.mobileSurvey;
  }

  async function refuse(reason) {
    const previous = await raw.textContent();
    const before = posts.length;
    await submit.click();
    await announcement.filter({ hasText: reason }).waitFor();
    assert.equal(posts.length, before + 1);
    assert.equal(await report.isVisible(), false);
    assert.equal(await raw.textContent(), previous);
    assert.match(await status.innerText(), /previous survey/);
  }

  await choose("large", Buffer.alloc(48001));
  await status.filter({ hasText: /48,000/ }).waitFor();
  assert.ok(await submit.isDisabled());
  const timed = await read("phone", true, 2);
  assert.equal(timed.precision_ms, 1);
  assert.match(await report.innerText(), /Device uptime at save.*Position unavailable/);
  const unknown = await read("unknown", false, 2);
  assert.equal(unknown.precision_ms, null);
  assert.match(await report.innerText(), /Missing uptime\s+2/);
  assert.match(await report.innerText(), /Clock · Unknown/);
  await format.selectOption("UNO Q CSV");
  await refuse(/Refused.*CSV header/);
  const csv = await read("csv", false, 3);
  assert.equal(csv.missing_positions, 1);
  assert.match(await report.innerText(), /Missing positions\s+1/);
  const partial = await read("missing", true, 2);
  assert.equal(partial.rejected, 1);
  assert.match(await report.innerText(), /Rejected rows\s+1/);
  assert.match(await report.innerText(), /UTC observation storage time/);
  assert.ok(await raw.evaluate(element => element.compareDocumentPosition(
    document.querySelector('[aria-label="Mobile survey coverage"]')) & Node.DOCUMENT_POSITION_FOLLOWING));
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  if (process.env.MOBILE_FILES_PROOF) await page.screenshot({ path: process.env.MOBILE_FILES_PROOF });

  await format.selectOption("UNO Q JSON");
  await choose("invalid");
  await refuse(/Refused.*UTC survey timestamp/);
  const batch = await read("batch", true, 3);
  const later = await read("later", false, 3);
  assert.equal(batch.earliest, later.earliest);
  assert.notEqual(batch.latest, later.latest);
  assert.equal(later.missing_positions, 1);
  assert.match(await report.innerText(), /UTC at batch storage.*10:15:00/);
  stale = true;
  await choose("batch");
  await refuse(/Refused.*changed/);
  assert.deepEqual(posts.map(reply => reply.status), [200, 200, 400, 200, 200, 400, 200, 200, 409]);

  assert.ok(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({ documentId: boot.documentId, revision: boot.revision + 1 });
  }));
  assert.ok(await submit.isDisabled());
  assert.equal(await picker.inputValue(), "");
  await submit.evaluate(button => {
    window.workspace.destroy();
    button.disabled = false;
    button.click();
  });
  assert.equal(await picker.count(), 0);
  assert.equal(posts.length, 9);
  assert.deepEqual(errors, []);
  client.stdin.end();
  assert.equal((await closed)[0], 0);
});
