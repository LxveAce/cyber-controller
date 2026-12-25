"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const { createRouter } = require("../../src/ui/web/workspace/kit/routes.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/operate/calculator.json");
const { parseInputs } = require("../../src/ui/web/workspace/pages/operate/calculator.js");

const catalog = {
  pages: ["calculator"], contexts: ["document"], handlers: ["calculator.calculate"],
  roles: ["operator", "viewer"], capabilities: [],
};
// The command is declared in handlers/calculator.py. This is the item the server derives.
const calculate = {
  id: "calculator.calculate", label: "Calculate", page: "calculator",
  menuPath: ["Tools", "Operate", "Calculator", "Calculate"], shortcut: null,
  dangerClass: ["READ"], qualifiers: [], prerequisites: [],
  roles: ["operator", "viewer"], hosts: ["browser", "webview", "qtwebengine"],
  context: ["document"], handler: "calculator.calculate",
  requestSchema: { freq: "number", unit: "string", vf: "number" },
  confirmation: "none", outputs: [{ type: "antenna-lengths", redact: [] }],
};
const snapshot = { version: 1, revision: "example", commands: [calculate], disabled: {} };
const access = { role: "viewer", context: "document", host: "browser", capabilities: {} };

test("the Antenna tab resolves to the registered read-only calculator without a device", () => {
  const router = createRouter(routes);
  assert.equal(router.resolve("/#subtab-operate-antenna").href, "/work/operate/calculator");
  assert.equal(manifest.slug, "calculator");
  const registry = createRegistry(snapshot, catalog);
  const [command] = registry.commands;
  assert.equal(command.id, "calculator.calculate");
  assert.deepEqual(command.dangerClass, ["READ"]);
  for (const role of catalog.roles) {
    for (const host of ["browser", "webview", "qtwebengine"]) {
      assert.equal(registry.reason(command.id, { ...access, role, host }), null);
    }
  }
  assert.ok(registry.reason(command.id, { ...access, role: "guest" }));
});

test("four frequency scales agree and a typed suffix takes precedence", () => {
  for (const [freq, unit] of [
    ["2.4", "ghz"], ["2400", "mhz"], ["2400000", "khz"], ["2.4e9", "hz"],
    [" 2.4 GHz ", "mhz"], ["2400mHz", "hz"],
  ]) {
    assert.equal(parseInputs(freq, unit, "0.95").hz, 2400000000);
  }
  assert.deepEqual(parseInputs(" 2.4 GHz ", "mhz", "").request, { freq: 2.4, unit: "ghz", vf: 1 });
});

test("reject invalid decimals, nonpositive frequencies, overflow and invalid velocity factors", () => {
  for (const freq of ["", " ", "0", "-2", "NaN", "Infinity", "0x10", "3GHz!", "1e305", "4.3.3"]) {
    assert.equal(parseInputs(freq, "mhz", "1").field, "freq", freq);
  }
  for (const vf of ["0", "-.1", "1.01", "NaN", "0x1", "0.66 mm"]) {
    assert.equal(parseInputs("433", "mhz", vf).field, "vf", vf);
  }
});

const answer = {
  freq_hz: 2400000000, freq_label: "2.4 GHz", band: "2.4 GHz (Wi-Fi / BLE / Zigbee)",
  velocity_factor: 0.95, wavelength: { cm: 11.87, in: 4.67 },
  elements: {
    eighth: { label: "1/8-wave (1/8)", cm: 1.48, in: 0.58, mm: 14.8 },
    five_eighths: { label: "5/8-wave", cm: 7.42, in: 2.92, mm: 74.2 },
    full: { label: "Full-wave (1/1)", cm: 11.87, in: 4.67, mm: 118.7 },
    half: { label: "Half-wave (1/2)", cm: 5.93, in: 2.34, mm: 59.3 },
    quarter: { label: "Quarter-wave (1/4)", cm: 2.97, in: 1.17, mm: 29.7 },
  },
  notes: ["The velocity factor scales all five lengths.", "These lengths are estimates."],
};

function specimen() {
  const read = file => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/operate/calculator"];
  const scripts = ["kit/routes", "kit/registry", ...styles];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file =>
      "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file =>
      "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  return { html, mount() {}, fixtures: { routes: {
    "GET /api/antenna?freq=2.4&unit=ghz&vf=0.95": { body: answer },
    "GET /api/antenna?freq=2400&unit=mhz&vf=0.95": { body: answer },
    "GET /api/antenna?freq=1&unit=mhz&vf=0.95": { status: 400, body: { error: "Check <frequency>." } },
    "GET /api/antenna?freq=2&unit=mhz&vf=0.95": { status: 403, body: { error: "Forbidden" } },
    "GET /api/antenna?freq=3&unit=mhz&vf=0.95": { body: {} },
  } } };
}

async function mount(page, harness) {
  await page.evaluate(async ({ harness, routes, catalog, snapshot, access }) => {
    const router = WorkspaceRoutes.createRouter(routes);
    const { slug } = router.resolve("/work/operate/calculator");
    const initial = { ...access, documentId: "sample", revision: 1, session: "Offline preview",
      connected: true, devices: [], safety: null, page: "Calculator", breadcrumb: "Operate / Calculator" };
    WorkspaceFrame.mount(document, { initial, fetch: harness.fetch });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"), "Operate");
    // The shell's command path: the page's event is sent, and a refusal resolves to nothing.
    const emit = async ({ type, command }) => {
      if (type !== "invoke") return undefined;
      const response = await harness.fetch("/api/antenna?" + new URLSearchParams(command.request));
      return response.ok ? response.json() : undefined;
    };
    window.panel = await router.mountPage(slug, CCCalculator, document.getElementById("document"), {
      ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog), emit,
    });
  }, { harness, routes, catalog, snapshot, access });
}

async function exercise(page, harness, capture) {
  await mount(page, harness);
  const root = page.locator("#document");
  const frequency = root.getByLabel("Frequency", { exact: true });
  const unit = root.getByLabel("Frequency unit");
  const vf = root.getByLabel("Velocity factor");
  const calculate = root.getByRole("button", { name: "Calculate" });
  const status = root.getByRole("status");
  assert.equal(await status.textContent(), "Enter a frequency and press Calculate.");
  assert.equal(await unit.inputValue(), "mhz");
  assert.equal(await vf.inputValue(), "1.0");
  await frequency.fill("2.4");
  for (const control of [unit, vf, calculate]) {
    await page.keyboard.press("Tab");
    assert.ok(await control.evaluate(el => el.matches(":focus-visible") &&
      getComputedStyle(el).outlineStyle !== "none"));
    if (control === unit) await page.keyboard.press("ArrowDown");
    if (control === vf) await vf.fill("0.95");
  }
  await page.keyboard.press("Enter");
  const rows = root.locator("tbody tr");
  await rows.first().waitFor();
  assert.match(await status.innerText(), /2\.4 GHz.*11\.87 cm.*4\.67 in/s);
  assert.match(await root.innerText(), /Wi-Fi.*BLE.*Zigbee/s);
  assert.match(await root.innerText(), /These lengths are estimates/);
  assert.equal(await rows.count(), 5);
  assert.deepEqual(await rows.nth(3).locator("th,td").allTextContents(),
    ["Quarter-wave (1/4)", "2.97 cm", "1.17 in", "29.7 mm"]);
  const overflow = await page.evaluate(() => [...document.querySelectorAll("html,body,main,#document,#document *")]
    .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth).map(el => el.tagName));
  assert.deepEqual(overflow, []);
  const png = capture && await page.screenshot();
  await unit.selectOption("mhz");
  assert.equal(await rows.count(), 0);
  await frequency.fill("2400");
  await frequency.press("Enter");
  await rows.first().waitFor();
  assert.equal(await rows.count(), 5);
  assert.equal(await harness.evaluate(h => h.calls.length), 2);
  await frequency.fill("24oops");
  await frequency.press("Enter");
  assert.equal(await frequency.getAttribute("aria-invalid"), "true");
  assert.equal(await rows.count(), 0);
  await frequency.fill("2.4 GHz");
  await vf.fill("1.1");
  await calculate.click();
  assert.equal(await vf.getAttribute("aria-invalid"), "true");
  assert.equal(await harness.evaluate(h => h.calls.length), 2);
  await vf.fill(".95");
  for (const [value, message] of [["1", /failed/i], ["2", /failed/i], ["3", /failed/i]]) {
    await frequency.fill(value);
    await calculate.click();
    await status.filter({ hasText: message }).waitFor();
    assert.match(await status.innerText(), message);
    assert.equal(await rows.count(), 0);
  }
  await page.evaluate(() => {
    panel.update({ documentId: "sample", revision: 2, emit: () => new Promise(resolve => {
      window.reply = resolve;
    }) });
  });
  await frequency.fill("2.4 GHz");
  await frequency.press("Enter");
  assert.match(await status.innerText(), /Calculating/);
  await frequency.fill("433");
  await page.evaluate(data => { reply(data); }, answer);
  assert.equal(await status.innerText(), "Enter a frequency and press Calculate.");
  assert.equal(await rows.count(), 0);
  await page.evaluate(() => {
    panel.update({ documentId: "sample", revision: 3, role: "guest" });
    panel.update({ documentId: "sample", revision: 2, role: "viewer" });
  });
  assert.ok(await calculate.isDisabled());
  assert.match(await status.innerText(), /unavailable/);
  await page.evaluate(() => panel.destroy());
  assert.equal(await root.locator("form").count(), 0);
  return png;
}

if (process.env.CALCULATOR_PROOF || process.env.CALCULATOR_HEADLESS) {
  test("offline shell supports keyboard calculation and responsive results", async t => {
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
    if (process.env.CALCULATOR_PROOF) writeFileSync(process.env.CALCULATOR_PROOF, png, { flag: "wx" });
  });
}
