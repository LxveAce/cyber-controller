"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");
const panel = require("../../src/ui/web/workspace/pages/reports/drive-report/wire-comparison.json");
const declaration = require("../../src/ui/web/workspace/handlers/wire_comparison.json");

test("saved reads and the scoped stop have exact declarations", () => {
  assert.equal(panel.commands.length, 4);
  assert.deepEqual(declaration.bindings.map(item => item.id), panel.commands.map(item => item.id));
  for (const command of panel.commands) {
    const binding = declaration.bindings.find(item => item.id === command.id);
    assert.equal(binding.scope, panel.extends);
    assert.equal(binding.handler, command.handler);
    assert.deepEqual(binding.classes, command.dangerClass);
    assert.deepEqual(binding.classes, [command.id.endsWith("cancelRead") ? "STOP" : "READ"]);
    assert.deepEqual(binding.freeText || [], Object.keys(command.requestSchema)
      .filter(key => command.requestSchema[key] === "string"));
    assert.ok(command.prerequisites.some(rule => rule.capability === "local" && rule.equals));
    assert.ok(panel.replaces[command.id]);
  }
});

test("signed-in Drive shows saved parts, interrupted laps, cancellation and refusal", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_comparison"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const exit = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    app.stdin.end();
    await browser.close();
    assert.equal((await exit)[0], 0);
  });
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Signed-in client stopped");
    return JSON.parse(line.value);
  }
  const {ids: [a, b, broken, hidden]} = await receive();
  const page = await browser.newPage({serviceWorkers: "block", reducedMotion: "reduce",
    viewport: {width: 1440, height: 1000}});
  page.setDefaultTimeout(8500);
  const origin = "https://workspace.invalid";
  const errors = [], posts = [];
  let action = "", held, notify;
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) {
      errors.push(url.origin);
      return route.abort();
    }
    const path = url.pathname + url.search;
    if (!["/work/reports/drive-report", "/api/work/commands", "/api/work/invoke"].includes(path) &&
        !path.startsWith("/work/assets/") && !path.startsWith("/api/drive/sessions?view=diagnostics&")) {
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(request.headers()).filter(([key]) =>
      ["x-workspace-document", "x-csrf-token", "content-type"].includes(key)));
    const event = path === "/api/work/invoke" ? request.postDataJSON() : null;
    if (event) {
      assert.ok(Object.hasOwn(panel.replaces, event.id));
      assert.ok(headers["x-csrf-token"]);
      assert.equal(event.documentId, headers["x-workspace-document"]);
      assert.equal(request.method(), "POST");
      posts.push(event);
    }
    app.stdin.write(JSON.stringify({path, headers, method: request.method(),
      data: request.postData(), action: event ? action : ""}) + "\n");
    if (event) action = "";
    let reply = await receive();
    if (reply.paused) {
      held = route;
      notify();
      return;
    }
    if (reply.cancelled) {
      await held.fulfill({json: reply.cancelled});
      reply = await receive();
    }
    await route.fulfill(reply);
  });

  const [list, read, compare, cancel] = panel.commands;
  const container = page.locator("#document > section").filter({
    has: page.getByRole("heading", {name: panel.title, exact: true})});
  const button = command => container.getByRole("button", {name: command.label, exact: true});
  const first = container.getByLabel("Drive A", {exact: true});
  const second = container.getByLabel("Drive B", {exact: true});
  const scope = container.getByLabel("Report scope", {exact: true});
  const output = container.getByRole("region", {name: "Saved drive results"});
  const status = container.getByRole("status");
  const raw = page.locator("#work-raw");

  async function submit(command, mode = "", keyboard = false) {
    const before = posts.length;
    action = mode;
    const response = page.waitForResponse(r => r.url().endsWith("/api/work/invoke") &&
      r.request().postDataJSON().id === command.id);
    if (keyboard) {
      await page.keyboard.press("F10");
      for (const name of command.menuPath) {
        await page.getByRole("menuitem", {name, exact: true}).focus();
        await page.keyboard.press("Enter");
      }
    } else await button(command).click();
    const reply = await response;
    const body = await reply.json();
    assert.equal(posts.length, before + 1);
    if (mode === "stale" || mode === "deny") {
      assert.equal(reply.status(), mode === "stale" ? 409 : 403);
      assert.ok(body.refused);
      await page.locator("#command-announcement").filter({hasText: "Refused"}).waitFor();
      assert.equal(await output.locator("table").count(), 0);
      assert.equal(await raw.textContent(), "");
      return;
    }
    assert.equal(reply.status(), 200, body.error);
    await page.waitForFunction(kind => {
      const text = document.getElementById("work-raw").textContent;
      return text && JSON.parse(text).kind === kind;
    }, body.result.kind);
    assert.deepEqual(JSON.parse(await raw.textContent()), body.result);
    assert.doesNotMatch(await raw.textContent(), /private title|02:00:00/);
    return body.result;
  }

  await page.goto(origin + "/work/reports/drive-report");
  await button(list).waitFor();
  for (const command of panel.commands) assert.equal(await button(command).count(), 1);
  assert.equal(await button(read).isDisabled(), true);
  const listing = await submit(list);
  assert.equal(Object.keys(listing.drives).length, 4);
  await first.selectOption(a);
  await second.selectOption(b);
  for (const key of [a, b]) {
    await first.selectOption(key);
    const paused = new Promise(resolve => { notify = resolve; });
    action = "hold";
    await button(read).click();
    await paused;
    const stopped = await submit(cancel);
    assert.equal(stopped.state, "cancelled");
    assert.match(await status.innerText(), /Reading cancelled/);
    assert.equal(posts.at(-1).request.ticket, posts.at(-2).request.ticket);
  }

  await first.selectOption(a);
  await scope.selectOption("0");
  const part = await submit(read, "", true);
  assert.equal(part.result.rows, 3);
  assert.match(await status.innerText(), /WiGLE part 0/);
  assert.equal((await submit(read)).sources.A.cached, true);
  await scope.selectOption("1");
  assert.equal((await submit(read)).result.overview.wifi, 1);
  await scope.selectOption("-1");
  const whole = await submit(read);
  assert.equal(whole.result.overview.devices, 5);
  const content = await output.innerText();
  for (const expected of ["6 rows read", "import 6", "1, 3", "Security · D (53/100)",
    "Unknown or unrecognized · 1", "A ≥85", "Based on 3 Wi-Fi networks", "Based on 5 distinct",
    "Weakest -85 dBm", "Strongest -44 dBm", "420 s", "1 route break at row 5", "00:20 UTC"]) {
    assert.ok(content.includes(expected), expected + " missing from " + content);
  }
  assert.ok(content.includes("counted as Unknown at zero points") && !content.includes("included in Open"));
  const signal = output.getByRole("table", {name: "Peak Wi-Fi signal"});
  await signal.focus();
  assert.ok(await signal.evaluate(node => node === document.activeElement));
  assert.deepEqual(await signal.locator("meter").evaluateAll(nodes => nodes.map(node => node.value)),
    whole.result.signal.bins.map(row => row.count));
  assert.ok(await raw.evaluate(node => node.compareDocumentPosition(
    document.querySelector('[aria-label="Saved drive results"]')) & Node.DOCUMENT_POSITION_FOLLOWING));
  await page.locator(".ws-raw-toggle").click();
  await raw.waitFor();
  await page.locator(".ws-raw-toggle").click();

  await second.selectOption(b);
  const pair = await submit(compare, "", true);
  assert.equal(await page.locator(".ws-result-grids table").count(), 0);
  assert.deepEqual(pair.result.bands.map(row => row.b), [1, 0, 1]);
  assert.match(await output.innerText(), /Incomplete session.*3 dropped/);
  assert.match(await output.innerText(), /50%/);
  const save = output.getByRole("link", {name: /Save comparison/});
  async function exported() {
    return save.evaluate(async link => (await fetch(link.href)).json());
  }
  assert.deepEqual(await exported(), pair);
  await first.selectOption(b);
  await second.selectOption(a);
  const reverse = await submit(compare);
  assert.deepEqual(reverse.result.bands.map(row => row.b), [2, 1, 0]);
  assert.deepEqual(await exported(), reverse);
  await container.evaluate(node => node.scrollIntoView({block: "start"}));
  const proof = await page.screenshot();

  const refreshed = await submit(list, "append");
  assert.equal(refreshed.drives[b].recorded, 3);
  assert.equal((await submit(compare)).result.bands[0].a, 2);
  await first.selectOption(broken);
  assert.equal((await submit(read)).result.damaged_rows, 2);
  assert.match(await output.innerText(), /2 damaged or missing/);
  assert.match(await output.innerText(), /WiGLE · upload · 1 accepted · 2 rejected at import/);
  assert.doesNotMatch(await raw.textContent(), /private/);
  assert.equal((await submit(compare)).state, "damaged");
  assert.equal(await save.count(), 0);
  await first.selectOption(hidden);
  assert.equal((await submit(read)).state, "withheld");
  assert.match(await status.innerText(), /1 withheld/);

  await first.selectOption(a);
  await second.selectOption(b);
  await submit(read);
  await submit(read, "stale", true);
  for (const command of [compare, read, cancel, list]) await submit(command, "deny");
  assert.deepEqual(errors, []);
  const count = posts.length;
  assert.ok(await page.evaluate(() => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return window.workspace.update({documentId: boot.documentId, revision: boot.revision + 1});
  }));
  assert.equal(await button(read).isDisabled(), true);
  await button(list).evaluate(node => {
    window.workspace.destroy();
    node.click();
  });
  assert.equal(await container.count(), 0);
  assert.equal(posts.length, count);
  if (process.env.WIRE_COMPARISON_PROOF) {
    await writeFile(process.env.WIRE_COMPARISON_PROOF, proof, {flag: "wx"});
  }
});
