"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const { createRegistry } = require(path.join(workspace, "kit/registry.js"));
const routes = require(path.join(workspace, "kit/routes.json"));
const { createRouter } = require(path.join(workspace, "kit/routes.js"));
const diagnostics = require(path.join(workspace, "pages/reports/diagnostics.js"));
const manifest = require(path.join(workspace, "pages/reports/diagnostics.json"));
const snapshot = { version: 1, revision: "sample", commands: manifest.commands, disabled: {} };
const access = { documentId: "sample", revision: 1, role: "operator", host: "browser",
  context: "document", capabilities: { local: true, fixture: true } };
const marker = "private-sample";

function sample(revision = 1) {
  const facts = { version: "2.4.1", python: "3.12.6", platform: "Windows", devices: 4,
    connected: 0, name: marker, log: marker, path: marker,
    removed: { user: 1, port: 3, "device-name": 4 } };
  const report = { id: "a".repeat(32), logs: "none", text: diagnostics.reportText(facts) };
  return {
    synthetic: true, documentId: access.documentId, revision, facts, report,
    download: { status: 200, type: "text/plain", text: report.text },
    clipboard: true,
    comparison: [
      { board_id: marker, state: "compared", differences: [
        { field: "main.revision", expected: "1.8.0", observed: "1.7.2" }
      ], unknown_fields: ["radio.capabilities"] },
      { state: "compared", differences: [], unknown_fields: [] },
      { state: "missing" }, { state: "unresolved", report_id: marker }
    ]
  };
}

test("Reports owns Diagnostics and the registry requires a local fixture for each action", () => {
  const router = createRouter(routes, { available: [manifest.slug] });
  assert.equal(router.resolve("/work/reports/diagnostics").slug, manifest.page);
  const registry = createRegistry(snapshot, diagnostics.catalog);
  assert.deepEqual(registry.commands.map(c => [c.label, c.dangerClass]), [
    ["Preview report", ["READ"]], ["Save report", ["WRITES"]],
    ["Copy report", ["READ"]], ["Open GitHub issue form", ["SHARES"]]
  ]);
  for (const command of registry.commands) {
    for (const host of ["browser", "webview", "qtwebengine"]) {
      assert.equal(registry.reason(command.id, { ...access, host }), null);
    }
    for (const capabilities of [{ local: true }, { fixture: true }]) {
      assert.ok(registry.reason(command.id, { ...access, capabilities }));
    }
    assert.ok(registry.reason(command.id, { ...access, role: "guest" }));
    assert.equal(Boolean(registry.reason(command.id, { ...access, role: "viewer" })),
      command.confirmation === "required");
  }
});

test("only typed report facts survive and the preview must match them exactly", () => {
  const fixture = sample();
  const text = fixture.report.text;
  assert.doesNotMatch(text, /private-sample/);
  assert.match(text, /Connected\s+0/);
  assert.match(text, /Python runtime\s+3\.12\.6/);
  assert.match(text, /User names\s+1/);
  assert.equal(diagnostics.verifyReport(fixture).text, text);
  for (const change of [{ id: marker }, { logs: "this_run" }, { text: text + marker }, { text: "" }]) {
    assert.equal(diagnostics.verifyReport({ ...fixture, report: { ...fixture.report, ...change } }), null);
  }
  assert.equal(diagnostics.verifyReport({ ...fixture, synthetic: false }), null);
  const unknown = diagnostics.reportText({ python: null, version: marker, platform: marker,
    connected: -1, devices: marker, removed: { user: marker } });
  assert.match(unknown, /Python runtime\s+Unknown/);
  assert.doesNotMatch(unknown, /private-sample|\b0\b/);
});

test("offline comparisons distinguish a change, unknown evidence and absent reports", () => {
  const { comparison } = sample();
  const describe = diagnostics.describeBoard;
  assert.match(describe(comparison[0]), /Main revision.*1\.8\.0.*1\.7\.2.*Radio capabilities.*Unknown/s);
  assert.match(describe(comparison[1]), /No differences/);
  assert.match(describe(comparison[2]), /Missing/);
  assert.match(describe(comparison[3]), /Unresolved/);
  assert.match(describe({ state: "compared" }), /Unknown/);
  comparison[0].differences[0].observed = marker;
  comparison[0].unknown_fields.push(marker);
  assert.doesNotMatch(comparison.map(describe).join(" "), /private-sample/);
});

test("saving checks the exact text, type and expiry before reporting a simulated download", () => {
  const { report, download } = sample();
  assert.match(diagnostics.saveResult(report, download), /matched/);
  assert.match(diagnostics.saveResult(report, { status: 404 }), /expired/);
  for (const change of [{ text: report.text + "\n" }, { type: "text/html" }]) {
    assert.match(diagnostics.saveResult(report, { ...download, ...change }), /did not match/);
  }
  for (const [status, reason] of [[401, /Sign in/], [403, /local-only/], [429, /Wait/], [500, /failed/i]]) {
    assert.match(diagnostics.saveResult(report, { status }), reason);
  }
});

function specimen() {
  const read = file => readFileSync(path.join(workspace, file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "kit/menus", "pages/reports/diagnostics"];
  const scripts = ["kit/routes", "kit/registry", ...styles];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file =>
      "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file =>
      "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  const routes = { "POST /api/broadcast/intent": { status: 503, body: { error: "Offline fixture" } } };
  return { html, fixtures: { routes }, mount() {} };
}

async function exercise(page, harness) {
  await page.evaluate(async ({ routes, access, snapshot, fixture, harness }) => {
    const router = WorkspaceRoutes.createRouter(routes, { available: ["diagnostics"] });
    const route = router.resolve("/work/reports/diagnostics");
    const initial = { ...access, fixture, session: "Offline preview", connected: false, devices: [],
      registry: CCCommandRegistry.createRegistry(snapshot, CCDiagnostics.catalog),
      page: "Diagnostics", breadcrumb: "Reports / Diagnostics" };
    WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("reports"), "Reports");
    window.panel = await router.mountPage(route.slug, CCDiagnostics,
      document.getElementById("document"), initial);
    CCMenus.mount(document.getElementById("menus"), { ...initial, prerequisites: access.capabilities,
      request: panel.request, emit: (name, event) => { if (name === "invoke") panel.invoke(event); } });
  }, { routes, access, snapshot, fixture: sample(), harness });
  const root = page.locator("#document");
  const preview = root.getByRole("button", { name: "Preview report" });
  const report = root.getByRole("region", { name: "Full diagnostics report" });
  const reviewed = root.getByRole("checkbox", { name: "I’ve checked this report for private information." });
  const save = root.getByRole("button", { name: /Save report/ });
  const status = root.getByRole("status");
  const dialog = root.getByRole("dialog");
  const press = key => page.keyboard.press(key);
  async function focusOn(control) {
    assert.ok(await control.evaluate(el => el.matches(":focus-visible") &&
      getComputedStyle(el).outlineStyle !== "none" && el.getBoundingClientRect().width > 0));
  }
  assert.match(await root.innerText(), /Synthetic fixture/);
  assert.equal(await report.count(), 0);
  for (const name of ["File", "Reports", "Diagnostics", /Save report/]) {
    await page.getByRole("menuitem", { name, exact: true }).click();
  }
  assert.equal(await dialog.count(), 0);
  assert.match(await status.innerText(), /check it for private information/);
  await preview.focus();
  await press("Enter");
  assert.equal(await report.textContent(), sample().report.text);
  assert.match(await root.innerText(), /Offline comparison.*1\.7\.2.*Missing.*Unresolved/s);
  assert.doesNotMatch(await root.innerHTML(), /private-sample/);
  assert.equal(await save.count(), 0);
  await press("Tab");
  await focusOn(report);
  await press("Tab");
  await focusOn(reviewed);
  await press("Space");
  await press("Tab");
  await focusOn(save);
  const png = await page.screenshot();
  for (const [width, height, theme, forcedColors] of [
    [1366, 768, "dark", "none"], [1024, 768, "light", "none"], [512, 384, "light", "active"],
    [320, 480, "dark", "none"]
  ]) {
    await page.setViewportSize({ width, height });
    await page.emulateMedia({ forcedColors });
    await page.evaluate(theme => { document.body.dataset.theme = theme; }, theme);
    const overflow = await page.evaluate(() =>
      [...document.querySelectorAll("html, body, main, #document, #document *")]
        .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth).map(el => el.tagName));
    assert.deepEqual(overflow, [], "Horizontal overflow at " + width);
  }
  await press("Enter");
  await focusOn(dialog.getByRole("button", { name: "Cancel" }));
  await press("Escape");
  await dialog.waitFor({ state: "hidden" });
  await focusOn(save);
  await press("Enter");
  await press("Tab");
  await press("Enter");
  assert.match(await status.innerText(), /matched.*Nothing was saved/);
  await press("Tab");
  await focusOn(root.getByRole("button", { name: "Copy report" }));
  await press("Enter");
  assert.match(await status.innerText(), /clipboard unchanged/i);
  await press("Tab");
  await press("Enter");
  assert.match(await dialog.innerText(), /blank.*public/is);
  assert.equal(await root.locator("a[href]").count(), 0);
  await press("Control+Shift+F12");
  assert.equal(await dialog.count(), 0);
  assert.ok(await page.locator("#receipts").isVisible());
  await page.setViewportSize({ width: 1366, height: 768 });
  await preview.click();
  assert.ok(!await reviewed.isChecked());
  await reviewed.check();
  await save.click();
  const update = changes => page.evaluate(next => panel.update(next), changes);
  await update({ ...access, revision: 2, fixture: { ...sample(2), comparison: null } });
  assert.equal(await dialog.count(), 0);
  assert.equal(await report.count(), 0);
  await preview.click();
  assert.match(await root.innerText(), /comparison runtime unavailable/i);
  assert.equal(await save.count(), 0);
  await update({ ...access, revision: 3, fixture: { ...sample(3), download: { status: 404 } } });
  await preview.click();
  await reviewed.check();
  await save.click();
  await dialog.getByRole("button", { name: "Save report" }).click();
  assert.match(await status.innerText(), /expired/);
  assert.equal(await report.count(), 0);
  await update({ ...access, revision: 4, fixture: sample(4), role: "guest" });
  await update({ ...access, revision: 3, fixture: sample(3) });
  assert.ok(await preview.isDisabled());
  assert.doesNotMatch(await root.innerText(), /1\.7\.2/);
  await update({ ...access, revision: 5, fixture: sample(4) });
  assert.match(await status.innerText(), /stale/i);
  await update({ ...access, revision: 6, fixture: undefined });
  assert.match(await status.innerText(), /runtime unavailable/i);
  await page.evaluate(() => panel.destroy());
  assert.equal(await root.innerText(), "");
  assert.deepEqual(await harness.evaluate(h => h.calls.map(call => call.key)),
    ["POST /api/broadcast/intent"]);
  return png;
}

if (process.env.DIAGNOSTICS_PROOF || process.env.DIAGNOSTICS_HEADLESS) {
  test("offline shell enforces review, keyboard navigation, cancellation and responsive layout", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const png = await withOfflinePage(browser, {
      viewport: { width: 1366, height: 768 }, reducedMotion: "reduce"
    }, specimen(), exercise);
    if (process.env.DIAGNOSTICS_PROOF) writeFileSync(process.env.DIAGNOSTICS_PROOF, png, { flag: "wx" });
  });
}
