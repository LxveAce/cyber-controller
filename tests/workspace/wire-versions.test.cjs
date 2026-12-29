"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const path = "/work/settings/updates";
const label = "Read saved update status";

test("installed build and cached checks from the signed-in Updates page", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const client = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_versions"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(client, "close");
  t.after(async () => {
    client.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const replies = createInterface({input: client.stdout})[Symbol.asyncIterator]();
  let previous = Promise.resolve();
  function send(request) {
    previous = previous.then(async () => {
      client.stdin.write(JSON.stringify(request) + "\n");
      const line = await replies.next();
      assert.ok(!line.done, "The Flask client closed early");
      return JSON.parse(line.value);
    });
    return previous;
  }

  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1360, height: 960}});
  await page.clock.setFixedTime(new Date("2025-01-01T12:30:00Z"));
  const errors = [];
  const posts = [];
  let stale = false;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin || !(url.pathname.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke", "/api/work/describe"].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const event = request.postDataJSON();
    if (event && stale) event.revision++;
    const response = await send({path: url.pathname + url.search, method: request.method(),
      headers: request.headers(), body: event ? JSON.stringify(event) : null});
    if (["upkeep.read", "updates.installState", "updateChecks.read"].includes(event?.id)) {
      assert.deepEqual(event.request, event.id === "upkeep.read" ? {operation: null} : {});
      assert.equal(response.status, 200);
    } else if (event) posts.push({event, status: response.status, reply: JSON.parse(response.body)});
    await route.fulfill(response);
  });

  const report = page.getByRole("region", {name: "Local version evidence"});
  const button = page.getByRole("button", {name: label, exact: true});
  const raw = page.locator("#work-raw");
  // The install panel also reads the running version once on open.
  const openingRead = 1;
  async function compare(count) {
    assert.equal(posts.length, count);
    assert.equal(await send({reads: true}), count + openingRead);
    const {event, reply, status} = posts.at(-1);
    assert.equal(status, 200);
    assert.equal(event.id, "updates.status");
    assert.deepEqual(event.request, {});
    assert.equal(event.revision, reply.revision);
    assert.equal(event.documentId, reply.documentId);
    assert.ok(event.registryRevision);
    const result = JSON.parse(await raw.textContent());
    assert.deepEqual(result, reply.result);
    assert.doesNotMatch(JSON.stringify(result), /private-|https?:/);
    const [attempt, answer] = await send({evidence: true});
    assert.equal(result.update.checked_at, attempt.checked_at);
    assert.equal(result.update.reason ?? null, attempt.error_code);
    const reliable = result.last_reliable ?? result.update;
    assert.equal(reliable.checked_at, answer.checked_at);
    assert.equal(reliable.latest_tag, answer.latest_tag);
    assert.equal(reliable.behind, answer.behind);
    assert.equal(reliable.refused_by, answer.refused_by);
    assert.equal(reliable.latest_url, "[withheld]");
    return result;
  }

  await page.goto(origin + path);
  await report.filter({hasText: /up to date/i}).waitFor();
  assert.equal(await button.count(), 1);
  assert.match(await report.innerText(), /2\.0\.0/);
  assert.match(await report.innerText(), /30 minutes ago/);
  const first = await compare(1);
  assert.equal(first.installation.outcome, "same");
  const toggle = page.getByRole("button", {name: "Raw", exact: true});
  await toggle.click();
  await raw.waitFor({state: "visible"});
  assert.deepEqual(JSON.parse(await raw.innerText()), first);
  await toggle.click();
  assert.equal(await raw.evaluate(node => Boolean(node.compareDocumentPosition(
    document.querySelector('[aria-label="Local version evidence"]')) &
    Node.DOCUMENT_POSITION_FOLLOWING)), true);

  assert.equal(await send({change: true, reads: true}), 1 + openingRead);
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Settings", "Updates", label]) {
    await page.getByRole("menuitem", {name, exact: true}).focus();
    await page.keyboard.press("Enter");
  }
  await report.filter({hasText: /v4\.1\.0/}).waitFor();
  const second = await compare(2);
  assert.equal(second.installation.outcome, "unknown");
  assert.equal(second.update.status, "OFFLINE");
  const shown = await report.innerText();
  for (const words of [/offline/i, /1 minute ago/, /20 minutes ago/, /unverified/i,
    /withheld/i, /failed/i, /last reliable/i]) assert.match(shown, words);
  assert.match(shown, /could not confirm stable release status/i);
  assert.doesNotMatch(shown, /up to date|private-|is available/i);
  if (process.env.WIRE_VERSIONS_PROOF) {
    await page.screenshot({path: process.env.WIRE_VERSIONS_PROOF});
  }

  assert.equal(await send({staged: true, reads: true}), 2 + openingRead);
  await button.press("Enter");
  await report.filter({hasText: /downloaded and checked/}).waitFor();
  const staged = await compare(3);
  assert.equal(staged.install.tag, "v4.2.0");
  assert.match(await report.innerText(), /Upgraded from 1\.9\.0/);
  assert.match(await report.innerText(), /not installed yet/);
  assert.doesNotMatch(await report.innerText(), /offline|failed|unverified/i);

  assert.equal(await send({refused: true}), "record_failed");
  await button.press("Enter");
  const warning = "The installed version could not be saved. Check that the data folder is writable.";
  await report.getByText(warning, {exact: true}).waitFor();
  const refused = await compare(4);
  assert.equal(refused.installation.recorded, "1.9.0");
  assert.equal(refused.installation.warning, warning);
  assert.doesNotMatch(await report.innerText(), /Upgraded from/);

  stale = true;
  await button.press("Enter");
  await report.filter({hasText: /unavailable/i}).waitFor();
  assert.deepEqual(posts.map(item => item.status), [200, 200, 200, 200, 409]);
  assert.equal(await send({reads: true}), 4 + openingRead);
  assert.doesNotMatch(await report.innerText(), /v4\.2\.0/);
  assert.equal(await raw.textContent(), "");
  await button.evaluate(control => {
    window.workspace.destroy();
    control.click();
  });
  assert.equal(await button.count(), 0);
  assert.equal(await report.count(), 0);
  assert.equal(posts.length, 5);
  assert.deepEqual(errors, []);
});
