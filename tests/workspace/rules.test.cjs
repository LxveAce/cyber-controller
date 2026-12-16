"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { readFileSync, writeFileSync } = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const routes = require("../../src/ui/web/workspace/kit/routes.json");
const manifest = require("../../src/ui/web/workspace/pages/operate/rules.json");

const catalog = {
  pages: ["rules"], roles: ["operator", "viewer"], contexts: ["rules"],
  handlers: manifest.commands.map(item => item.handler), capabilities: ["fixture"],
};
const snapshot = { version: 1, revision: "demo", commands: manifest.commands, disabled: {} };
const access = { host: "browser", context: "rules", role: "operator", capabilities: { fixture: true } };

test("Operate owns Rules and only operators can change a simulated policy", () => {
  assert.equal(manifest.slug, "rules");
  assert.ok(routes.stages.find(s => s.id === "operate").pages.some(p => p.slug === manifest.slug));
  const registry = createRegistry(snapshot, catalog);
  for (const item of registry.commands) {
    assert.equal(item.page, "rules");
    assert.equal(registry.reason(item.id, access), null);
    assert.ok(registry.reason(item.id, { ...access, capabilities: { fixture: false } }));
    const read = item.dangerClass.includes("READ");
    assert.equal(item.confirmation, read ? "none" : "required");
    assert.equal(!registry.reason(item.id, { ...access, role: "viewer" }), read);
  }
  const risk = id => registry.commands.find(c => c.id === id).dangerClass;
  for (const id of ["rules.add", "rules.enable"]) {
    assert.ok(risk(id).includes("TX") && risk(id).includes("WRITES"));
  }
  assert.deepEqual(risk("rules.disable"), ["WRITES"]);
  assert.deepEqual(risk("rules.remove"), ["ERASES"]);
  assert.deepEqual(risk("rules.clearHistory"), ["ERASES"]);
});

const rule = {
  name: "Workshop review", enabled: false, offensive: true, danger: "lab-only",
  target_type: "ap", ssid_pattern: "Workshop", min_rssi: -75, cooldown: 30,
  device_port: "Demo A", command_template: "Sample A",
};

function specimen() {
  const read = file => readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "kit/grid", "pages/operate/rules"];
  const scripts = ["kit/routes", "kit/tokens", "kit/frame", "kit/registry", "kit/grid", "pages/operate/rules"];
  const html = read("shell.html")
    .replace(/<link rel="stylesheet".*?>/, () => styles.map(name =>
      "<style>" + read(name + ".css") + "</style>").join(""))
    .replace("{{ frame | tojson }}", () => read("kit/frame.json"))
    .replace(/<script defer.*?<\/script>/, "")
    .replace(/{% if standalone %}.*?{% endif %}/, " data-workspace")
    .replace("</body>", () => scripts.map(name =>
      "<script>" + read(name + ".js") + "</script>").join("") + "</body>");
  return { html, fixtures: {}, mount() {} };
}

async function open(page) {
  await page.evaluate(async ({ rule, access, catalog, snapshot, routes }) => {
    const devices = ["Demo A", "Demo B"].map(port => ({ id: port, port, connected: true }));
    const initial = { ...access, documentId: "sample", revision: 1, devices,
      session: "Offline rehearsal", page: "Rules", breadcrumb: "Operate / Rules",
      connected: true, safety: null };
    const frame = WorkspaceFrame.mount(document, { initial, fetch: async () => Response.json({}) });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("operate"),
      "Operate", document.getElementById("device-count"));
    const actions = [
      { id: "a", time: "09:42:18", action: "Record", target: "Office", device: "Demo B", status: "Unknown" },
      { id: "b", time: "09:40:03", action: "Mark", target: "West", device: "Demo B", status: "Refused" },
    ];
    const fixture = {
      synthetic: true, events: ["09:42:18   Waiting for a device report", "09:40:03   Action refused"],
      rules: [rule, { ...rule, name: "Office log", enabled: true, offensive: false, danger: "",
        ssid_pattern: "Office", device_port: "Demo B", command_template: "Sample B" }],
      templates: [{ command_template: "Sample A", offensive: true, danger: "lab-only" }],
    };
    window.calls = [];
    window.queries = [];
    window.source = {
      ...initial, fixture, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
      requestStop: frame.requestStop,
      rehearse(event) {
        window.calls.push(event);
        if (window.reply?.fixture) {
          window.source = { ...source, fixture: reply.fixture, revision: reply.revision };
        }
        return window.reply;
      },
      async post(url, request) {
        window.queries.push([url, request]);
        return { valid: true, page: actions, total: actions.length, matched: actions.length,
          revision: request.revision, requestRevision: request.requestRevision, nextCursor: null };
      },
    };
    const router = WorkspaceRoutes.createRouter(routes);
    window.panel = await router.mountPage("rules", CCRules, document.getElementById("document"), source);
    window.change = patch => {
      window.source = { ...source, revision: source.revision + 1, ...patch };
      panel.update(source);
    };
  }, { rule, access, catalog, snapshot, routes });
}

async function fits(page) {
  const overflow = await page.evaluate(() => {
    const nodes = [document.documentElement, document.querySelector("main"),
      ...document.querySelectorAll(".rules, .rules :is(dialog, .rules-band, label, button, dd)")];
    return nodes.filter(el => el.scrollWidth > el.clientWidth + 1).map(el => el.outerHTML.slice(0, 90));
  });
  assert.deepEqual(overflow, []);
}

async function review(page) {
  const enable = page.getByRole("button", { name: /^Enable/ });
  await enable.focus();
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", { name: /Arm the offensive rule/ });
  assert.ok(await dialog.isVisible());
  assert.match(await dialog.innerText(), /Demo A/);
  assert.match(await dialog.innerText(), /lab-only/);
  assert.match(await dialog.innerText(), /Workshop review/);
  assert.ok(await dialog.getByRole("button", { name: /^Enable/ }).isDisabled());
  assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
  await fits(page);
  await page.keyboard.press("Escape");
  assert.ok(await enable.evaluate(node => node === document.activeElement && node.matches(":focus-visible")));
  await page.keyboard.press("Space");
  await dialog.getByRole("checkbox").check();
  await page.evaluate(() => {
    const staleButton = document.querySelector("dialog[open] .rules-actions button:last-child");
    change({ fixture: { ...source.fixture, rules: source.fixture.rules.map(row =>
      ({ ...row, device_port: "Demo B", ssid_pattern: "Room 2" })) } });
    staleButton.click();
  });
  assert.equal(await dialog.count(), 0);
  assert.deepEqual(await page.evaluate(() => calls), []);
  await enable.click();
  assert.match(await dialog.innerText(), /Room 2/);
  assert.ok(!await dialog.getByRole("checkbox").isChecked());
  await dialog.getByRole("checkbox").check();
  await dialog.getByRole("button", { name: /^Enable/ }).click();
  assert.deepEqual(await page.evaluate(() => calls.map(e =>
    [e.id, e.revision, e.request.device_port, e.request.ssid_pattern])),
  [["rules.enable", 2, "Demo B", "Room 2"]]);
  assert.match(await page.locator(".rules-note[role=status]").innerText(), /Unknown result/);
}

async function edit(page) {
  const button = name => page.locator(".rules").getByRole("button", { name });
  await button(/^Add rule/i).click();
  await button(/^OK/).click();
  assert.match(await page.locator(".rules").innerText(), /Invalid Rule/);
  await page.getByLabel("Rule name").fill("New sample");
  await page.getByLabel("Rule command").fill("Sample A");
  await button(/^OK/).click();
  assert.match(await page.locator(".rules").innerText(), /device port/i);
  await page.getByLabel("Rule device").selectOption("Demo B");
  await page.getByLabel("Minimum RSSI", { exact: false }).fill("0");
  await page.getByLabel("Per-target cooldown", { exact: false }).fill("0");
  await button(/^OK/).click();
  const dialog = page.getByRole("dialog");
  assert.match(await dialog.innerText(), /disabled/);
  await dialog.getByRole("checkbox").check();
  await page.evaluate(() => {
    const input = document.querySelector('[aria-label="SSID contains"]');
    input.value = "Changed";
    input.dispatchEvent(new Event("input", { bubbles: true }));
  });
  assert.equal(await dialog.count(), 0);
  await button(/^OK/).click();
  assert.ok(!await dialog.getByRole("checkbox").isChecked());
  await dialog.getByRole("checkbox").check();
  await page.evaluate(() => {
    window.reply = { status: "added", offensive: true, enabled: false, revision: source.revision + 1,
      fixture: { ...source.fixture, rules: [...source.fixture.rules,
        { ...source.fixture.rules[0], name: "New sample", device_port: "Demo B",
          ssid_pattern: "Changed", min_rssi: 0, cooldown: 0 }] } };
  });
  await dialog.getByRole("button", { name: /^Add rule/i }).click();
  assert.match(await page.locator(".rules [role=status]").first().innerText(), /disabled/i);
  assert.ok(await page.getByRole("radio", { name: /New sample.*Disabled/ }).isVisible());
  assert.deepEqual(await page.evaluate(() => calls.map(e =>
    [e.id, e.request.min_rssi, e.request.cooldown, e.request.ssid_pattern])),
  [["rules.add", 0, 0, "Changed"]]);
}

async function checkAccess(page) {
  await page.evaluate(() => change({ role: "viewer" }));
  assert.ok(await page.getByRole("button", { name: /^Enable/ }).isDisabled());
  await page.evaluate(({ snapshot, catalog }) => {
    window.full = source.registry;
    const commands = snapshot.commands.filter(c => c.roles.includes("viewer"));
    change({ registry: CCCommandRegistry.createRegistry({ ...snapshot, commands }, catalog) });
  }, { snapshot, catalog });
  assert.ok(await page.getByRole("radio", { name: /Workshop review/ }).isVisible());
  assert.equal(await page.getByRole("button", { name: /WRITES|ERASES/ }).count(), 0);
  await page.getByRole("button", { name: "Clear Log" }).click();
  assert.match(await page.getByRole("log").innerText(), /Waiting for events/);
  await page.evaluate(() => change({ role: "operator", registry: full }));
}

async function checkResults(page) {
  const button = name => page.locator(".rules").getByRole("button", { name });
  await page.getByRole("radio", { name: /Office log/ }).check();
  for (const [action, reply, expected] of [
    [/^Disable/, { status: "ok", enabled: false }, /Rule disabled/],
    [/^Remove Rule/, { status: "not_found" }, /Rule not found/],
    [/^Clear History/, { status: "denied" }, /Access denied/],
  ]) {
    await page.evaluate(reply => { window.reply = reply; }, reply);
    await button(action).click();
    await page.getByRole("dialog").getByRole("button", { name: action }).click();
    assert.match(await page.locator(".rules-note[role=status]").innerText(), expected);
  }
  await button(/^Remove Rule/).click();
  await page.evaluate(() => { window.reply = new Promise(resolve => { window.finish = resolve; }); });
  await page.getByRole("dialog").getByRole("button", { name: /^Remove Rule/ }).click();
  await page.evaluate(() => {
    change({ connected: false });
    finish({ status: "removed" });
    panel.update({ ...source, revision: source.revision - 1, connected: true });
  });
  assert.ok(await button(/^Remove Rule/).isDisabled());
  assert.doesNotMatch(await page.locator(".rules").innerText(), /Rule removed/);
  await page.evaluate(() => change({ connected: true }));
  await page.getByRole("radio", { name: /Workshop review/ }).check();
}

test("Rules in the offline shell preserves scope, review, focus and layout", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  let png;
  for (const [mode, width, height] of [["dark", 1440, 900], ["light", 1024, 768],
    ["forced", 1024, 768], ["zoom", 512, 384]]) {
    const options = { viewport: { width, height }, deviceScaleFactor: mode === "zoom" ? 2 : 1,
      forcedColors: mode === "forced" ? "active" : "none", reducedMotion: "reduce" };
    await withOfflinePage(browser, options, specimen(), async page => {
      await open(page);
      if (mode === "light") await page.evaluate(() => { document.body.dataset.theme = "light"; });
      assert.deepEqual(await page.evaluate(() => calls), []);
      assert.equal(await page.evaluate(() => queries[0][0]), "/api/work/query");
      assert.ok(await page.getByRole("gridcell", { name: "Refused" }).isVisible());
      await fits(page);
      const selected = page.getByRole("radio", { name: /Workshop review/ });
      await selected.focus();
      await page.keyboard.press("ArrowDown");
      assert.ok(await page.getByRole("button", { name: /^Disable/ }).isVisible());
      await page.keyboard.press("ArrowUp");
      if (mode === "dark") png = await page.screenshot();
      if (mode === "light") await edit(page);
      else await review(page);
      await checkAccess(page);
      if (mode === "dark") await checkResults(page);
      await page.getByRole("button", { name: /^Enable/ }).click();
      await page.keyboard.press("Control+Shift+F12");
      assert.equal(await page.getByRole("dialog").count(), 0);
      await page.evaluate(() => change({ role: "denied" }));
      assert.doesNotMatch(await page.locator(".rules").innerText(), /Workshop review/);
      await page.evaluate(() => panel.destroy());
      assert.equal(await page.locator(".rules").count(), 0);
      t.diagnostic(mode + " passed keyboard and overflow checks");
    });
  }
  t.diagnostic("Screenshot SHA-256 " + require("node:crypto").createHash("sha256").update(png).digest("hex"));
  if (process.env.RULES_PROOF) writeFileSync(process.env.RULES_PROOF, png, { flag: "wx" });
});
