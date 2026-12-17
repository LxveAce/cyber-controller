"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const panel = require("../../src/ui/web/workspace/pages/reports/drive-report/wire-survey-files.json");
const declaration = require("../../src/ui/web/workspace/handlers/wire_survey_files.json");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");

test("one local file reader declares both input fields", () => {
  const registry = createRegistry({
    version: 1, commands: panel.commands, disabled: {}, revision: "current"
  }, {
    pages: ["drive-report"], contexts: ["document"], roles: ["operator", "viewer"],
    handlers: ["drive-report.importSurvey"], capabilities: ["local"]
  });
  assert.equal(registry.commands.length, 1);
  const [command] = registry.commands;
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.deepEqual(declaration.bindings, [{
    id: command.id, scope: panel.extends, handler: command.handler, classes: ["READ"],
    freeText: Object.keys(command.requestSchema)
  }]);
  const viewer = { context: "document", role: "viewer", host: "browser", capabilities: {} };
  assert.ok(registry.reason(command.id, viewer));
  viewer.capabilities.local = true;
  assert.equal(registry.reason(command.id, viewer), null);
});

test("Drive reads a selected file once through the palette and the import button", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch (error) {
    if (process.env.SURVEY_FILES_PROOF) throw error;
    return t.skip("Headless Chrome requires playwright-core.");
  }
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_survey_files"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(client, "close");
  t.after(() => client.stdin.end());
  const lines = createInterface({ input: client.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The desktop test client stopped before replying");
    return JSON.parse(line.value);
  }
  const shell = await receive();
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1360, height: 900 } });
  page.setDefaultTimeout(7500);
  const origin = "https://workspace.invalid";
  const errors = [], deliveries = [];
  let file, stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    if (!request.url().startsWith(origin + "/")) return route.abort();
    const path = request.url().slice(origin.length);
    if (path === shell.page) return route.fulfill({ contentType: "text/html", body: shell.html });
    if (Object.hasOwn(shell.assets, path)) {
      return route.fulfill({ body: shell.assets[path],
        contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    }
    if (!["/api/work/commands", "/api/work/invoke"].includes(path)) return route.abort();
    const headers = request.headers();
    const message = { document: headers["x-workspace-document"] };
    if (path === "/api/work/invoke") {
      const event = request.postDataJSON();
      if (event.id !== panel.commands[0].id) return route.abort();
      assert.equal(request.method(), "POST");
      assert.equal(Buffer.from(event.request.content, "base64").toString(), shell.files[file]);
      Object.assign(message, { event, file, stale, csrf: headers["x-csrf-token"] });
    }
    client.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) deliveries.push(reply);
    await route.fulfill(reply);
  });

  await page.goto(origin + shell.page);
  const format = page.getByLabel("Report format");
  const picker = page.getByLabel("Survey file", { exact: true });
  const submit = page.getByRole("button", { name: "Import board report", exact: true });
  const summary = page.getByRole("region", { name: "Saved observations" });
  const raw = page.locator("#work-raw");
  const announcement = page.locator("#command-announcement");
  await picker.waitFor();
  assert.equal(await submit.isDisabled(), true);
  assert.equal(await page.getByText(/KALCARD.*unsupported/).isVisible(), true);
  async function choose(name, bytes = Buffer.from(shell.files[name])) {
    file = name;
    await picker.setInputFiles({ name: name + ".csv", mimeType: "text/csv", buffer: bytes });
    await summary.waitFor({ state: "hidden" });
  }
  async function read(name, count, missing, keyboard = false) {
    await choose(name);
    await page.locator(".survey-files button:enabled").waitFor();
    if (keyboard) {
      await page.keyboard.press("Control+k");
      await page.getByRole("combobox", { name: "Find a page or command" }).fill("Import board report");
      await page.keyboard.press("Enter");
    } else {
      await submit.click();
    }
    await summary.waitFor();
    assert.equal(deliveries.length, count);
    const result = deliveries.at(-1).json.result;
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.equal(result.survey.missing_fixes, missing);
    assert.match(await summary.innerText(), new RegExp("Missing fixes\\s+" + missing));
    assert.doesNotMatch(await raw.textContent(), /private|02:00:|12\.25/);
  }

  await choose("large", Buffer.alloc(48001));
  await page.locator(".survey-files [role=status]").filter({ hasText: /48,000/ }).waitFor();
  assert.equal(await submit.isDisabled(), true);
  await read("export", 1, 0);
  assert.match(await summary.innerText(), /WiGLE 1\.6/);
  await read("stack", 2, 0, true);
  assert.match(await summary.innerText(), /Claimed/);
  await read("changed", 3, 1);
  await format.selectOption("Flock Noir");
  await summary.waitFor({ state: "hidden" });
  assert.match(await page.locator(".survey-files [role=status]").innerText(), /previous report/);
  await submit.click();
  await announcement.filter({ hasText: /Refused.*metadata/ }).waitFor();
  await read("noir", 5, 0);
  await read("missing", 6, 1, true);
  assert.match(await summary.innerText(), /skips/);
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Saved observations"]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  if (process.env.SURVEY_FILES_PROOF) await page.screenshot({ path: process.env.SURVEY_FILES_PROOF });

  await choose("partial");
  await submit.click();
  await announcement.filter({ hasText: /Refused.*Unfinished/ }).waitFor();
  assert.equal(await summary.isVisible(), false);
  assert.match(await page.locator(".survey-files [role=status]").innerText(), /previous report/);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries.at(-2).json.result);
  stale = true;
  await choose("noir");
  await submit.click();
  await announcement.filter({ hasText: /Refused.*changed/ }).waitFor();
  assert.deepEqual(deliveries.map(reply => reply.status), [200, 200, 200, 400, 200, 200, 400, 409]);
  assert.equal(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({ documentId: boot.documentId, revision: boot.revision + 1 });
  }), true);
  assert.equal(await submit.isDisabled(), true);
  await submit.evaluate(button => {
    window.workspace.destroy();
    button.disabled = false;
    button.click();
  });
  assert.equal(await picker.count(), 0);
  assert.equal(deliveries.length, 8);
  assert.deepEqual(errors, []);
  client.stdin.end();
  assert.equal((await closed)[0], 0);
});
