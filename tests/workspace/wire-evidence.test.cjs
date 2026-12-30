"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {writeFile} = require("node:fs/promises");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");
const workspaceRoute = require("./workspace-route.cjs");

const origin = "https://workspace.invalid";
const path = "/work/analyze/evidence";
const invoke = "/api/work/invoke";
const describe = "/api/work/describe";
const surveyId = "surveySession.state";
const finderId = "finder.read";
const commands = "/api/work/commands";
const exportId = "evidence.exportHistory";
const reconId = "reconHistory.refresh";
// These panels read by themselves, beside what this test presses.
const beside = [reconId, surveyId, finderId];

test("Evidence reads the selected history once, clears refused reads and unmounts", {timeout: 60000}, async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_wire_evidence"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const exited = once(app, "exit");
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    await browser.close();
    app.stdin.end();
    assert.equal((await exited)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block", viewport: {width: 1480, height: 1120}});
  page.setDefaultTimeout(8000);
  const posts = [];
  const errors = [];
  let snapshot;
  let refusal;
  let loseReceipt = false;
  page.on("pageerror", error => errors.push(error.message));
  await workspaceRoute(page, origin, async route => {
    const req = route.request();
    const url = new URL(req.url());
    if (url.origin !== origin || (url.search && url.pathname !== describe) || !(url.pathname.startsWith("/work/assets/") ||
        [path, commands, describe, invoke].includes(url.pathname))) {
      errors.push(url.pathname);
      return route.abort();
    }
    const headers = Object.fromEntries(Object.entries(req.headers()).filter(([key]) =>
      ["x-workspace-document", "x-workspace-request", "x-csrf-token", "x-workspace-decision",
        "x-workspace-confirm", "content-type"].includes(key)));
    const event = url.pathname === invoke ? req.postDataJSON() : null;
    if (event) {
      assert.equal(req.method(), "POST");
      assert.ok(["evidence.history", exportId, ...beside].includes(event.id));
      assert.ok(headers["x-csrf-token"]);
      assert.equal(event.documentId, headers["x-workspace-document"]);
      assert.equal(event.registryRevision, snapshot.revision);
      if (beside.includes(event.id)) {
        // Sent as it is.
      } else if (refusal === 403) headers.Forwarded = "for=192.0.2.1";
      else if (refusal === 409) event.revision++;
    }
    const data = event ? JSON.stringify(event) : null;
    app.stdin.write(JSON.stringify({method: req.method(), path: url.pathname + url.search, headers, data}) + "\n");
    const line = await lines.next();
    assert.ok(!line.done, url.pathname);
    const response = JSON.parse(line.value);
    if (url.pathname === commands) snapshot = JSON.parse(response.body);
    if (event && !beside.includes(event.id)) posts.push({event, status: response.status, reply: JSON.parse(response.body)});
    if (loseReceipt && event?.id === exportId && headers["x-workspace-confirm"]) {
      loseReceipt = false;
      return route.abort();
    }
    await route.fulfill(response);
  });

  const section = name => page.locator("#document > section").filter({
    has: page.getByRole("heading", {name, exact: true})
  });
  const panel = section("Observation history");
  const recon = section("Recon history");
  const button = panel.getByRole("button", {name: "Review evidence", exact: true});
  const save = panel.getByRole("button", {name: /Export redacted evidence/});
  const source = panel.getByRole("combobox", {name: "History"});
  const filter = panel.getByRole("combobox", {name: "Show"});
  const order = panel.getByRole("combobox", {name: "Sort by"});
  const raw = page.locator("#work-raw");
  const rows = panel.locator("summary");
  const statusLine = panel.getByRole("status");
  const announcement = page.locator("#command-announcement");
  async function menu() {
    await page.keyboard.press("F10");
    for (const name of ["View", "Analyze", "Evidence", "Review evidence"]) {
      await page.getByRole("menuitem", {name, exact: true}).focus();
      await page.keyboard.press("Enter");
    }
  }
  const answered = () => page.waitForResponse(r => r.url() === origin + invoke &&
    !beside.includes(r.request().postDataJSON().id));
  async function run(action, status = 200) {
    refusal = status;
    const count = posts.length;
    const pending = answered();
    await action();
    assert.equal((await pending).status(), status);
    const {event, reply} = posts.at(-1);
    if (status !== 200) {
      assert.ok(reply.refused);
      if (action === menu) {
        await announcement.filter({hasText: reply.error}).waitFor();
        assert.equal(await rows.count(), JSON.parse(await raw.textContent()).shown);
      } else if (event.id === exportId) {
        await statusLine.filter({hasText: "Export not saved."}).waitFor();
        assert.ok((await statusLine.textContent()).includes(reply.error));
        assert.equal(await rows.count(), JSON.parse(await raw.textContent()).shown);
      } else {
        await statusLine.filter({hasText: "Could not read evidence."}).waitFor();
        assert.ok((await statusLine.textContent()).includes(reply.error));
        assert.equal(await raw.textContent(), "");
        assert.equal(await rows.count(), 0);
      }
    } else {
      const result = reply.result;
      await panel.getByRole("status").filter({hasText: result.shown + " of " + result.total}).waitFor();
      assert.deepEqual(result.selection, event.request);
      assert.deepEqual(JSON.parse(await raw.textContent()), result);
      assert.equal(await rows.count(), result.shown);
      assert.doesNotMatch(await raw.textContent(), /private|25:DF|example.invalid|aa:bb|1581F5|37\.77|122\.42|COM7/);
      assert.deepEqual(await rows.evaluateAll(items => items.map(r => r.querySelector("span").firstChild.textContent)),
        result.history.rows.map(row => row.category));
    }
    assert.equal(posts.length, count + 1);
    return reply.result;
  }

  await page.goto(origin + path);
  await button.waitFor();
  const savedLog = recon.locator("tbody tr").filter({hasText: /recon_\d{8}-\d{6}\.jsonl/});
  await savedLog.waitFor();
  assert.deepEqual(posts, []);
  assert.ok(await save.isDisabled());
  assert.equal(await button.count(), 1);
  const latest = await run(menu);
  assert.equal(latest.history.references.length, 2);
  assert.equal(latest.gaps.brokenReferences, 1);
  assert.equal(latest.gaps.damaged, 1);
  assert.equal(latest.gaps.withheld, 2);
  await page.locator(".ws-raw-toggle").click();
  assert.ok(await raw.isVisible());
  assert.ok(await raw.evaluate((node, panel) =>
    node.compareDocumentPosition(panel) & Node.DOCUMENT_POSITION_FOLLOWING, await panel.elementHandle()));
  await page.locator(".ws-raw-toggle").click();

  const [second, first, measured] = latest.recordings;
  const pair = latest.recordings.at(-1);
  const reports = await run(() => source.selectOption({label: "Drive " + pair}));
  assert.equal(reports.total, 2);
  for (const [name, grade, signal, time, family, reason] of [
    ["Drone detector report · Drone detector", "high", -63, "00:00:12", "board",
      "Detector board · host receipt · Identity and position self-reported"],
    ["Dragon report · Dragon", "medium", -52, "00:00:08", "dragon", "External detector · host receipt"]
  ]) {
    const report = panel.getByRole("group", {name, exact: true});
    const summary = await report.innerText();
    for (const text of [...name.split(" · "), grade, signal + " dBm", "2025-01-01 " + time + " UTC", "× 1"]) {
      assert.ok(summary.includes(text), summary);
    }
    await report.click();
    const expanded = await report.innerText();
    assert.ok(expanded.includes(reason), expanded);
    assert.match(expanded, new RegExp("Source\\s+" + family + "\\b"));
  }
  assert.deepEqual(await run(() => button.click()), reports);
  const saved = await run(() => source.selectOption(measured));
  assert.equal(saved.gaps.brokenReferences, 0);
  assert.ok(await panel.getByText("No references recorded", {exact: true}).isVisible());
  assert.deepEqual([saved.gaps.delayed, saved.gaps.candidateDrops, saved.gaps.suppressed], [256, 1, 3]);
  assert.match(await panel.innerText(), /Candidates queued over 1 s 256.*Candidates dropped 1.*Suppressed notices 3/);
  const before = await run(() => source.selectOption(first));
  assert.equal(await panel.getByText("No references recorded", {exact: true}).count(), 0);
  const after = await run(() => source.selectOption(second));
  assert.deepEqual(before.history.rows.slice(0, 2).map(r => r.signal), [-60, -35]);
  assert.deepEqual(after.history.rows.slice(0, 2).map(r => r.signal), [-35, -60]);
  assert.deepEqual(await run(() => button.click()), after);

  await order.focus();
  const priority = await run(() => page.keyboard.press("ArrowDown"));
  assert.equal(priority.selection.order, "priority");
  assert.ok(await order.evaluate(node => node === document.activeElement));
  const signal = await run(() => page.keyboard.press("ArrowDown"));
  assert.equal(signal.selection.order, "signal");
  assert.equal(signal.history.rows.at(-1).signal, null);
  assert.ok(await order.evaluate(node => node === document.activeElement));
  const flagged = await run(() => filter.selectOption("flagged"));
  assert.equal(flagged.shown, 5);
  assert.deepEqual(await run(menu), flagged);
  assert.equal((await run(() => filter.selectOption("all"))).shown, 6);
  await run(() => order.selectOption("recent"));
  await run(() => button.click());
  await rows.nth(2).focus();
  await page.keyboard.press("Enter");
  assert.match(await panel.innerText(), /IEEE registration/);
  assert.match(await panel.innerText(), /1 damaged.*2 withheld.*1 broken reference/);
  const proof = await page.screenshot();

  const dialog = page.getByRole("dialog");
  const cancel = dialog.getByRole("button", {name: "Cancel"});
  async function prompt(action) {
    const count = posts.length;
    await action();
    await cancel.waitFor();
    assert.equal(posts.length, count + 1);
    assert.equal(posts.at(-1).status, 428);
    assert.equal(posts.at(-1).event.id, exportId);
    assert.ok(await cancel.evaluate(node => document.activeElement === node));
    assert.match(await dialog.innerText(), /SHARES.*WRITES/);
    assert.match(await dialog.innerText(), /evidence-exports\/evidence-[0-9a-f]+\.json/);
  }
  async function confirm(selection) {
    const count = posts.length;
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    await panel.getByRole("status").filter({hasText: "Saved " + selection.shown + " redacted entries"}).waitFor();
    assert.equal(posts.length, count + 1);
    const last = posts.at(-1);
    assert.deepEqual(last.event, posts.at(-2).event);
    assert.equal(last.status, 200);
    assert.deepEqual(JSON.parse(await raw.textContent()), last.reply.result);
    assert.ok((await panel.innerText()).includes(last.reply.result.file));
    return last.reply.result.sha256;
  }
  await prompt(() => save.click());
  const beforeCancel = posts.length;
  await cancel.click();
  await dialog.waitFor({state: "detached"});
  assert.equal(posts.length, beforeCancel);
  await prompt(() => save.click());
  await run(() => filter.evaluate(node => {
    node.value = "flagged";
    node.dispatchEvent(new Event("change", {bubbles: true}));
  }));
  await dialog.waitFor({state: "detached"});
  await prompt(async () => {
    await page.keyboard.press("F10");
    for (const name of ["File", "Analyze", "Evidence", /Export redacted evidence/]) {
      await page.getByRole("menuitem", {name, exact: true}).focus();
      await page.keyboard.press("Enter");
    }
  });
  const exported = await confirm(flagged);
  await t.test("a duplicate export keeps the reviewed rows and explains the refusal", async () => {
    const reviewed = await run(() => button.click());
    const pending = answered();
    await save.click();
    assert.equal((await pending).status(), 409);
    const reason = "This export already exists. No file was replaced.";
    await announcement.filter({hasText: reason}).waitFor();
    assert.equal(await statusLine.textContent(), "Export not saved. " + reason);
    assert.equal(await rows.count(), reviewed.shown);
    assert.deepEqual(JSON.parse(await raw.textContent()), reviewed);
  });
  await t.test("a clipboard announcement leaves the evidence alone", async () => {
    await run(() => button.click());
    const before = await panel.innerText();
    await announcement.evaluate(node => { node.textContent = "Clipboard unavailable."; });
    assert.equal(await rows.count(), flagged.shown);
    assert.equal(await panel.innerText(), before);
    assert.ok(await save.isEnabled());
  });
  await run(() => filter.selectOption("all"));
  await t.test("a lost reply after confirmation tells where the file may be", async () => {
    await prompt(() => save.click());
    loseReceipt = true;
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    await announcement.filter({hasText: "State unknown"}).waitFor();
    assert.equal(posts.at(-1).status, 200);
    assert.match(await statusLine.textContent(), /file may be in evidence-exports/);
    assert.equal(await rows.count(), 6);
  });
  const earlier = await run(() => source.selectOption(first));
  await prompt(() => save.click());
  assert.notEqual(await confirm(earlier), exported);
  await run(() => source.selectOption(second));
  await run(() => save.click(), 403);
  assert.equal(await dialog.count(), 0);
  const recent = await run(() => source.selectOption({label: "Recent drive notices"}));
  const notices = recent.history.rows;
  assert.ok(notices.some(row => row.count === 2 && row.signal === -28 && row.sources.length === 2));
  assert.ok(notices.some(row => row.kind === "Category summary"));
  assert.ok(notices.some(row => row.category === "Bluetooth advertisement burst"));
  assert.ok(notices.some(row => row.category === "Possible network conflict"));
  assert.ok(notices.some(row => row.category === "Disconnect frames"));
  assert.ok(notices.some(row => row.reason.includes("Estimated from reported LoRaWAN")));
  const survey = await run(() => source.selectOption({label: "Recent survey notices"}));
  for (const result of [recent, survey]) {
    const board = result.history.rows.filter(row => row.radio === "drone-mesh");
    assert.equal(board.length, 1);
    assert.equal(board[0].kind, "Notice");
    assert.deepEqual(board[0].sources, ["board"]);
  }
  assert.match(survey.history.rows[0].reason, /Possible co-travel/);
  await rows.first().click();
  assert.match(await panel.innerText(), /Identity and intent unknown/);
  await run(() => source.selectOption(second));
  await run(menu, 409);
  await run(() => button.click(), 409);
  for (const denied of [() => order.selectOption("priority"), () => filter.selectOption("flagged"),
    () => source.selectOption(first), () => button.click()]) {
    await run(() => button.click());
    await run(denied, 403);
  }
  const count = posts.length;
  assert.equal(await savedLog.count(), 1);
  const detached = await button.elementHandle();
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  assert.equal(await panel.count(), 0);
  await detached.evaluate(node => node.click());
  assert.equal(posts.length, count);
  assert.deepEqual(errors, []);
  if (process.env.WIRE_EVIDENCE_PROOF) {
    await writeFile(process.env.WIRE_EVIDENCE_PROOF, proof, {flag: "wx"});
  }
});
