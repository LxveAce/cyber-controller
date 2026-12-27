"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const updates = require("../../src/ui/web/workspace/pages/settings/updates.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/updates.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");

const current = "2.4.0";
const tag = "v2.5.0";
const newer = { ok: true, status: "NEWER", current, behind: 1, latest_tag: tag };
const offline = { ok: false, status: "OFFLINE", current, reason: "offline" };
const sample = {
  version: current, installation: { current, recorded: current, outcome: "same" },
  update: newer, settings: { enabled: true, suppressed: false, offline_error_suppressed: false },
  install: {
    in_place: true, phase: "staged", tag,
    replaces: "Restarting replaces the program and keeps the current version for recovery.",
    kept: { version: "2.3.0", said: "Version 2.3.0 is kept on this computer." },
    go_back: { from: current, to: "2.3.0" }
  }
};

test("Settings owns Updates and only local desktop operators can replace the program", () => {
  const registry = updates.createRegistry(manifest);
  const here = { role: "operator", host: "webview", context: "document",
    capabilities: { localOnly: true, madeHere: true } };
  assert.equal(routes.stages.find(s => s.id === "settings").pages.find(p => p.slug === manifest.slug).label, "Updates");
  for (const item of registry.commands) {
    assert.equal(item.page, "updates");
    assert.equal(item.id, item.handler);
    assert.equal(registry.reason(item.id, here), null);
    assert.ok(registry.reason(item.id, { ...here, role: "guest" }));
    if (item.id === "updates.check") continue;
    assert.ok(registry.reason(item.id, { ...here, role: "viewer" }));
    assert.equal(item.confirmation, "required");
    for (const key of ["localOnly", "madeHere"]) {
      assert.ok(registry.reason(item.id, { ...here, capabilities: { ...here.capabilities, [key]: false } }));
    }
  }
  for (const key of ["download", "restart", "rollback"]) {
    const id = "updates." + key;
    assert.ok(registry.reason(id, { ...here, host: "browser" }));
    assert.deepEqual(registry.commands.find(c => c.id === id).dangerClass.slice(0, 2), ["WRITES", "ADMIN"]);
  }
});

test("offline, malformed and conflicting checks cannot authorize installation", () => {
  assert.equal(updates.checkResult(offline, current).kind, "offline");
  assert.equal(updates.checkResult(newer, current).tag, tag);
  assert.equal(updates.checkResult({ ok: true, current, status: "UP_TO_DATE", behind: 0,
    latest_tag: "v2.4.0" }, current).kind, "current");
  for (const value of [null, {}, { ...newer, behind: 0 }, { ...newer, current: "2.3.0" },
    { ...newer, latest_tag: "v2/other" }, { ...newer, latest_tag: "v2.4.0" },
    { ...newer, latest_tag: "v2.3.0" }, { ...newer, latest_tag: "v2.4.0-rc.2" },
    { ...newer, status: "UP_TO_DATE", behind: 0 },
    { ...offline, latest_tag: tag }, { ...offline, latest_url: "untrusted" }]) {
    assert.equal(updates.checkResult(value, current).kind, "invalid");
  }
  assert.equal(updates.checkResult({ ...newer, latest_tag: "v2.10.0" }, current).kind, "newer");
});

test("restart and rollback require consistent version evidence and a stationary installer", () => {
  const state = install => updates.describe({ ...sample, install: { ...sample.install, ...install } });
  assert.equal(state({}).restart, tag);
  assert.deepEqual(state({}).rollback, sample.install.go_back);
  for (const phase of ["going_back", "handed_over", "downloading", "unknown"]) {
    assert.equal(state({ phase }).rollback, null);
    assert.equal(state({ phase }).restart, null);
  }
  assert.equal(state({ tag: "v2.6.0" }).restart, null);
  assert.equal(state({ in_place: false }).restart, null);
  assert.equal(state({ kept: {} }).rollback, null);
  assert.equal(state({ go_back: { from: "2.1.0", to: "2.3.0" } }).rollback, null);
  assert.equal(updates.describe({ ...sample, version: "<unknown>" }).rollback, null);
  assert.equal(updates.describe({ ...sample, update: offline }).restart, null);
});

function shell() {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "pages/settings/updates"];
  const scripts = ["kit/frame", "kit/routes", "kit/registry", "pages/settings/updates"];
  const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => styles.map(p => "<style>" + read(p + ".css") + "</style>").join("") +
      scripts.map(p => "<script>" + read(p + ".js") + "</script>").join("") +
      "<script>window.data = " + JSON.stringify({ sample, manifest, routes, offline, newer }) + "</script></body>");
  return { html, fixtures: {}, async mount() {
    const initial = { page: "Updates", breadcrumb: "Settings / Updates", session: "Sample session",
      documentId: "example", revision: 1, connected: false, host: "webview", role: "operator",
      capabilities: { localOnly: true, madeHere: true } };
    const frame = WorkspaceFrame.mount(document, { initial });
    document.querySelector(".stage").textContent = "Settings";
    window.calls = [];
    window.reply = () => data.offline;
    window.options = { ...initial, registry: CCUpdates.createRegistry(data.manifest), updates: data.sample,
      requests: {}, stopAll: frame.requestStop, invoke(id, request) {
        calls.push({ id, request });
        return window.reply(id, request);
      } };
    const router = WorkspaceRoutes.createRouter(data.routes);
    window.view = await router.mountPage("updates", CCUpdates, document.getElementById("document"), options);
  } };
}

async function fits(page) {
  const overflow = await page.evaluate(() => [...document.querySelectorAll("html, #document, .updates, .updates *")]
    .filter(el => el.clientWidth && el.scrollWidth > el.clientWidth)
    .map(el => el.id || el.tagName));
  assert.deepEqual(overflow, []);
}

test("offline shell exercises the keyboard, dialogs, revisions and narrow layout", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  await withOfflinePage(browser, { viewport: { width: 1024, height: 768 } }, shell(), async page => {
    const click = name => page.getByRole("button", { name }).click();
    const dialog = page.getByRole("dialog");
    const confirm = name => dialog.getByRole("button", { name }).click();
    const auto = page.getByRole("checkbox", { name: /Auto-check/ });
    await page.evaluate(() => {
      window.reply = (id, request) => ({ ok: true, updates: request });
    });
    await auto.press("Space");
    await confirm("Save setting");
    assert.equal(await auto.isChecked(), false);
    await page.evaluate(() => { window.reply = () => data.offline; });
    await click("Check now");
    assert.equal(await dialog.getByRole("checkbox").count(), 0);
    await confirm("OK");
    assert.equal(await page.evaluate(() => calls.at(-1).id), "updates.check");
    await page.evaluate(() => {
      view.update({ ...options, revision: 2, updates: { ...data.sample,
        install: { ...data.sample.install, phase: "idle", tag: null } } });
      window.reply = () => data.newer;
    });
    await click("Check now");
    await confirm("Download & install");
    await page.evaluate(() => {
      window.reply = () => ({ ...data.sample.install, phase: "failed", said: "Verification failed." });
    });
    await confirm("Download and check update");
    assert.match(await dialog.innerText(), /Verification failed/);
    await confirm("OK");
    assert.deepEqual(await page.evaluate(() => calls.map(c => c.id)), [
      "updates.auto", "updates.check", "updates.check", "updates.download"
    ]);
    assert.equal(await page.locator(".updates a").count(), 0);
    await page.evaluate(() => { window.reply = () => new Promise(resolve => { window.finish = resolve; }); });
    await click("Check now");
    await page.keyboard.press("Control+Shift+F12");
    await page.evaluate(() => finish(data.newer));
    assert.equal(await dialog.count(), 0);
    assert.match(await page.locator(".updates").innerText(), /2\.4\.0/);
    await click("Download and check update");
    await confirm("Download and check update");
    await page.keyboard.press("Control+Shift+F12");
    await page.evaluate(() => finish({ ...data.sample.install, phase: "failed", said: "Verification failed." }));
    assert.equal(await dialog.count(), 0);
    assert.match(await page.locator(".updates").innerText(), /Verification failed/);
    await page.evaluate(() => { window.reply = () => ({ ...data.sample.install, tag: "v2.6.0" }); });
    await click("Download and check update");
    await confirm("Download and check update");
    assert.match(await page.locator(".updates").innerText(), /Change unconfirmed/);
    assert.equal(await page.locator('[data-action="restart"]:enabled').count(), 0);
    assert.equal(await page.evaluate(() => calls.some(c => c.id === "updates.release")), false);
  });
  const proof = await withOfflinePage(browser, { viewport: { width: 1120, height: 768 } }, shell(), async page => {
    const body = () => page.locator(".updates").innerText();
    const key = k => page.keyboard.press(k);
    const focus = () => page.evaluate(() => document.activeElement.textContent);
    const button = name => page.getByRole("button", { name });
    const dialog = page.getByRole("dialog");
    assert.equal(await page.evaluate(() => navigator.onLine), false);
    assert.match(await body(), /Verified.*v2\.5\.0/);
    assert.match(await body(), /not installed/i);
    await button("Check now").focus();
    await key("Tab");
    assert.ok(await page.evaluate(() => document.activeElement.matches(".updates :focus-visible") &&
      getComputedStyle(document.activeElement).outlineStyle !== "none"));
    await fits(page);
    const png = await page.screenshot();
    await button("Go back to the kept version").press("Enter");
    assert.match(await focus(), /Stay on this version/);
    assert.match(await dialog.innerText(), /2\.4\.0/);
    assert.match(await dialog.innerText(), /2\.3\.0/);
    await key("Escape");
    assert.match(await focus(), /Go back to the kept version/);
    await key("Enter");
    await page.evaluate(() => view.update({ ...options, revision: 2 }));
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await page.evaluate(() => calls), []);
    await button("Check now").press("Enter");
    assert.match(await dialog.innerText(), /Update check unavailable/);
    await key("Enter");
    assert.match(await body(), /2\.4\.0/);
    assert.equal(await button("Restart when safe").isEnabled(), false);
    assert.deepEqual(await page.evaluate(() => calls), [{ id: "updates.check", request: {} }]);
    await page.evaluate(() => { window.reply = () => data.newer; });
    await button("Check now").press("Space");
    assert.match(await dialog.innerText(), /Update available/);
    await key("Escape");
    await button("Restart when safe").press("Enter");
    assert.equal(await focus(), "Cancel");
    await key("Escape");
    await button("Go back to the kept version").press("Enter");
    await page.evaluate(() => { window.reply = () => ({ phase: "going_back", tag: "2.3.0" }); });
    await button("Go back when safe").press("Enter");
    assert.deepEqual(await page.evaluate(() => calls.at(-1)), {
      id: "updates.rollback", request: { from: current, to: "2.3.0" }
    });
    assert.match(await body(), /after restart/i);
    await page.evaluate(() => { window.reply = () => new Promise(resolve => { window.finish = resolve; }); });
    await button("Check now").press("Enter");
    await page.evaluate(() => {
      view.update({ ...options, revision: 3, role: "guest" });
      finish(data.newer);
    });
    assert.doesNotMatch(await body(), /2\.4\.0|2\.5\.0/);
    assert.equal(await dialog.count(), 0);
    await page.evaluate(() => view.destroy());
    assert.equal(await page.locator(".updates").count(), 0);
    return png;
  });
  await withOfflinePage(browser, { viewport: { width: 480, height: 420 }, deviceScaleFactor: 2,
    reducedMotion: "reduce" }, shell(), async page => {
    await page.evaluate(() => view.update({ ...options, theme: "light", density: "touch", revision: 2,
      updates: { ...data.sample, install: { ...data.sample.install, phase: "failed",
        said: "<img src=x>" + "a".repeat(180) } } }));
    assert.equal(await page.locator(".updates img, .updates a").count(), 0);
    assert.match(await page.locator(".updates").innerText(), /Update failed/);
    await fits(page);
    await page.getByRole("button", { name: "Go back to the kept version" }).click();
    await fits(page);
    await page.keyboard.press("Control+Shift+F12");
    assert.equal(await page.getByRole("dialog").count(), 0);
    assert.deepEqual(await page.evaluate(() => calls), []);
  });
  if (process.env.UPDATES_PROOF) fs.writeFileSync(process.env.UPDATES_PROOF, proof, { flag: "wx" });
});
