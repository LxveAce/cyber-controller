"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const appearance = require("../../src/ui/web/workspace/pages/settings/appearance.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/appearance.json");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");
const tokens = require("../../src/ui/web/workspace/kit/tokens.json");

test("Appearance belongs to Settings and leaves folders out", () => {
  const settings = catalog.stages.find(stage => stage.id === "settings");
  assert.equal(settings.pages.find(page => page.slug === manifest.slug).label, "Appearance");
  const registry = appearance.createRegistry(manifest);
  const access = { host: "browser", role: "viewer", context: "appearance", capabilities: {} };
  for (const command of registry.commands) {
    assert.equal(command.shortcut, null);
    assert.equal(command.handler, command.id);
    assert.ok(registry.reason(command.id, { ...access, role: "guest" }));
    if (command.dangerClass.includes("WRITES")) assert.equal(command.confirmation, "required");
  }
  assert.equal(registry.reason("appearance.save", access), null);
  assert.deepEqual(registry.commands.map(command => command.id), ["appearance.reload", "appearance.save"]);
  assert.throws(() => appearance.createRegistry({ ...manifest, slug: "devices" }));
});

test("only an explicit workspace choice overrides the host default", () => {
  for (const choice of [null, "Pro", "Simple", "https://example.invalid"]) {
    assert.equal(appearance.nextOpen({ getItem: () => choice }), null);
  }
  assert.equal(appearance.nextOpen({ getItem() { throw Error(); } }), null);
  assert.equal(appearance.nextOpen({ getItem: () => "legacy" }), "/reform?workspace=legacy");
  assert.equal(appearance.nextOpen({ getItem: () => "new" }), "/work/devices/inventory");
});

function shell(role = "operator", host = "webview") {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const styles = ["kit/frame", "kit/tokens", "kit/persistence", "pages/settings/appearance"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "kit/persistence", "pages/settings/appearance"];
  const data = JSON.stringify({ manifest, tokens, catalog, role, host });
  const html = read("shell.html")
    .replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace(/<link rel="stylesheet".*?>/, "")
    .replace(/<script defer .*?<\/script>/, "")
    .replace("</body>", () => styles.map(name => "<style>" + read(name + ".css") + "</style>").join("") +
      scripts.map(name => "<script>" + read(name + ".js") + "</script>").join("") +
      "<script>window.sample = " + data + "</script></body>");
  return {
    html, fixtures: {},
    async mount() {
      const { manifest, tokens, catalog, role, host } = window.sample;
      const initial = { documentId: "display", revision: 1, page: "Appearance",
        breadcrumb: "Settings / Appearance", session: "Sample session", connected: false };
      const frame = WorkspaceFrame.mount(document, { initial });
      document.querySelector(".stage").textContent = "Settings";
      const values = new Map();
      window.storage = { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) };
      window.calls = [];
      window.snapshot = {
        version: 1, revision: 4, outdated: false, tasks: [],
        state: { page: "appearance", theme: "light", density: "compact", depth: "Simple", mode: "Pro",
          sessionRef: "session", selection: {}, layouts: {}, filterRefs: [], history: ["saved"] }
      };
      window.options = {
        ...initial, host, role, tokens, catalog, storage, width: innerWidth, height: innerHeight,
        registry: CCAppearance.createRegistry(manifest), router: WorkspaceRoutes.createRouter(catalog),
        stopAll: frame.requestStop, csrf: "sample", navigate: href => { window.destination = href; },
        async fetch(url, init) {
          const body = init.body && JSON.parse(init.body);
          calls.push({ url, method: init.method, body, csrf: init.headers?.["X-CSRF-Token"] });
          if (url === "/api/work/state") {
            if (window.conflict && body) return { ok: false, status: 409 };
            if (body) snapshot = { ...snapshot, state: body.state, revision: body.revision + 1 };
            return { ok: true, json: async () => structuredClone(snapshot) };
          }
          throw Error("Unexpected endpoint");
        }
      };
      window.reopen = async () => {
        window.view?.destroy();
        window.view = WorkspaceRoutes.mountComponent(CCAppearance, document.getElementById("document"), options);
        await view.ready;
      };
      await reopen();
    }
  };
}

async function bounds(page) {
  const overflow = await page.evaluate(() => {
    const nodes = [document.documentElement, document.querySelector("main"),
      ...document.querySelectorAll(".appearance, .appearance :not(input,option)")];
    return nodes.filter(node => node.clientWidth && node.scrollWidth > node.clientWidth + 1)
      .map(node => node.className || node.tagName);
  });
  assert.deepEqual(overflow, []);
  const stop = page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all");
  assert.ok(await stop.evaluate(el => {
    const rect = el.getBoundingClientRect();
    return rect.width && rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight;
  }));
}

test("standalone browser choices never load or replace the workspace profile", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const proof = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, shell(), async page => {
    const button = name => page.locator(".appearance").getByRole("button", { name, exact: true });
    const choice = page.getByLabel("Workspace on next open");
    const next = () => page.evaluate(() => CCAppearance.nextOpen(storage));
    assert.equal(await page.getByLabel("Theme", {exact: true}).count(), 0);
    assert.equal(await page.getByLabel("Density").count(), 0);
    assert.equal(await page.locator("body").getAttribute("data-theme"), null);
    assert.deepEqual(await page.evaluate(() => calls), []);
    await choice.selectOption("legacy");
    assert.equal(await next(), "/reform?workspace=legacy");
    await page.getByLabel("Color palette").selectOption("ocean");
    await page.evaluate(() => reopen());
    assert.equal(await choice.inputValue(), "legacy");
    assert.equal(await page.getByLabel("Color palette").inputValue(), "ocean");
    await choice.selectOption("new");
    assert.equal(await next(), "/work/devices/inventory");
    assert.equal(await page.evaluate(() => window.destination), undefined);
    await page.getByText("Platform tips and credits").click();
    await choice.focus();
    await page.keyboard.press("Tab");
    await bounds(page);
    const png = await page.screenshot();

    const folder = page.getByLabel("Firmware vault path");
    const dialog = page.getByRole("dialog");
    assert.equal(await folder.count(), 0);
    assert.equal(await page.evaluate(() => calls.some(c => c.url === "/api/settings")), false);
    assert.deepEqual(await page.evaluate(() => calls), []);
    await button("Preferences").click();
    assert.equal(await page.evaluate(() => destination), "/work/settings/preferences");
    const changes = await page.evaluate(async () => {
      const stale = view.update({ documentId: "display", revision: 1 });
      const other = view.update({ documentId: "other", revision: 2 });
      const changed = view.update({ documentId: "display", revision: 2, role: "viewer" });
      await view.ready;
      return [stale, other, changed];
    });
    assert.deepEqual(changes, [false, false, true]);
    assert.equal(await dialog.count(), 0);
    assert.equal(await folder.count(), 0);
    assert.equal(await page.evaluate(() => calls.filter(c => c.method === "POST").length), 0);
    return png;
  });

  await withOfflinePage(browser, { viewport: { width: 480, height: 400 }, deviceScaleFactor: 2,
    reducedMotion: "reduce" }, shell("viewer", "browser"), async page => {
    assert.equal(await page.evaluate(() => calls.some(c => c.url === "/api/settings")), false);
    assert.equal(await page.getByLabel("Firmware vault path").count(), 0);
    await page.evaluate(() => { storage.setItem = () => { throw Error(); }; });
    await page.getByLabel("Workspace on next open").selectOption("legacy");
    assert.equal(await page.evaluate(() => CCAppearance.nextOpen(storage)), null);
    assert.match(await page.locator(".appearance").innerText(), /could not save/i);
    await bounds(page);
    assert.equal(await page.getByRole("button", {name: /Save appearance/}).count(), 0);
    assert.deepEqual(await page.evaluate(() => calls), []);
    await page.evaluate(async () => {
      options.fetch = async () => ({ ok: false, status: 403 });
      storage.getItem = () => { throw Error(); };
      await reopen();
    });
    assert.match(await page.locator(".appearance").innerText(), /Using Ace Purple/);
    assert.equal(await page.getByLabel("Theme", {exact: true}).count(), 0);
  });
  if (process.env.APPEARANCE_PROOF) {
    fs.writeFileSync(process.env.APPEARANCE_PROOF, proof, { flag: "wx" });
  }
});
