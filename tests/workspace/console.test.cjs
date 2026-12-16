"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const { classify, result, availability } = require("../../src/ui/web/workspace/pages/operate/console.js");
const manifest = require("../../src/ui/web/workspace/pages/operate/console.json");

const catalog = {
  pages: ["console"], contexts: ["console"], roles: ["operator", "viewer"],
  handlers: ["console.catalog", "console.command", "console.gate"], capabilities: ["fixture"],
};
const snapshot = { version: 1, revision: "preview", commands: manifest.commands, disabled: {} };
const access = { role: "operator", context: "console", host: "browser", capabilities: { fixture: true } };
const device = { id: "alpha", port: "Demo A", label: "Bench A", firmware: "Simulator", connected: true,
  telemetry: "3.3 V", relay: "Direct", arm_state: "Unknown", lastCapture: "Recording 04" };
const groups = [
  { category: "Information", commands: [
    { label: "Board status", command: "sample status", native: "Device", danger: "", featured: true },
    { label: "Version", command: "sample version", danger: "" },
    { label: "Stop recording", command: "sample stop", danger: "", dangerClass: "STOP" },
  ] },
  { category: "Signal simulator", commands: [
    { label: "Test signal", command: "sample signal", danger: "lab-only", description: "Review the simulated signal." },
    { label: "Restricted signal", command: "sample restricted", danger: "illegal-tx" },
  ] },
];

test("Console is a registered Operate page with operator-only command replay", () => {
  const routes = require("../../src/ui/web/workspace/kit/routes.json");
  assert.equal(manifest.slug, "console");
  assert.ok(routes.stages.find(stage => stage.id === "operate").pages.some(p => p.slug === manifest.slug));
  const registry = createRegistry(snapshot, catalog);
  for (const command of registry.commands) {
    assert.equal(registry.reason(command.id, access), null);
    assert.ok(registry.reason(command.id, { ...access, capabilities: {} }));
    const denied = registry.reason(command.id, { ...access, role: "viewer" });
    assert.equal(Boolean(denied), command.id !== "console.catalog");
  }
});

test("class depends on supplied evidence, never a category or a text guess", () => {
  assert.equal(classify({ danger: "", category: "Attack" }), "console.read");
  assert.equal(classify({ danger: "lab-only" }), "console.lab");
  assert.equal(classify({ danger: "illegal-tx" }), "console.restricted");
  assert.equal(classify({ danger: "", dangerClass: "STOP" }), "console.stop");
  assert.equal(classify({ danger: "", dangerClass: "WRITES" }), "console.write");
  assert.equal(classify({ danger: "", dangerClass: "ERASES" }), "console.erase");
  for (const value of [{}, { danger: "unknown" }, { danger: "", dangerClass: "other" },
    { danger: "illegal-tx", dangerClass: "READ" }]) assert.equal(classify(value), null);
});

test("gates, disconnection and ownership keep the chosen board explicit", () => {
  assert.match(availability(null), /device/i);
  assert.match(availability({ ...device, connected: false }), /disconnect/i);
  assert.match(availability({ ...device, owner: "Firmware" }), /Busy.*Firmware/);
  assert.match(availability({ ...device, port_state: "gated" }), /gate/i);
  assert.equal(availability(device), "");
});

test("a host write, a refusal, a warning and uncertainty have separate outcomes", () => {
  const read = (status, body) => result({ status, body }, device.port);
  const sent = { port: device.port, status: "sent", disposition: "host_write_complete" };
  assert.match(read(200, sent), /Sent.*unconfirmed/);
  assert.match(read(200, { ...sent, note: "Line low" }), /Line low/);
  assert.match(read(200, { ...sent, port: "Demo B" }), /unknown/i);
  assert.match(read(409, { gated: true }), /gate/i);
  assert.match(read(409, { error: "Busy with Firmware" }), /Firmware/);
  assert.match(read(403, { needs_confirm: true }), /review/i);
  assert.match(read(403, {}), /denied/i);
  assert.match(read(500, { disposition: "definitely_not_written" }), /not sent/i);
  for (const [code, body] of [[502, { status: "unknown" }], [0, null], [200, {}],
    [200, { ...sent, disposition: "delivery_uncertain" }]]) assert.match(read(code, body), /unknown/i);
});

function specimen() {
  const root = path.join(__dirname, "../../src/ui/web/workspace");
  const read = file => readFileSync(path.join(root, file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/operate/console"];
  const scripts = ["kit/routes", "kit/tokens", "kit/frame", "kit/registry", "kit/run-bar", "pages/operate/console"];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(file =>
      "<style>" + read(file + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(file =>
      "<script>" + read(file + ".js") + "</script>").join("") + "</body>");
  const routes = {
    "GET /api/quick-commands?port=Demo%20A": { body: { port: device.port, firmware: device.firmware, groups } },
    "GET /api/quick-commands?port=Demo%20B": { body: { port: "Demo B", firmware: device.firmware, groups: [] } },
    "POST /api/command": { body: { status: "sent", port: device.port, disposition: "host_write_complete" } },
  };
  return { html, fixtures: { routes }, mount() {} };
}

async function mount(page, harness) {
  const routes = require("../../src/ui/web/workspace/kit/routes.json");
  await page.evaluate(async ({ harness, device, snapshot, catalog, access, routes }) => {
    window.source = { ...access, documentId: "example", revision: 1, currentDevice: device.id,
      session: "Offline rehearsal", connected: true, safety: null, page: "Console",
      breadcrumb: "Operate / Console", devices: [device,
        { ...device, id: "beta", port: "Demo B", label: "Bench B", owner: "Firmware" }],
      jobs: [], draft: { port: device.port, targets: [
        { record: { ssid: "<img>", target_type: "Simulated record" }, stale: true, reason: "Offline" },
      ], available: true },
    };
    const frame = WorkspaceFrame.mount(document, { initial: source, fetch: harness.fetch });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"), "Operate",
      document.getElementById("device-count"));
    const router = WorkspaceRoutes.createRouter(routes);
    const { slug } = router.resolve("/work/operate/console");
    const registry = CCCommandRegistry.createRegistry(snapshot, catalog);
    window.sent = [];
    window.peer = {
      async quickCommands({ request }) {
        const response = await harness.fetch("/api/quick-commands?port=" + encodeURIComponent(request.port));
        return { status: response.status, body: await response.json() };
      },
      async replay(event) {
        window.sent.push(event);
        const response = await harness.fetch("/api/command", { method: "POST", body: JSON.stringify(event.request) });
        return { status: response.status, body: await response.json() };
      },
    };
    window.panel = await router.mountPage(slug, CCConsole, document.getElementById("document"), {
      ...source, registry, requestStop: frame.requestStop,
      quickCommands: event => peer.quickCommands(event),
      replay: event => peer.replay(event),
      classify: ({ command }) => command === "custom reading" ? { danger: "" } : null,
      copy: value => { window.copied = value; },
      save: value => { window.saved = value; },
      clearDrafts: () => { window.cleared = true; },
    });
    window.serial = (line, extra) => panel.receive({
      documentId: source.documentId, revision: source.revision, port: device.port, line, ...extra,
    });
  }, { harness, device, snapshot, catalog, access, routes });
}

async function bounds(page) {
  const overflow = await page.evaluate(() => Array.from(document.querySelectorAll("html, body, main, .op-console, .op-console *"))
    .filter(node => node.clientWidth && node.scrollWidth > node.clientWidth && !node.matches("input,select"))
    .map(node => node.tagName + "." + node.className));
  assert.deepEqual(overflow, []);
}

async function exercise(page, harness, capture) {
  await mount(page, harness);
  const consolePage = page.locator(".op-console");
  const button = name => consolePage.getByRole("button", { name, exact: true });
  const quick = name => consolePage.locator(".oc-choices button").filter({ hasText: name });
  const dialog = consolePage.getByRole("dialog");
  const line = consolePage.getByLabel("Raw command");
  const status = consolePage.locator(".oc-status");
  const press = key => page.keyboard.press(key);
  assert.equal(await page.evaluate(() => navigator.onLine), false);
  await quick("Board status").focus();
  await press("Enter");
  assert.equal(await line.inputValue(), "sample status");
  await press("F5");
  await page.getByText(/Sent · Device response unconfirmed/).first().waitFor();
  assert.deepEqual(await page.evaluate(() => sent.map(e => [e.id, e.confirm])), [["console.read", false]]);
  await page.evaluate(() => {
    serial("Simulator ready");
    serial("Device report · Bench A");
    serial("Supply voltage 3.3 V");
  });
  await button("Copy").click();
  assert.equal(await page.evaluate(() => copied), "sample status");
  await button("Pause scroll").click();
  await page.evaluate(() => serial("Recording 04 · closed"));
  await button("Resume scroll").click();
  await bounds(page);
  const png = capture ? await page.screenshot() : null;
  await page.evaluate(() => {
    serial("<img> arm state: safe");
    serial("private fixture", { private: true });
    serial("wrong port", { port: "Demo B" });
    serial("stale reply", { revision: 0 });
    serial("wrong document", { documentId: "other" });
  });
  await button("Save").click();
  const saved = await page.evaluate(() => saved.lines);
  assert.deepEqual(saved.slice(4), ["<img> arm state: safe", "[withheld]"]);
  assert.equal(await consolePage.locator("img").count(), 0);
  assert.match(await consolePage.innerText(), /NOT SURE/);
  await press("Control+f");
  assert.ok(await consolePage.getByLabel("Find in serial output").evaluate(el => el === document.activeElement));
  await page.keyboard.type("voltage");
  assert.equal(await consolePage.locator(".oc-output div:visible").count(), 1);
  await quick("Test signal").click();
  await press("Control+Enter");
  assert.match(await dialog.innerText(), /TX · lab-only/);
  assert.ok(await button("Cancel").evaluate(el => el === document.activeElement
    && getComputedStyle(el).outlineStyle === "solid" && parseFloat(getComputedStyle(el).outlineWidth) >= 2));
  await press("Shift+Tab");
  assert.ok(await button("STOP ALL").evaluate(el => el === document.activeElement));
  await press("Shift+Tab");
  assert.ok(await dialog.locator(".ws-danger").evaluate(el => el === document.activeElement));
  await press("Tab");
  await press("Tab");
  assert.ok(await button("Cancel").evaluate(el => el === document.activeElement));
  await bounds(page);
  await press("Escape");
  assert.ok(await quick("Test signal").evaluate(el => el === document.activeElement));
  assert.equal(await page.evaluate(() => sent.length), 1);
  await line.focus();
  await press("Enter");
  await press("Tab");
  await press("Enter");
  assert.deepEqual(await page.evaluate(() => sent.map(e => [e.id, e.confirm])),
    [["console.read", false], ["console.lab", true]]);
  await quick("Restricted signal").click();
  await press("F5");
  assert.match(await dialog.innerText(), /illegal-tx/);
  await press("Control+Shift+F12");
  assert.equal(await dialog.count(), 0);
  assert.equal(await page.evaluate(() => sent.length), 2);
  await page.locator("#hide-results").click();
  await line.fill("custom reading");
  await press("Enter");
  await consolePage.locator(".oc-receipts").getByText(/custom reading · Sent/).waitFor();
  assert.equal(await page.evaluate(() => sent.at(-1).request.command), "custom reading");
  assert.ok(await button("Stop").isEnabled(), await button("Stop").getAttribute("title"));
  await line.press("Shift+F5");
  assert.equal(await page.evaluate(() => sent.at(-1).id), "console.stop");
  await line.fill("unregistered");
  await press("Enter");
  assert.match(await status.innerText(), /Unclassified/);
  await consolePage.locator("summary", { hasText: "View draft records" }).click();
  await button("Clear local device drafts").click();
  assert.ok(await page.evaluate(() => cleared));
  await consolePage.getByLabel("Operate device").selectOption("beta");
  assert.match(await status.innerText(), /Busy.*Firmware/);
  assert.ok(await line.isDisabled());
  assert.equal(await line.inputValue(), "");
  assert.equal(await consolePage.locator(".oc-output").textContent(), "");
  assert.equal(await page.evaluate(() => sent.length), 4);
  await bounds(page);
  await page.evaluate(() => panel.update({ ...source, revision: 2 }));
  await quick("Test signal").click();
  await press("F5");
  await page.evaluate(() => panel.update({ ...source, role: "viewer", revision: 3 }));
  assert.equal(await dialog.count(), 0);
  assert.ok(await line.isDisabled());
  await page.evaluate(() => panel.update({ ...source, revision: 2 }));
  assert.ok(await line.isDisabled());
  await page.evaluate(() => panel.destroy());
  assert.equal(await consolePage.count(), 0);
  return png;
}

async function revisions(page, harness) {
  await mount(page, harness);
  const root = page.locator(".op-console");
  const line = root.getByLabel("Raw command");
  const device = root.getByLabel("Operate device");
  await root.getByText("Board status").first().waitFor();
  await page.evaluate(() => {
    const read = peer.quickCommands;
    peer.quickCommands = event => event.request.port === "Demo A"
      ? new Promise(resolve => { window.release = () => resolve(read(event)); }) : read(event);
    window.loading = panel.update({ ...source, revision: 2 });
    window.restore = () => { peer.quickCommands = read; };
  });
  await device.selectOption("beta");
  await page.evaluate(async () => { release(); await loading; restore(); });
  assert.equal(await root.locator(".oc-choices button").count(), 0);
  await device.selectOption("alpha");
  await root.getByText("Board status").first().waitFor();
  await page.evaluate(() => {
    peer.replay = event => {
      sent.push(event);
      return new Promise(resolve => { window.finish = resolve; });
    };
  });
  await line.fill("sample status");
  await line.press("Enter");
  assert.ok(await line.isDisabled());
  await device.selectOption("beta");
  await page.evaluate(() => finish({ status: 200, body: { status: "sent", port: "Demo A",
    disposition: "host_write_complete", note: "Old receipt" } }));
  assert.doesNotMatch(await root.innerText(), /Old receipt/);
  await page.evaluate(() => {
    peer.replay = async event => {
      sent.push(event);
      return { status: 403, body: { needs_confirm: true, danger: "illegal-tx", label: "New warning" } };
    };
    return panel.update({ ...source, revision: 3 });
  });
  await line.fill("sample status");
  await line.press("Enter");
  assert.match(await root.getByRole("dialog").innerText(), /New warning/);
  await page.keyboard.press("Escape");
  assert.equal(await page.evaluate(() => sent.length), 2);
  await page.evaluate(() => {
    const devices = [{ ...source.devices[0], supportsArm: true }];
    return panel.update({ ...source, devices, home: { devices: 1, targets: 0 }, revision: 4 });
  });
  assert.match(await root.innerText(), /Targets · 0/);
  assert.match(await root.innerText(), /Captures · Unknown/);
  assert.ok(await root.getByRole("button", { name: "RF / Sub-GHz" }).isDisabled());
  await root.getByRole("button", { name: "Board status · READ", exact: true }).click();
  assert.equal(await page.evaluate(() => sent.at(-1).id), "console.read");
  await page.keyboard.press("Escape");
  await root.getByRole("button", { name: "STOP", exact: true }).click();
  assert.equal(await page.evaluate(() => sent.at(-1).id), "console.disarm");
  await page.keyboard.press("Escape");
  await root.locator("summary", { hasText: "two-factor" }).click();
  const token = root.getByLabel("token from device");
  await token.fill("fixture-only");
  await root.getByRole("button", { name: "Confirm token · ADMIN" }).click();
  assert.equal(await token.inputValue(), "");
  assert.doesNotMatch(await root.innerText(), /fixture-only/);
  await page.keyboard.press("Escape");
  await root.getByRole("button", { name: "Pause scroll" }).click();
  await page.evaluate(() => {
    for (let i = 0; i <= 1000; i++) serial(String(i), { revision: 4 });
  });
  assert.equal(await root.locator(".oc-output div").first().textContent(), "1");
  assert.match(await root.innerText(), /1 dropped/);
  await page.evaluate(() => panel.update({ ...source, currentDevice: "absent", revision: 5 }));
  assert.ok(await line.isDisabled());
  assert.equal(await device.inputValue(), "");
  await page.evaluate(() => panel.destroy());
}

if (process.env.CONSOLE_PROOF || process.env.CONSOLE_HEADLESS) {
  test("offline Console in the shared shell supports keyboard review, scoped replies and narrow layouts", async t => {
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
    await withOfflinePage(browser, {}, specimen(), revisions);
    if (process.env.CONSOLE_PROOF) writeFileSync(process.env.CONSOLE_PROOF, png, { flag: "wx" });
  });
}
