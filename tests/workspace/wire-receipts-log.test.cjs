"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {createHash} = require("node:crypto");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const origin = "https://workspace.invalid";
const sharing = "/work/reports/sharing";
const commands = "/api/work/commands";
const invoke = "/api/work/invoke";
const digest = text => createHash("sha256").update(text).digest("hex");

function client(t) {
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_receipts_log"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    app.stdin.end();
    assert.equal((await exit)[0], 0);
  });
  return async message => {
    app.stdin.write(JSON.stringify(message) + "\n");
    const reply = await replies.next();
    assert.equal(reply.done, false, "Test client exited");
    return JSON.parse(reply.value);
  };
}

test("compare file versions and retained destination counts through the signed-in shell", async t => {
  const browser = await chromium.launch({headless: true, channel: "chrome",
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const flask = client(t);
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1460, height: 1080}});
  page.setDefaultTimeout(9000);
  const errors = [], posts = [];
  let registry;
  page.on("pageerror", error => errors.push(error.message));
  await require("./workspace-route.cjs")(page, origin, async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    if (url.origin !== origin || url.search ||
        !(path.startsWith("/work/assets/") || [sharing, commands, invoke].includes(path))) {
      errors.push(path);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const data = request.postData();
    const response = await flask({path, method: request.method(), headers, data});
    if (path === commands) registry = JSON.parse(response.body);
    if (path === invoke) posts.push({event: JSON.parse(data), csrf: headers["x-csrf-token"],
      status: response.status, reply: JSON.parse(response.body)});
    return route.fulfill(response);
  });

  await page.goto(origin + sharing);
  const panel = page.locator("#document .reports-sharing");
  const destination = panel.getByRole("combobox", {name: "Destination"});
  const file = panel.locator('input[type="file"]');
  const button = panel.getByRole("button", {name: "Read receipts", exact: true});
  const raw = page.locator("#work-raw");
  const totals = panel.getByRole("table", {name: /Queue and totals/});
  const receipts = panel.getByRole("table", {name: /Receipts by file/});
  await button.waitFor();
  assert.equal(await panel.count(), 1);
  assert.equal(await button.count(), 1);
  assert.equal(posts.length, 0);
  const [boot] = JSON.parse(await page.locator("#workspace-config").textContent());
  assert.ok(!boot.capabilities.fixture);
  const command = registry.commands.find(item => item.id === "sharing.receipts");
  assert.deepEqual(command.dangerClass, ["READ"]);
  assert.ok(!registry.commands.some(item => item.id === "sharing.state"));
  await page.locator(".ws-raw-toggle").click();

  async function choose(text) {
    await file.setInputFiles({name: "sample.csv", mimeType: "text/csv", buffer: Buffer.from(text)});
    await panel.getByRole("status").filter({hasText: "Read receipts to check"}).waitFor();
    assert.equal(await receipts.count(), 0);
    assert.equal(await raw.textContent(), "");
  }

  async function check(count, service, content) {
    await receipts.waitFor();
    assert.equal(posts.length, count);
    const {event, csrf, status, reply} = posts.at(-1);
    assert.equal(status, 200);
    assert.equal(csrf, boot.csrf);
    assert.deepEqual(event, {id: command.id, documentId: boot.documentId, revision: boot.revision,
      registryRevision: registry.revision, request: {destination: service,
        nameHash: content ? digest("sample.csv") : "", sha256: content ? digest(content) : ""}});
    const result = JSON.parse(await raw.textContent());
    assert.deepEqual(result, reply.result);
    assert.equal(await raw.isVisible(), true);
    assert.ok(await raw.evaluate(node => node.getBoundingClientRect().bottom <=
      document.querySelector(".reports-sharing").getBoundingClientRect().top));
    const source = await flask({evidence: true});
    assert.equal(source.reads, count);
    assert.equal(result.saveFailures, source.state.failures);
    assert.deepEqual(result.withheld, ["names", "paths", "details", "references"]);
    assert.doesNotMatch(await raw.textContent(), /private|\.csv/);
    const services = service === "all" ? Object.keys(source.state.services) : [service];
    assert.deepEqual(Object.keys(result.destinations).sort(), services.sort());
    const rows = result.ledger.receipts;
    const expected = Object.entries(source.entries).flatMap(([key, group]) =>
      services.filter(name => group[name]).map(name => ({
        fileId: digest(key.split(" [")[0]), destination: name, ...group[name]
      })));
    assert.equal(rows.length, expected.length);
    for (const item of expected) {
      const row = rows.find(row => row.fileId === item.fileId && row.destination === item.destination &&
        row.sha256 === (item.sha256 ?? null));
      assert.ok(row);
      for (const key of ["time", "state", "tries", "sent"]) assert.equal(row[key], item[key] ?? null);
    }
    for (const name of services) {
      const summary = result.destinations[name];
      const original = source.state.services[name];
      for (const key of ["waiting", "sent", "refused", "nothing", "unconfirmed"]) assert.equal(summary[key], original[key]);
      assert.equal(summary.held, original.blocked);
      assert.equal(summary.busy, source.state.current.service === name);
    }
    assert.equal(await totals.locator("tbody tr").count(), services.length);
    assert.equal(await receipts.locator("tbody tr").count(), expected.length);
    assert.equal(await page.locator(".ws-result-grids table").count(), 0);
    return result;
  }

  await page.keyboard.press("F10");
  for (const name of command.menuPath) {
    await page.getByRole("menuitem", {name, exact: true}).focus();
    await page.keyboard.press("Enter");
  }
  const all = await check(1, "all", "");
  assert.equal(all.destinations.wigle.pending, 2);
  assert.equal(all.destinations.wigle.accepted, 1);
  assert.equal(all.destinations.wigle.unconfirmed, 1);
  assert.equal(all.ledger.receipts.find(row => row.state === "unconfirmed").queued, null);
  assert.match(await totals.innerText(), /Answered without confirming/i);
  assert.equal(await totals.locator("tbody tr").filter({hasText: "WiGLE"}).locator("td").last().innerText(), "1");
  assert.match(await panel.innerText(), /Some ledger data could not be read/);
  assert.match(await receipts.innerText(), /Answered without confirming/i);
  assert.doesNotMatch(await receipts.innerText(), /private|\.csv/);
  assert.match(await totals.innerText(), /WiGLE\s+2 \/ 8\s+No\s+3\s+2\s+1\s+0\s+1/);
  assert.match(await totals.innerText(), /WDG Wars\s+No\s+Yes/);
  assert.match(await panel.innerText(), /One receipt failed to save/);

  await destination.selectOption("wigle");
  await choose("first");
  await button.press("Enter");
  const first = await check(2, "wigle", "first");
  const matching = receipts.locator("tbody tr").filter({hasText: "This file"});
  assert.equal(await matching.count(), 1);
  assert.match(await matching.innerText(), /Accepted/);
  await destination.selectOption("all");
  await choose("second");
  await button.press("Enter");
  const second = await check(3, "all", "second");
  assert.notDeepEqual(first.ledger, second.ledger);
  assert.equal(await matching.count(), 2);
  assert.match(await matching.filter({hasText: "WiGLE"}).innerText(), /Pending/);
  assert.match(await matching.filter({hasText: "Wardrift"}).innerText(), /Accepted/);
  assert.match(await receipts.innerText(), /Stale receipt\s+Accepted/);
  assert.match(await receipts.innerText(), /Contents unknown\s+Refused/);
  assert.ok(await receipts.evaluate(node => node.scrollWidth <= node.parentElement.clientWidth));
  const proof = await page.screenshot();
  await page.setViewportSize({width: 640, height: 720});
  assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
  await page.setViewportSize({width: 1460, height: 1080});
  if (process.env.WIRE_RECEIPTS_LOG_PROOF) await writeFile(process.env.WIRE_RECEIPTS_LOG_PROOF, proof);

  await destination.selectOption("wigle");
  await choose("third");
  await button.press("Enter");
  await check(4, "wigle", "third");
  assert.match(await matching.innerText(), /Answered without confirming/);
  assert.match(await receipts.innerText(), /Stale receipt\s+Accepted/);

  await flask({expire: true});
  await destination.selectOption("wardrift");
  await choose("third");
  await button.press("Enter");
  await page.locator("#command-announcement").filter({hasText: /Refused.*document changed/})
    .waitFor({state: "attached"});
  assert.equal(posts.at(-1).status, 409);
  assert.equal((await flask({evidence: true})).reads, 4);
  assert.equal(await receipts.count(), 0);
  assert.equal(await raw.textContent(), "");
  await button.evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await panel.count(), 0);
  assert.equal(posts.length, 5);
  assert.deepEqual(errors, []);
});
