"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { writeFileSync } = require("node:fs");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { receipt } = require("../../src/ui/web/workspace/kit/frame.js");

test("each board keeps its own evidence and only a device can confirm a stop", () => {
  const results = [
    { port: "A", status: "unknown" },
    { port: "B", status: "failed", kind: "broken_link" },
    { port: "C", status: "sent" },
    { port: "D", status: "failed", written: 1, of: 2 },
    { port: "E", status: "sent", stop_confirmed: true },
  ];
  const skipped_boards = [{ port: "F", reason: "Not connected" }];
  const { rows } = receipt(200, { results, skipped_boards });
  assert.deepEqual(rows.map(row => [row.port, row.outcome, row.confirmed]), [
    ["A", "Unknown", false], ["B", "Broken link", false], ["C", "Sent", false],
    ["D", "Partly written", false], ["E", "Sent", true], ["F", "Skipped", false],
  ]);
  assert.equal(rows.at(-1).details, skipped_boards[0].reason);
  assert.equal(receipt(0, null, results).rows.every(row => row.outcome === "Unknown"), true);
});

test("mounted Broadcast uses the signed-in factory over pipes", async t => {
  let chromium;
  try {
    ({ chromium } = require("playwright-core"));
  } catch {
    return t.skip("Could not load playwright-core.");
  }
  let browser;
  try {
    browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  } catch (error) {
    if (/distribution 'chrome' is not found|executable doesn't exist|spawn .*chrome.* ENOENT/i.test(error.message)) {
      return t.skip("Chrome is not installed.");
    }
    throw error;
  }
  t.after(() => browser.close());
  const page = await browser.newPage({ serviceWorkers: "block", viewport: { width: 1440, height: 900 } });
  const python = spawn("py", ["-3.12", "-m", "tests.workspace.test_wire_receipts"],
    { windowsHide: true, stdio: ["pipe", "pipe", "ignore"] });
  const closed = once(python, "close");
  t.after(async () => {
    python.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  const replies = createInterface({ input: python.stdout })[Symbol.asyncIterator]();
  let queue = Promise.resolve();
  function flask(request) {
    queue = queue.then(async () => {
      python.stdin.write(JSON.stringify(request) + "\n");
      const reply = await replies.next();
      assert.ok(!reply.done, "test client closed");
      return JSON.parse(reply.value);
    });
    return queue;
  }

  const calls = [];
  const errors = [];
  const origin = "https://workspace.invalid";
  page.on("pageerror", error => errors.push(error.message));
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const path = url.pathname;
    const stop = path === "/api/broadcast/intent" && request.method() === "POST" &&
      request.postData() === JSON.stringify({ verb: "stop_all" });
    if (url.origin !== origin || !(path.startsWith("/work/") ||
        ["/api/work/commands", "/api/work/invoke"].includes(path) || stop)) {
      return route.abort();
    }
    const headers = {};
    for (const key of ["content-type", "x-csrf-token", "x-workspace-document"]) {
      if (request.headers()[key]) headers[key] = request.headers()[key];
    }
    const reply = await flask({ path, method: request.method(), headers, data: request.postData() });
    if (path === "/api/work/invoke" || stop) {
      calls.push({ ...reply, event: request.postDataJSON(), payload: JSON.parse(reply.body) });
    }
    await route.fulfill({ status: reply.status, body: reply.body, contentType: reply.contentType });
  });
  await page.goto(origin + "/work/operate/broadcast");
  const look = page.locator("#document").getByRole("button", { name: "Look again" });
  const raw = page.locator("#document pre[aria-label=Result]");
  const availability = page.getByRole("table", { name: "Last availability check" });
  const menu = name => page.getByRole("menuitem", { name, exact: true });
  await page.waitForFunction(() => window.workspace || document.querySelector("#command-announcement").textContent);
  assert.deepEqual(errors, []);
  assert.equal(await page.locator("#command-announcement").textContent(), "");
  assert.equal(await look.locator("..").locator("span").innerText(),
    "Check availability here. Use the Send panel to send and view receipts.");
  assert.ok(await page.getByRole("region", { name: "Send to checked boards" }).isVisible());
  await menu("Tools").press("Enter");
  await menu("Operate").press("ArrowRight");
  await menu("Broadcast").press("ArrowRight");
  await menu("Look again").press("Enter");
  await availability.waitFor();
  assert.equal(calls.length, 1);
  const first = calls[0];
  assert.equal(first.event.id, "broadcast.look");
  assert.deepEqual(first.event.request, {});
  assert.equal(first.status, 200);
  assert.equal(first.plans, first.payload.result.length);
  assert.deepEqual(JSON.parse(await raw.textContent()), first.payload.result);
  assert.ok(first.payload.result.every(item => item.signature === "[withheld]"));
  const boards = first.payload.result.flatMap(item => item.plan.boards);
  assert.ok(boards.length > 0);
  assert.ok(boards.every(board => board.lines.every(line => line === "[withheld]")));
  assert.equal(await raw.evaluate(node => !!(node.compareDocumentPosition(
    document.querySelector("#document table")) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  assert.match(await availability.innerText(), /lab-only|illegal-tx/);
  await flask({ drop: true });
  await look.press("Enter");
  await page.waitForFunction(() => JSON.parse(document.querySelector("#document pre").textContent)
    .every(item => item.ready === 0));
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[1].event, first.event);
  assert.notEqual(calls[1].payload.revision, first.payload.revision);
  assert.notDeepEqual(calls[1].payload.result, first.payload.result);
  assert.deepEqual(JSON.parse(await raw.textContent()), calls[1].payload.result);
  assert.equal(await page.locator("#toolbar #stop-all").count(), 1);
  const receipts = page.locator("#receipts #presses table");
  const alsoAsked = "Also asked to stop in the app: the Drive session.";
  await flask({ drive: true });
  for (const count of [1, 2]) {
    await page.keyboard.press("Control+Shift+F12");
    await receipts.filter({ hasText: "Press " + count }).getByText("Skipped").first().waitFor();
    // Only the first press found the Drive session running.
    assert.equal((await receipts.first().locator("caption").textContent()).includes(alsoAsked), count === 1);
    assert.equal((await page.locator("#stop-status").textContent()).includes(alsoAsked), count === 1);
    assert.equal(await receipts.count(), count);
    assert.equal(calls.length, count + 2);
    const stop = calls.at(-1);
    assert.deepEqual(stop.event, { verb: "stop_all" });
    assert.equal(stop.status, 409);
    assert.deepEqual(stop.payload.field_stopped, count === 1 ? ["drive"] : undefined);
    assert.equal(stop.plans, 1);
    assert.deepEqual(JSON.parse(await raw.textContent()), calls[1].payload.result);
    const rows = receipts.first().locator("tbody tr");
    assert.equal(await rows.count(), 2);
    assert.equal(stop.payload.skipped.length, 2);
    for (const [index, board] of stop.payload.skipped.entries()) {
      const row = await rows.nth(index).innerText();
      assert.ok(row.includes(board.port) && row.includes(board.reason));
      assert.match(row, /Skipped\s+Unconfirmed/);
    }
    assert.equal(await page.locator("dialog[open]").count(), 0);
  }
  const png = await page.screenshot();
  // Opening four more documents expires the original in the signed-in session.
  for (let i = 0; i < 4; i++) {
    const next = await flask({ path: "/work/operate/broadcast", method: "GET" });
    assert.equal(next.status, 200);
  }
  await look.press("Enter");
  await page.locator("#command-announcement").filter({ hasText: "Refused." })
    .waitFor({ state: "attached" });
  assert.deepEqual(calls.at(-1).event, first.event);
  assert.equal(calls.at(-1).status, 409);
  assert.equal(calls.at(-1).plans, 0);
  assert.deepEqual(JSON.parse(await raw.textContent()), calls[1].payload.result);
  const detached = await look.evaluate(button => {
    const host = document.querySelector("#document");
    const plans = host.querySelector("[aria-live]");
    const raw = host.querySelector("pre");
    window.workspace.destroy();
    const previous = plans.firstElementChild;
    host.dispatchEvent(new CustomEvent("result", { detail: [] }));
    button.click();
    return !button.isConnected && !plans.isConnected && !raw.style.overflow &&
      plans.firstElementChild === previous;
  });
  assert.ok(detached);
  assert.equal(calls.length, 5);
  assert.equal(await page.locator("#document > *").count(), 0);
  assert.deepEqual(errors, []);
  if (process.env.RECEIPTS_PROOF) writeFileSync(process.env.RECEIPTS_PROOF, png, { flag: "wx" });
});
