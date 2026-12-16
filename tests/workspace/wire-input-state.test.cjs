"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

test("the Receivers palette and page use the same signed-in read", async t => {
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_input_state"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(server, "close");
  t.after(() => server.stdin.end());
  const lines = createInterface({ input: server.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The Flask test client closed early");
    return JSON.parse(line.value);
  }

  const { html, assets } = await receive();
  const origin = "https://workspace.invalid";
  const home = "/work/devices/receivers";
  const page = await browser.newPage({ serviceWorkers: "block", reducedMotion: "reduce",
    viewport: { width: 1360, height: 920 } });
  page.setDefaultTimeout(8000);
  const errors = [];
  const deliveries = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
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
    server.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (message.event) deliveries.push(reply);
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const button = page.locator("#document").getByRole("button", { name: "Refresh", exact: true });
  const report = page.getByRole("region", { name: "Recorded receiver state" });
  const raw = page.locator('.work-results pre[aria-label="Result"]');
  await button.focus();
  assert.equal(deliveries.length, 0);
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", { name: "Find a page or command" }).fill("receivers.refresh");
  await page.keyboard.press("Enter");
  await report.getByText(/In use by reader/).waitFor();
  assert.equal(deliveries.length, 1);
  assert.equal(deliveries[0].json.result.sdr.receivers[0].available, false);
  assert.deepEqual(JSON.parse(await raw.textContent()), deliveries[0].json.result);
  assert.doesNotMatch(await raw.textContent(), /private-/);
  assert.match(await raw.textContent(), /\[withheld\]/);
  assert.ok(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Recorded receiver state"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  assert.match(await report.innerText(), /3 dropped/);
  assert.match(await report.innerText(), /Driver unavailable/);
  if (process.env.INPUT_STATE_PROOF) await page.screenshot({ path: process.env.INPUT_STATE_PROOF });

  await button.click();
  await report.getByText(/Lease available/).waitFor();
  assert.equal(deliveries.length, 2);
  const second = deliveries[1].json.result;
  assert.equal(second.sdr.receivers[0].owner, null);
  assert.equal(second.sdr.receivers[0].available, true);
  assert.deepEqual(JSON.parse(await raw.textContent()), second);
  assert.doesNotMatch(await report.innerText(), /In use by reader/);

  await button.click();
  await page.locator("#command-announcement").filter({ hasText: /^Refused/ }).waitFor();
  assert.deepEqual(deliveries.map(item => item.status), [200, 200, 409]);
  assert.equal(deliveries[2].json.refused, true);
  assert.equal(await report.textContent(), "");
  const first = deliveries[0].json;
  assert.equal(await page.evaluate(({ documentId, revision }) =>
    window.workspace.update({ documentId, revision: revision + 1, connected: false }), first), true);
  assert.equal(await button.isDisabled(), true);
  await button.evaluate(node => {
    window.workspace.destroy();
    node.disabled = false;
    node.click();
  });
  assert.equal(await button.count(), 0);
  assert.equal(await report.count(), 0);
  assert.equal(deliveries.length, 3);
  server.stdin.end();
  assert.equal((await closed)[0], 0);
  assert.deepEqual(errors, []);
});
