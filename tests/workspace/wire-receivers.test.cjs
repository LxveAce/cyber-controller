"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const home = "/work/devices/receivers";
const invoke = "/api/work/invoke";

test("compare two recordings by keyboard and form, then refuse a closed document", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_receivers"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "close");
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    server.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The signed-in test client stopped");
    return JSON.parse(line.value);
  }

  const [first, second] = await receive();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1360, height: 1180}});
  page.setDefaultTimeout(8000);
  const posts = [];
  const errors = [];
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const {origin, pathname: path} = new URL(request.url());
    if (origin !== "http://localhost" || !(path.startsWith("/work/assets/") ||
        [home, invoke, "/api/work/commands"].includes(path))) return route.abort();
    const headers = {};
    for (const key of ["content-type", "x-csrf-token", "x-workspace-document"]) {
      if (request.headers()[key]) headers[key] = request.headers()[key];
    }
    server.stdin.write(JSON.stringify({path, method: request.method(), headers,
      body: request.postData()}) + "\n");
    const {body, contentType, status, calls} = await receive();
    if (path === invoke) posts.push({event: request.postDataJSON(), status, calls, reply: JSON.parse(body)});
    await route.fulfill({body, contentType, status});
  });

  await page.goto("http://localhost" + home);
  const compare = page.getByRole("button", {name: "Compare receiver load", exact: true});
  const form = page.locator("form").filter({has: compare});
  const readings = form.locator("textarea");
  const report = page.getByRole("region", {name: "Receiver load comparison"});
  const raw = page.locator("#work-raw");
  await compare.waitFor();
  assert.equal(await compare.count(), 1);
  assert.ok(await compare.isDisabled());
  await form.getByLabel("Interface").fill("wifi0");
  await readings.fill(first);
  await compare.focus();
  await page.keyboard.press("Control+k");
  await page.getByRole("combobox", {name: "Find a page or command"}).fill("receivers.load");
  await page.keyboard.press("Enter");
  await report.getByText("3 samples", {exact: true}).waitFor();
  assert.equal(posts.length, 1);
  assert.equal(posts[0].event.request.readings, first);
  assert.equal(posts[0].event.revision, posts[0].reply.revision);
  assert.equal(posts[0].event.documentId, posts[0].reply.documentId);
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  assert.deepEqual(JSON.parse(await raw.textContent()), posts[0].reply.result);
  assert.doesNotMatch(await raw.textContent(), /private-/);
  assert.ok(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Receiver load comparison"]')) & Node.DOCUMENT_POSITION_FOLLOWING)));
  const text = await report.innerText();
  for (const value of ["5 samples", "50%", "180 mA", "recording", "Managed · Verified"]) {
    assert.ok(text.includes(value), value);
  }
  await report.scrollIntoViewIfNeeded();
  if (process.env.RECEIVERS_PROOF) await page.screenshot({path: process.env.RECEIVERS_PROOF});

  await form.getByLabel("Interface").fill("wifi1");
  await form.getByLabel("Window (ms)").fill("500");
  await readings.fill(second);
  assert.equal(await report.textContent(), "");
  await compare.click();
  await report.getByText("7 samples", {exact: true}).waitFor();
  assert.equal(posts.length, 2);
  assert.deepEqual(JSON.parse(await raw.textContent()), posts[1].reply.result);
  assert.equal(posts[1].event.request.readings, second);
  assert.match(await report.innerText(), /0 to 500 ms/);
  assert.match(await report.innerText(), /2 samples/);
  assert.match(await report.innerText(), /Stale · Unknown/);
  assert.match(await report.innerText(), /identity changed/);
  assert.match(await report.innerText(), /Unknown · Unresolved/);
  assert.doesNotMatch(await report.innerText(), /Verified|180 mA/);

  await compare.click();
  await page.locator("#command-announcement").filter({hasText: /^Refused/}).waitFor();
  assert.deepEqual(posts.map(p => [p.status, p.calls]), [[200, 1], [200, 1], [409, 0]]);
  assert.equal(posts[2].reply.refused, true);
  assert.equal(await report.textContent(), "");
  await page.evaluate(({documentId, revision}) => window.workspace.update({
    documentId, revision: revision + 1, connected: false
  }), posts[0].reply);
  assert.ok(await compare.isDisabled());
  await compare.evaluate(button => {
    window.workspace.destroy();
    button.disabled = false;
    button.click();
  });
  assert.equal(await compare.count(), 0);
  assert.equal(await report.count(), 0);
  assert.equal(posts.length, 3);
  assert.deepEqual(errors, []);
});
