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

test("Appearance belongs to Settings and limits folder changes to operators", () => {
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
  assert.ok(registry.reason("appearance.folder", access));
  assert.ok(registry.reason("appearance.browse", { ...access, role: "operator" }));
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
        pickFolder(kind, draft, done) { window.pick = { kind, draft, done }; },
        async fetch(url, init) {
          const body = init.body && JSON.parse(init.body);
          calls.push({ url, method: init.method, body, csrf: init.headers?.["X-CSRF-Token"] });
          if (url === "/api/work/state") {
            if (window.conflict && body) return { ok: false, status: 409 };
            if (body) snapshot = { ...snapshot, state: body.state, revision: body.revision + 1 };
            return { ok: true, json: async () => structuredClone(snapshot) };
          }
          if (url !== "/api/settings") throw Error("Unexpected endpoint");
          const vault = body?.vault ?? { dir: "sample/archive" };
          return { ok: true, json: async () => ({ ok: true, settings: { vault }, run_only: !!body }) };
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

if (process.env.APPEARANCE_PROOF) test("offline shell restores choices, handles conflicts and keeps folder drafts private", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const proof = await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, shell(), async page => {
    const button = name => page.locator(".appearance").getByRole("button", { name, exact: true });
    const theme = page.getByRole("combobox", { name: "Theme", exact: true });
    const choice = page.getByLabel("Workspace on next open");
    const next = () => page.evaluate(() => CCAppearance.nextOpen(storage));
    assert.equal(await theme.inputValue(), "light");
    assert.equal(await page.locator("body").getAttribute("data-theme"), "light");
    assert.equal(await page.locator("body").getAttribute("data-density"), "compact");
    assert.doesNotMatch(await page.locator(".appearance").innerText(), /\b(Pro|Simple)\b/);
    await page.locator("main").focus();
    await page.keyboard.press("Tab");
    assert.ok(await theme.evaluate(el => el.matches(":focus-visible")));
    await page.keyboard.press("Control+m");
    assert.equal(await page.evaluate(() => calls.length), 2);
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Home");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    assert.ok(await button("Cancel").evaluate(el => el === document.activeElement));
    await page.keyboard.press("Escape");
    assert.ok(await button("Save appearance · WRITES").evaluate(el => el === document.activeElement));
    assert.equal(await page.evaluate(() => calls.length), 2);
    await page.keyboard.press("Enter");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Enter");
    const put = await page.evaluate(() => calls.find(c => c.method === "PUT"));
    assert.equal(put.csrf, "sample");
    assert.equal(put.body.revision, 4);
    assert.deepEqual(put.body.state, { page: "appearance", theme: "dark", density: "default",
      sessionRef: "session", selection: {}, layouts: {}, filterRefs: [], history: ["saved"] });
    await choice.selectOption("legacy");
    assert.equal(await next(), "/reform?workspace=legacy");
    await page.getByLabel("Color palette").selectOption("ocean");
    await page.evaluate(() => reopen());
    assert.equal(await theme.inputValue(), "dark");
    assert.equal(await choice.inputValue(), "legacy");
    assert.equal(await page.getByLabel("Color palette").inputValue(), "ocean");
    await choice.selectOption("new");
    assert.equal(await next(), "/work/devices/inventory");
    assert.equal(await page.evaluate(() => window.destination), undefined);
    await page.getByText("Platform tips and credits").click();
    await theme.focus();
    await page.keyboard.press("Tab");
    await bounds(page);
    const png = await page.screenshot();

    const folder = page.getByLabel("Firmware vault path");
    await button("Edit folder").click();
    const dialog = page.getByRole("dialog");
    await dialog.getByText("Browse…").click();
    assert.equal(await page.evaluate(() => pick.kind), "firmware_vault");
    await page.keyboard.press("Escape");
    await page.evaluate(() => pick.done("late reply"));
    assert.equal(await folder.inputValue(), "sample/archive");
    await button("Edit folder").click();
    await dialog.getByLabel(/Folder path/).fill("sample/new");
    await button("Use folder").click();
    assert.equal(await folder.inputValue(), "sample/new");
    await button("Save folder · WRITES").click();
    await dialog.getByRole("button", { name: /Save folder/ }).click();
    assert.deepEqual(await page.evaluate(() => calls.find(c => c.method === "POST").body),
      { vault: { dir: "sample/new" } });
    assert.match(await page.locator(".appearance").innerText(), /not written to disk/i);
    await page.evaluate(() => { window.conflict = true; });
    await theme.selectOption("light");
    await button("Save appearance · WRITES").click();
    await dialog.getByRole("button", { name: /Save appearance/ }).click();
    assert.match(await page.locator(".appearance").innerText(), /Reload before saving/);
    assert.ok(await button("Save appearance · WRITES").isDisabled());
    await button("Reload appearance").click();
    assert.equal(await theme.inputValue(), "dark");
    await button("Preferences").click();
    assert.equal(await page.evaluate(() => destination), "/work/settings/preferences");
    await page.locator(".appearance-vault").getByRole("button", { name: "Browse…" }).click();
    await page.evaluate(() => pick.done("sample/other"));
    assert.equal(await folder.inputValue(), "sample/other");
    await button("Save folder · WRITES").click();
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
    assert.equal(await page.evaluate(() => calls.filter(c => c.method === "POST").length), 1);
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
    await page.getByLabel("Density").selectOption("touch");
    await bounds(page);
    await page.getByRole("button", { name: /Save appearance/ }).click();
    await bounds(page);
    await page.keyboard.press("Control+Shift+F12");
    assert.equal(await page.getByRole("dialog").count(), 0);
    assert.equal(await page.evaluate(() => calls.length), 1);
    await page.evaluate(async () => {
      snapshot.state.density = "touch";
      await reopen();
    });
    await bounds(page);
    assert.ok(await page.getByLabel("Density").evaluate(el => el.getBoundingClientRect().height >= 44));
    await page.evaluate(async () => {
      options.fetch = async () => ({ ok: false, status: 403 });
      storage.getItem = () => { throw Error(); };
      await reopen();
    });
    assert.match(await page.locator(".appearance").innerText(), /Access denied/);
    assert.match(await page.locator(".appearance").innerText(), /Using Ace Purple/);
    assert.ok(await page.getByLabel("Theme", { exact: true }).isDisabled());
  });
  if (process.env.APPEARANCE_PROOF !== "check") {
    fs.writeFileSync(process.env.APPEARANCE_PROOF, proof, { flag: "wx" });
  }
});
