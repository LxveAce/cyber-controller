"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");
const panel = require("../../src/ui/web/workspace/pages/scan/aircraft/wire-air.json");
const binding = require("../../src/ui/web/workspace/handlers/wire_air.json");

test("the local reader replaces only the preview file command", () => {
  const [command] = panel.commands;
  assert.deepEqual(panel.replaces, { [command.id]: "aircraft.file" });
  assert.deepEqual(binding.bindings, [{
    scope: "aircraft", id: command.id, handler: command.handler,
    classes: ["READ"], freeText: Object.keys(command.requestSchema)
  }]);
  assert.deepEqual(command.prerequisites.map(rule => [rule.capability, rule.equals]), [["local", true]]);
});

test("the mounted aircraft page measures each selected file once and refuses stale reads", async t => {
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_air"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(client, "close");
  t.after(() => client.stdin.end());
  const lines = createInterface({ input: client.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.equal(line.done, false, "Desktop client stopped before replying");
    return JSON.parse(line.value);
  }

  const shell = await receive();
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1360, height: 900 } });
  page.setDefaultTimeout(8000);
  const origin = "https://workspace.invalid";
  const errors = [];
  const replies = [];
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
      Object.assign(message, { event, csrf: headers["x-csrf-token"], file, stale });
    }
    client.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) replies.push(reply);
    await route.fulfill(reply);
  });

  await page.goto(origin + shell.page);
  const picker = page.getByLabel("Aircraft file", { exact: true });
  const submit = page.getByRole("button", { name: "Check aircraft continuity", exact: true });
  const report = page.getByRole("region", { name: "Aircraft continuity" });
  const raw = page.locator("#work-raw");
  const announcement = page.locator("#command-announcement");
  await picker.waitFor();
  assert.equal(await submit.count(), 1);
  assert.equal(await submit.isDisabled(), true);

  async function select(name, buffer = Buffer.from(shell.files[name])) {
    file = name;
    await picker.setInputFiles({ name: name + ".jsonl", mimeType: "application/x-ndjson", buffer });
    await report.waitFor({ state: "hidden" });
    if (buffer.length <= 48000) await page.locator(".air-continuity button:enabled").waitFor();
  }

  async function verify(count, windows) {
    await report.waitFor();
    assert.equal(replies.length, count);
    const result = replies.at(-1).json.result;
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.equal(result.continuity.windows.length, windows);
    assert.equal(result.continuity.lost_before_save, null);
    assert.deepEqual(result.continuity.withheld, ["identifiers", "coordinates"]);
    assert.doesNotMatch(await raw.textContent(), /PRIVATE|ABC123|42\.625/);
    assert.match(await report.innerText(), /saved receiver times/);
    assert.equal(await report.locator("table").first().locator("tbody tr").count(), windows);
  }

  await select("large", Buffer.alloc(48001));
  assert.equal(await submit.isDisabled(), true);
  assert.match(await page.locator(".air-continuity [role=status]").innerText(), /48,000/);
  await select("short");
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Find a page or command" }).fill("Check aircraft continuity");
  await page.keyboard.press("Enter");
  await verify(1, 1);
  assert.doesNotMatch(await report.innerText(), /Stale position|silence/);

  await select("gap");
  await submit.click();
  await verify(2, 2);
  assert.match(await report.innerText(), /180 s\s+silence/);
  assert.match(await report.innerText(), /Stale position/);
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector(".air-continuity")) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  assert.deepEqual(JSON.parse(await raw.innerText()), replies[1].json.result);
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor({ state: "hidden" });
  if (process.env.AIR_PROOF) await page.screenshot({ path: process.env.AIR_PROOF });

  await select("bad");
  await submit.click();
  await announcement.filter({ hasText: /Refused.*line 2/ }).waitFor();
  assert.equal(await report.isVisible(), false);
  assert.deepEqual(JSON.parse(await raw.textContent()), replies[1].json.result);
  stale = true;
  await select("short");
  await submit.click();
  await announcement.filter({ hasText: /Refused.*changed/ }).waitFor();
  assert.equal(await report.isVisible(), false);
  assert.deepEqual(replies.map(reply => reply.status), [200, 200, 400, 409]);

  assert.equal(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({ documentId: boot.documentId, revision: boot.revision + 1 });
  }), true);
  assert.equal(await submit.isDisabled(), true);
  await select("gap");
  await submit.evaluate(button => {
    const form = button.form;
    window.workspace.destroy();
    form.dispatchEvent(new Event("submit", { cancelable: true }));
  });
  assert.equal(await picker.count(), 0);
  assert.equal(replies.length, 4);
  assert.deepEqual(errors, []);
  client.stdin.end();
  assert.equal((await closed)[0], 0);
});
