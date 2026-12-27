"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/operate/macros.json");
const macros = require("../../src/ui/web/workspace/pages/operate/macros.js");

const snapshot = { version: 1, revision: "catalog-1", commands: manifest.commands, disabled: {} };
const catalog = { pages: ["macros"], roles: ["operator", "viewer"], contexts: ["macros"],
  capabilities: ["fixture"], handlers: [...new Set(manifest.commands.map(item => item.handler))] };
const access = { context: "macros", role: "operator", host: "browser", capabilities: { fixture: true } };
const macro = {
  name: "Station check", device_protocol: "Simulator", description: "Read the station label and verify the sample reply.",
  steps: ["sample status", "sample label {{STATION}}", "sample check {{STATION}} {{NOTE}}"].map((command, i) =>
    ({ command, delay_ms: i * 250, expected_response: i === 2 ? "ready" : "" })),
};
const entry = { name: macro.name, description: macro.description, store: "plain", id: "plain:station",
  revision: "fixture-7", device_protocol: "Simulator", dangerous: false, variables: ["STATION", "NOTE"], steps: 3 };
const tx = { ...entry, name: "Signal rehearsal", description: "Simulated transmission only.", id: "secure:signal",
  store: "secure", dangerous: true, danger: "lab-only" };

test("the shared registry gates every action by role, fixture, document and revision", () => {
  assert.equal(manifest.slug, "macros");
  assert.ok(routes.stages.find(s => s.id === "operate").pages.some(p => p.slug === manifest.slug));
  const registry = createRegistry(snapshot, catalog);
  for (const item of registry.commands) {
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, capabilities: {} }));
    assert.equal(Boolean(registry.reason(item.id, { ...access, role: "viewer" })), item.id !== "macros.list");
    assert.ok(item.outputs[0].redact.includes("variables"));
    const event = { id: item.id, registryRevision: registry.revision, documentId: "demo", revision: 2,
      request: Object.fromEntries(Object.entries(item.requestSchema).map(([k, type]) => [k, type === "number" ? 1 : "x"])) };
    const state = { ...access, documentId: "demo", revision: 2 };
    assert.equal(registry.resolve(event, state), item);
    assert.throws(() => registry.resolve(event, { ...state, revision: 3 }), /stale/);
    assert.throws(() => registry.resolve(event, { ...state, documentId: "other" }), /stale/);
  }
});

test("names follow first use, including Unicode, repeated names and object property names", () => {
  assert.deepEqual(macros.names(macro.steps), entry.variables);
  assert.deepEqual(macros.names([{ command: "{{東京}} {{A_2}} {{東京}} {{bad name}} {{__proto__}}" }]),
    ["東京", "A_2", "__proto__"]);
  assert.equal(macros.problem(macro), "");
  for (const changes of [{ name: " " }, { steps: [] }, { steps: Array(129).fill(macro.steps[0]) }]) {
    assert.ok(macros.problem({ ...macro, ...changes }));
  }
  for (const changes of [{ command: "\n" }, { delay_ms: 4.2 }, { delay_ms: -1 }, { expected_response: "\0" }]) {
    assert.match(macros.problem({ ...macro, steps: [{ ...macro.steps[0], ...changes }] }), /Step 1/);
  }
});

test("classes require explicit evidence and preserve stronger warnings", () => {
  assert.equal(macros.classify(entry), "macros.read");
  assert.equal(macros.classify(tx), "macros.lab");
  assert.equal(macros.classify({ ...tx, danger: "illegal-tx" }), "macros.restricted");
  for (const risk of ["TX", "WRITES", "ERASES"]) {
    assert.equal(macros.classify({ dangerClass: risk }), "macros." + risk.toLowerCase());
  }
  for (const data of [{}, { dangerClass: "other" }, { ...entry, danger: "lab-only" }, { ...tx, danger: "unknown" }]) {
    assert.equal(macros.classify(data), null);
  }
});

test("preview skips disconnected devices and dependent steps without changing the plan", () => {
  const plan = [{ device: "B", condition: "device_connected" }, { device: "A", condition: "previous_success" },
    { device: "A", condition: "always" }];
  assert.deepEqual(macros.preview(plan, new Set(["A"])), ["Skipped · Device B disconnected",
    "Skipped · No earlier step would run", "Would run"]);
  assert.deepEqual(macros.preview(plan, new Set(["B"])), Array(3).fill("Would run"));
});

test("send uncertainty, refusals, interruption and reply checks never echo peer text", () => {
  for (const [disposition, expected] of [["delivery_uncertain", /Uncertain write.*1 later/],
    ["definitely_not_written", /not sent/], ["reply_mismatch", /did not match/], ["reply_unreadable", /unreadable/],
    ["busy", /busy/], ["denied", /denied/], ["gated", /gate/]]) {
    const result = macros.outcome({ disposition, message: "private", step: 2, sent: 0, state: "completed" }, 3);
    assert.match(result.text, expected);
    assert.doesNotMatch(JSON.stringify(result), /private/);
    assert.equal(result.state, "failed");
    assert.equal(result.sent, 0);
  }
  assert.equal(macros.outcome({ state: "interrupted", sent: 1 }, 3).state, "interrupted");
  assert.match(macros.outcome({ state: "completed" }, 3).text, /unverified/);
  assert.match(macros.outcome({ state: "completed", verified: true }, 3).text, /unconfirmed/);
  for (const bad of [null, {}, { state: "completed", total: 5 }]) {
    assert.equal(macros.outcome(bad, 3).state, "state unknown");
  }
});

function specimen() {
  const read = file => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/operate/macros"];
  const scripts = ["kit/routes", "kit/frame", "kit/tokens", "kit/run-bar", "kit/registry", "pages/operate/macros"];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file => "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file => "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  const body = { macros: [entry, tx], store: { encrypting: false, unlocked: false }, firmwares: [
    { name: "Simulator", label: "Simulator", commands: [{ command: "sample version", label: "Version" }] },
  ] };
  return { html, fixtures: { routes: { "GET /api/macros": { body },
    "POST /api/broadcast/intent": { body: { boards: [] } } } }, mount() {} };
}

async function mount(page, harness) {
  await page.evaluate(async ({ harness, snapshot, catalog, routes, access, macro, entry, tx }) => {
    const device = { id: "station", port: "Demo A", label: "Station A", firmware: "Simulator", connected: true };
    const initial = { ...access, documentId: "example", revision: 1, currentDevice: device.id, connected: true,
      devices: [device, { ...device, id: "other", port: "Demo B", label: "Station B", owner: "Recording" }],
      safety: null, page: "Macros", breadcrumb: "Operate / Macros", session: "Offline rehearsal", jobs: [] };
    const frame = WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"), "Operate",
      document.getElementById("device-count"));
    const router = WorkspaceRoutes.createRouter(routes);
    const { slug } = router.resolve("/work/operate/macros");
    const registry = CCCommandRegistry.createRegistry(snapshot, catalog);
    window.events = [];
    window.panel = await router.mountPage(slug, CCMacros, document.getElementById("document"), {
      ...initial, registry, requestStop: frame.requestStop, copy(text) { window.copied = text; },
      async replay(event, inputs) {
        events.push(event);
        if (event.id === window.hold) await new Promise(resolve => { window.release = resolve; });
        const { id, request } = event;
        let body;
        if (id === "macros.list") body = await (await harness.fetch("/api/macros")).json();
        else if (id === "macros.open") body = { entry, macro };
        else if (id === "macros.import") body = { macro, dangerous: true };
        else if (id === "macros.record") body = { recording: { port: request.port, steps: 3, dropped: 1 } };
        else if (id === "macros.keep") body = { macro, dropped: 1 };
        else if (id === "macros.review") body = request.id === tx.id ? tx : entry;
        else if (id === "macros.read" || id === "macros.lab") {
          window.inputsMatched = inputs.STATION === "synthetic-only" && inputs.NOTE === "private-sample";
          body = { state: "running", runId: "sample-04", step: 1, sent: 0 };
        } else if (id === "macros.stop") body = { state: "stopping", runId: "sample-04" };
        else if (["macros.save", "macros.copy", "macros.replace"].includes(id)) {
          const saved = JSON.parse(request.macro);
          body = { entry: { ...entry, id: request.id || "plain:copy", name: saved.name, steps: saved.steps.length } };
        } else if (id === "macros.delete" || id === "macros.discard") body = {};
        else throw new Error("Unexpected fixture action");
        return { status: 200, body };
      },
    });
  }, { harness, snapshot, catalog, routes, access, macro, entry, tx });
}

async function bounds(page) {
  const overflow = await page.evaluate(() => [...document.querySelectorAll("html,body,main,.mc-page,.mc-page *")]
    .filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1 && !node.matches("select,input,textarea"))
    .map(node => node.tagName + "." + node.className));
  assert.deepEqual(overflow, []);
}

async function exercise(page, harness, capture) {
  await mount(page, harness);
  const area = page.locator(".mc-page");
  const button = name => area.getByRole("button", { name, exact: true });
  const dialog = area.getByRole("dialog");
  const press = key => page.keyboard.press(key);
  const fill = async () => {
    await dialog.getByLabel("STATION").fill("synthetic-only");
    await dialog.getByLabel("NOTE").fill("private-sample");
  };
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  await button("Edit").first().click();
  await area.locator("summary").click();
  await area.getByLabel("Step 2 device").selectOption("B");
  await area.getByLabel("Step 2 condition").selectOption("device_connected");
  await area.getByText("2 would run · 1 skipped").waitFor();
  await button("Play · READ").focus();
  await press("Enter");
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  await press("Escape");
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Play · READ");
  await press("F5");
  assert.equal(await dialog.locator('input[type="password"]').count(), 2);
  await button("Run · READ").click();
  assert.match(await dialog.getByRole("alert").innerText(), /Enter/);
  await fill();
  await button("Copy").click();
  await bounds(page);
  await button("Run · READ").click();
  const output = area.locator(".mc-result");
  await output.getByText("running", { exact: true }).waitFor();
  assert.equal(await page.evaluate(() => inputsMatched), true);
  assert.deepEqual(await page.evaluate(() => {
    const { requestRevision: revision, documentId } = events.at(-1);
    const body = { runId: "sample-04", step: 2, total: 3, sent: 1, disposition: "delivery_uncertain",
      message: "synthetic-only", command: "private-sample" };
    return [panel.receive({ documentId, revision: revision - 1, body }),
      panel.receive({ documentId, revision, body: { ...body, runId: "wrong" } }),
      panel.receive({ documentId, revision, body }), panel.receive({ documentId, revision, body })];
  }), [false, false, true, false]);
  assert.match(await output.innerText(), /Step 2 of 3 · Uncertain write/);
  assert.doesNotMatch(await page.evaluate(() => JSON.stringify([events, copied, document.body.innerText,
    [...document.querySelectorAll("input")].map(input => input.value)])), /synthetic-only|private-sample/);
  assert.match(await page.evaluate(() => copied), /••••/);
  await area.getByLabel("History").selectOption("0");
  assert.equal(await dialog.getByLabel("STATION").inputValue(), "");
  await press("Escape");
  await page.evaluate(() => { document.querySelector("main").scrollTop = 0; });
  await bounds(page);
  const png = capture ? await page.screenshot() : null;
  await area.locator("#macro-consent").check();
  assert.equal(await page.locator("#lamp").textContent(), "ARMED");
  await button("Play · TX · lab-only").click();
  await fill();
  await button("Run · TX · lab-only").click();
  assert.match(await dialog.innerText(), /Review playback.*lab-only/);
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  await page.evaluate(() => document.dispatchEvent(new CustomEvent("deviceChanged",
    { detail: { documentId: "example", deviceId: "other" } })));
  assert.equal(await dialog.count(), 0);
  assert.equal(await area.locator("#macro-consent").isChecked(), false);
  assert.equal(await button("Play · READ").isDisabled(), true);
  assert.equal(await page.evaluate(() => events.some(e => e.id === "macros.lab")), false);
  await area.getByLabel("Device", { exact: true }).selectOption("station");
  await area.locator("#macro-consent").check();
  await button("Play · TX · lab-only").click();
  await fill();
  await button("Run · TX · lab-only").click();
  await button("Run · TX · lab-only").click();
  assert.equal(await page.evaluate(() => events.at(-1).confirm), true);
  await button("Stop playback · STOP").focus();
  await press("Shift+F5");
  assert.match(await output.innerText(), /Stop unconfirmed/);
  await page.evaluate(() => panel.receive({ documentId: "example", revision: events.at(-1).requestRevision,
    body: { runId: "sample-04", state: "interrupted", sent: 1 } }));
  assert.match(await output.innerText(), /Interrupted/);
  await bounds(page);
  return png;
}

async function editFlow(page, harness) {
  await mount(page, harness);
  const area = page.locator(".mc-page");
  const click = label => area.getByRole("button", { name: label, exact: true }).first().click();
  const dialog = area.getByRole("dialog");
  await click("New macro");
  await area.getByLabel("Name", { exact: true }).fill("Bench check");
  await area.getByLabel("Command", { exact: true }).fill("sample status");
  await area.getByLabel("Commands of the firmware").selectOption("sample version");
  await click("Add command");
  await click("Down");
  await click("Insert below");
  await click("Remove");
  await click("Add step");
  await click("Remove");
  await click("Close");
  await click("Keep editing");
  await click("Revert");
  await click("Discard changes");
  assert.equal(await area.getByLabel("Name", { exact: true }).inputValue(), "");
  await area.getByLabel("Name", { exact: true }).fill("Copy");
  await area.getByLabel("Command", { exact: true }).fill("sample status");
  await click("Save · WRITES");
  await page.evaluate(() => { window.hold = "macros.save"; });
  await dialog.getByRole("button", { name: "Save · WRITES" }).click();
  await page.keyboard.press("Control+Shift+F12");
  await page.evaluate(() => { window.hold = null; release(); });
  assert.match(await area.innerText(), /Saved in the simulation/);
  await click("Save as new · WRITES");
  await dialog.getByRole("button", { name: "Save as new · WRITES" }).click();
  await click("Delete · ERASES");
  await click("Delete macro · ERASES");
  await click("Import macro");
  await area.getByLabel("Save to").selectOption(entry.id);
  await click("Save · WRITES");
  await click("Replace macro · WRITES");
  await click("Record · WRITES");
  await click("Record");
  await click("Stop and keep");
  await area.getByText(/Recording stopped.*1 dropped/).waitFor();
  await click("Record · WRITES");
  await click("Record");
  await click("Discard · ERASES");
  await click("Discard");
  await click("Reload list");
  assert.deepEqual(await page.evaluate(() => events.map(e => e.id)), ["macros.list", "macros.save", "macros.copy",
    "macros.delete", "macros.import", "macros.replace", "macros.record", "macros.keep", "macros.record",
    "macros.discard", "macros.list"]);
  await click("Play · READ");
  await page.keyboard.press("Control+Shift+F12");
  assert.equal(await dialog.count(), 0);
  assert.equal(await page.evaluate(() => events.at(-1).id), "macros.list");
  await page.evaluate(() => { window.hold = "macros.review"; });
  await click("Play · READ");
  await dialog.getByLabel("STATION").fill("synthetic-only");
  await dialog.getByLabel("NOTE").fill("private-sample");
  await click("Run · READ");
  await page.keyboard.press("Control+Shift+F12");
  await page.evaluate(() => { window.hold = null; release(); });
  assert.equal(await page.evaluate(() => events.at(-1).id), "macros.review");
  assert.match(await area.innerText(), /Playback cancelled/);
  assert.equal(await page.evaluate(() => panel.update({ documentId: "example", revision: 2, role: "viewer" })), true);
  assert.equal(await area.locator("fieldset").count(), 0);
  assert.ok(await area.getByRole("button", { name: "Edit", exact: true }).first().isDisabled());
  assert.equal(await page.evaluate(() => panel.update({ documentId: "example", revision: 1, role: "operator" })), false);
  await page.evaluate(() => panel.destroy());
  assert.equal(await area.count(), 0);
}

test("offline shell exercises masked playback, keyboard focus, step evidence, editing and overflow", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  let png;
  for (const [mode, width, height] of [["dark", 1440, 900], ["light", 1024, 768],
    ["forced", 1024, 768], ["zoom", 512, 384]]) {
    const options = { viewport: { width, height }, reducedMotion: "reduce",
      forcedColors: mode === "forced" ? "active" : "none", deviceScaleFactor: mode === "zoom" ? 2 : 1 };
    await withOfflinePage(browser, options, specimen(), async (page, harness) => {
      if (mode === "light") await page.evaluate(() => { document.body.dataset.theme = "light"; });
      const image = await exercise(page, harness, mode === "dark");
      if (image) png = image;
    });
    t.diagnostic(mode + " passed keyboard and overflow checks");
  }
  await withOfflinePage(browser, {}, specimen(), editFlow);
  if (process.env.MACROS_PROOF) writeFileSync(process.env.MACROS_PROOF, png, { flag: "wx" });
});
