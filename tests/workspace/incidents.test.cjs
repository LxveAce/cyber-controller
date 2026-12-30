"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {createHash} = require("node:crypto");
const {open} = require("./panel-page.cjs");

const path = "/work/reports/incidents";
const server = "tests.workspace.test_incidentspage";
const digest = data => createHash("sha256").update(data).digest("hex");
const by = (panel, role, name) => panel.getByRole(role, {name, exact: true});
const button = (panel, name) => by(panel, "button", name);
const section = (page, name) => by(page, "heading", name).locator("..");
const json = value => JSON.stringify(value, null, 2) + "\n";

function log() {
  const row = {ts: 0, epoch: 0, node: "private", src: "private", type: "EVILTWIN",
    raw: "<img src=x onerror=alert(1)>"};
  const lines = [JSON.stringify(row), JSON.stringify({...row, type: "private"}), "", row.raw,
    JSON.stringify(row)];
  for (let i = 0; i < 205; i++) {
    lines.push(JSON.stringify({...row, type: "PROBE_FLOOD", ts: 205 - i, epoch: i}));
  }
  return lines.join("\n");
}

async function choose(panel, label, data) {
  const file = panel.page().waitForEvent("filechooser");
  await button(panel, label).press("Enter");
  await (await file).setFiles({name: "local.json", mimeType: "application/octet-stream",
    buffer: Buffer.from(data)});
}

function trackDownloads() {
  const revoke = URL.revokeObjectURL.bind(URL);
  window.revoked = [];
  URL.revokeObjectURL = url => {
    window.revoked.push(url);
    revoke(url);
  };
}

async function download(panel, label, name, expected, clear) {
  const page = panel.page();
  await page.clock.pauseAt(await page.evaluate(() => Date.now() + 1000));
  const pending = page.waitForEvent("download");
  await button(panel, label).press("Enter");
  const saved = await pending;
  assert.equal(saved.suggestedFilename(), name);
  const chunks = [];
  for await (const chunk of await saved.createReadStream()) chunks.push(chunk);
  assert.ok(Buffer.concat(chunks).equals(Buffer.from(expected)), name);
  await panel.getByText("Download requested.", {exact: true}).waitFor();
  const revoked = () => page.evaluate(url => window.revoked.includes(url), saved.url());
  await page.clock.fastForward(29999);
  assert.equal(await revoked(), false, name + " was revoked early");
  if (clear) await button(panel, clear).press("Enter");
  else await page.clock.fastForward(1);
  assert.equal(await revoked(), true, name + " was not released");
  await page.clock.resume();
}

test("Reports and the Hunt bookmark open the signed-in Incidents page", async t => {
  const {page, origin, invokes, requests, errors, tell} = await open(t, {path, server, init: trackDownloads});
  await page.clock.install();
  const panel = section(page, "Incident report");
  await button(panel, "Choose incidents.jsonl").waitFor();
  assert.equal(page.url(), origin + path);
  assert.equal(await by(page, "link", "Incidents").getAttribute("href"), path);
  await page.goto(origin + "/#subtab-hunt-incidents");
  await page.waitForURL(origin + path);
  await button(panel, "Choose incidents.jsonl").waitFor();
  assert.ok(await button(panel, "Download report").isHidden());
  await choose(panel, "Choose incidents.jsonl", "");
  await panel.getByText("Choose a nonempty file.").waitFor();
  assert.ok(!requests.includes("/api/work/stage"));
  const data = log();
  await choose(panel, "Choose incidents.jsonl", data);
  const table = by(panel, "table", "Incident rows");
  await table.waitFor();
  const rows = table.getByRole("row").filter({has: page.getByRole("cell")});
  const cells = i => rows.nth(i).getByRole("cell").allTextContents();
  assert.equal(await rows.count(), 100);
  assert.deepEqual(await cells(0), ["1", "admitted", "EVILTWIN", "0", "0", ""]);
  assert.deepEqual(await cells(1), ["2", "unsupported", "", "", "", "unsupported-type"]);
  assert.deepEqual(await cells(2), ["4", "malformed", "", "", "", "invalid-json"]);
  assert.deepEqual(await cells(3), ["5", "admitted", "EVILTWIN", "0", "0", ""]);
  const text = invokes.at(-1).reply.result.body.text;
  const {report_identity, coverage, clock_uncertainty, events} = JSON.parse(text);
  assert.equal(report_identity.file_sha256, digest(data));
  assert.equal(requests.filter(url => url === "/api/work/stage").length, 1);
  assert.deepEqual(Object.keys(invokes.at(-1).request), ["file"]);
  assert.doesNotMatch(await panel.textContent(), /private|<img/);
  assert.match(await panel.innerText(), /210 lines.*207 admitted.*1 blank.*1 unsupported.*1 malformed/);
  assert.match(await panel.innerText(), /missing final newline/i);
  assert.match(await panel.innerText(), /unverified.*global ordering.*unsupported.*authenticity.*unknown/i);
  const next = button(panel, "Next");
  const previous = button(panel, "Previous");
  const save = button(panel, "Save matches");
  const first = by(panel, "spinbutton", "From line");
  const last = by(panel, "spinbutton", "Through line");
  const status = by(panel, "combobox", "Status");
  const category = by(panel, "combobox", "Category");
  const search = by(panel, "searchbox", "Search");
  await next.press("Enter");
  assert.equal((await cells(0))[0], "102");
  await next.press("Space");
  assert.equal(await rows.count(), 9);
  assert.ok(await next.isDisabled());
  await previous.press("Enter");
  assert.equal((await cells(0))[0], "102");
  await search.fill("  JsON ");
  assert.equal((await cells(0))[0], "4");
  await search.fill("");
  assert.ok(await previous.isDisabled());
  await category.selectOption("EVILTWIN");
  await status.selectOption("unsupported");
  await panel.getByText(/No matches/).waitFor();
  assert.ok(await save.isDisabled());
  await status.selectOption("admitted");
  await category.selectOption("PROBE_FLOOD");
  await search.fill("x".repeat(257));
  assert.equal(await search.getAttribute("aria-invalid"), "true");
  assert.ok(await save.isDisabled());
  await search.fill("  FlOoD ");
  await first.fill("9");
  assert.equal((await cells(0))[0], "9");
  await last.fill("8");
  assert.equal(await last.getAttribute("aria-invalid"), "true");
  assert.ok(await save.isDisabled());
  await first.fill("");
  assert.equal(await rows.count(), 3);
  await last.fill("209");
  await first.fill("9");
  await panel.getByText(/201 of 209 rows/).waitFor();
  await next.press("Enter");
  await button(panel, "Full preview").press("Enter");
  assert.equal(await by(panel, "region", "Full report").textContent(), text);
  for (const width of [390, 1280]) {
    await page.setViewportSize({width, height: 900});
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth + 1));
  }
  await download(panel, "Download report", "cc-incident-report.json", text);
  const matches = events.filter(row => row.line >= 9 && row.line <= 209)
    .map(({line, category, ts, epoch}) => ({line, status: "admitted", category, ts, epoch, reason: null}));
  await download(panel, "Save matches", "cc-incident-matches.json",
    json({format: "cc-incident-matches/1", report_identity, coverage, clock_uncertainty,
      matched: matches.length, rows: matches}));
  assert.deepEqual(invokes.map(event => event.id), ["incidents.preview"]);
  assert.ok(!requests.includes("/api/incidents/import"));
  assert.equal(requests.filter(url => url === "/api/work/stage").length, 1);
  assert.match(await panel.innerText(), /210 lines.*207 admitted/);
  await choose(panel, "Replace", "invalid\n".repeat(10001));
  await panel.getByText(/0 admitted/).waitFor();
  assert.equal(requests.filter(url => url === "/api/work/stage").length, 2);
  assert.deepEqual(Object.keys(invokes.at(-1).request), ["file"]);
  assert.match(invokes.at(-1).request.file, /^[0-9a-f]{64}$/);
  assert.match(await panel.innerText(), /all-clear/);
  assert.match(await panel.innerText(), /parsed the first 10000/);
  assert.equal(await search.inputValue(), "");
  assert.equal(await first.inputValue(), "");
  assert.equal(await category.inputValue(), "all");
  assert.equal(await rows.count(), 100);
  assert.ok(!(await panel.textContent()).includes(report_identity.file_sha256));
  const replacement = invokes.at(-1).reply.result.body.text;
  const {devices} = await tell("join");
  assert.ok(devices.some(board => board.port === "USB-C"));
  assert.ok(await page.evaluate(devices => {
    const [boot] = JSON.parse(document.getElementById("workspace-config").textContent);
    return workspace.update({documentId: boot.documentId, revision: boot.revision + 1, devices});
  }, devices));
  await button(panel, "Choose incidents.jsonl").waitFor();
  await download(panel, "Download report", "cc-incident-report.json", replacement, "Clear report");
  assert.equal(await rows.count(), 0);
  assert.ok(await save.isHidden());
  assert.ok(!(await panel.textContent()).includes(JSON.parse(replacement).report_identity.file_sha256));
  assert.deepEqual(errors, []);
});

test("save selected sources in file order and findings from verified sources only", async t => {
  const {page, invokes, errors, tell} = await open(t, {path, server, init: trackDownloads});
  await page.clock.install();
  const panel = section(page, "Case references");
  const sources = ["verified", "missing", "changed", "verified"].map((status, i) => ({
    citation: String(i + 1).repeat(64), kind: ["inventory", "map", "mesh", "packet"][i],
    sha256: "bcde"[i].repeat(64), status
  }));
  const findings = sources.map(({citation}, i) => ({record: String(i + 5).repeat(64),
    source: citation, kind: "observation", severity: "info"}));
  const file = json({format: "cc-case-export/1", synthetic: true, attachments: ["private"],
    sources: sources.map(row => ({...row, path: "private"})),
    findings: findings.map(row => ({...row, description: "private"}))});
  await choose(panel, "Choose case export", file);
  const save = button(panel, "Save selected references");
  await save.waitFor();
  assert.ok(await save.isDisabled());
  assert.match(await panel.innerText(), /paired by you/i);
  assert.doesNotMatch(await panel.textContent(), /private|synthetic/);
  const box = i => by(panel, "checkbox", "Select " + sources[i].citation);
  for (const i of [2, 0, 1]) {
    await box(i).press("Space");
    assert.ok(await box(i).isChecked());
    assert.ok(await box(i).evaluate(el => el.matches(":focus-visible")));
    const text = await panel.innerText();
    assert.ok(text.includes(sources[i].status) && text.includes(sources[i].sha256));
  }
  assert.match(await panel.innerText(), /3 selected.*1 eligible finding/);
  for (const value of [sources[0].citation, "f".repeat(64), sources[1].citation]) {
    await box(1).evaluate((node, value) => {
      node.value = value;
      node.dispatchEvent(new Event("change", {bubbles: true}));
    }, value);
    assert.equal(await save.isDisabled(), value !== sources[1].citation);
  }
  await download(panel, "Save selected references", "cc-incident-artifacts.json",
    json({sha256: digest(file), sources: sources.slice(0, 3), findings: [findings[0]]}), "Clear case");
  assert.deepEqual(invokes.map(event => event.id), ["incidents.pair"]);
  assert.equal(await panel.getByRole("checkbox").count(), 0);
  assert.ok(!(await panel.textContent()).includes(sources[0].citation));
  await choose(panel, "Replace", file);
  await save.waitFor();
  assert.ok(await save.isDisabled());
  await choose(panel, "Replace", "{}");
  await panel.getByText(/Choose a valid cc-case-export/).waitFor();
  assert.ok(await save.isHidden());
  await tell("viewer");
  await page.reload();
  await page.waitForFunction(() => !!window.workspace);
  const [boot] = await page.locator("#workspace-config").evaluate(el => JSON.parse(el.textContent));
  assert.equal(boot.role, "viewer");
  assert.equal(new URL(page.url()).pathname, path);
  assert.ok(await button(panel, "Choose case export").isHidden());
  assert.ok(await button(section(page, "Incident report"), "Choose incidents.jsonl").isHidden());
  assert.ok(!(await page.locator("#document").textContent()).includes(digest(file)));
  assert.deepEqual(errors, []);
});

test("choosing or dropping a file clears the report before the reply", {timeout: 120000}, async t => {
  const {page, hold, errors} = await open(t, {path, server});
  const panel = section(page, "Incident report");
  const table = by(panel, "table", "Incident rows");
  await choose(panel, "Choose incidents.jsonl", log());
  await table.waitFor();
  assert.ok(/authenticity is unknown\.\s+Missing final newline\./.test(await panel.innerText()));
  for (const pick of [
    () => choose(panel, "Replace", "one\n"),
    () => button(panel, "Replace").evaluate(node => {
      const dataTransfer = new DataTransfer();
      dataTransfer.items.add(new File(["two\n"], "two.jsonl"));
      node.dispatchEvent(new DragEvent("drop", {dataTransfer, bubbles: true, cancelable: true}));
    })
  ]) {
    const next = hold(event => event.id === "incidents.preview");
    try {
      await pick();
      await next.arrived;
      assert.ok(await table.isHidden());
      assert.ok(await button(panel, "Download report").isHidden());
    } finally {
      next.release();
    }
    await table.waitFor();
  }
  assert.deepEqual(errors, []);
});

test("a late verification success or failure cannot replace the newer report", async t => {
  const {page, errors} = await open(t, {path, server});
  const panel = section(page, "Incident report");
  for (const fail of [false, true]) {
    await page.evaluate(() => {
      const digest = crypto.subtle.digest.bind(crypto.subtle);
      crypto.subtle.digest = (algorithm, bytes) => {
        const result = digest(algorithm, bytes);
        if (!new TextDecoder().decode(bytes).includes("cc-incident-report-v1")) return result;
        crypto.subtle.digest = digest;
        return result.then(hash => new Promise((resolve, reject) => {
          window.finishVerification = fail => fail ? reject(new Error("Late failure")) : resolve(hash);
        }));
      };
    });
    await choose(panel, fail ? "Replace" : "Choose incidents.jsonl", log());
    await page.waitForFunction(() => !!window.finishVerification);
    const current = fail ? "newer\n" : "new\n";
    await choose(panel, "Replace", current);
    const identity = panel.getByText(digest(current), {exact: false});
    await identity.waitFor();
    await page.evaluate(fail => {
      window.finishVerification(fail);
      delete window.finishVerification;
      return new Promise(requestAnimationFrame);
    }, fail);
    assert.ok(await identity.isVisible());
    assert.equal(await panel.getByRole("table").count(), 1);
    assert.ok(!(await panel.textContent()).includes(digest(log())));
    assert.equal(await panel.getByRole("alert").count(), 0);
  }
  assert.deepEqual(errors, []);
});

test("a mismatched or invalid report shows one error and no rows", async t => {
  const {page, invokes, errors} = await open(t, {path, server});
  const panel = section(page, "Incident report");
  const table = by(panel, "table", "Incident rows");
  await choose(panel, "Choose incidents.jsonl", log());
  await table.waitFor();
  const original = invokes.at(-1).reply.result.body;
  const invalid = [
    r => r.format = "unknown", r => r.events[0].line = 2, r => r.events[0].raw = "private",
    r => r.coverage.admitted++, r => r.events[0].ts = -1, r => r.report_identity.file_sha256 = "invalid",
    r => r.unsupported[0].reason = "<img src=x onerror=alert(1)>", r => r.events[0].category = "unknown"
  ].map(mutate => {
    const report = JSON.parse(original.text);
    mutate(report);
    const text = json(report);
    return {text, size: Buffer.byteLength(text), sha256: digest(text)};
  });
  invalid.push({...original, sha256: "a".repeat(64)}, {...original, size: original.size + 1});
  for (const body of invalid) {
    await page.route("**/api/work/invoke", route => {
      const {id, documentId, revision} = route.request().postDataJSON();
      const requestId = route.request().headers()["x-workspace-request"];
      return route.fulfill({json: {id, documentId, revision, requestId, result: {body}}});
    }, {times: 1});
    const response = page.waitForResponse("**/api/work/invoke");
    await choose(panel, "Replace", log());
    await response;
    await panel.getByText("Could not verify the incident report. Choose the file again.").waitFor();
    assert.ok(await table.isHidden());
    assert.ok(await button(panel, "Download report").isHidden());
    assert.equal(await panel.locator("img").count(), 0);
  }
  assert.deepEqual(errors, []);
});
