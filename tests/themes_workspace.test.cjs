"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const { withOfflinePage, press } = require("./workspace/headless.cjs");
const { contrast } = require("./workspace/harness.cjs");
const themes = require("../src/ui/web/workspace/pages/settings/appearance/themes.js");
const appearance = "pages/settings/appearance";
const read = file => fs.readFileSync(path.join(__dirname, "../src/ui/web/workspace", file), "utf8");
const panel = JSON.parse(read(appearance + "/themes.json"));

test("the sibling manifest registers a single Appearance extension", () => {
  assert.deepEqual(panel, { version: 1, extends: "appearance", name: "themes", title: "Themes, tips and credits" });
  const registrations = [];
  const WorkspaceRoutes = { registerExtension: (...args) => registrations.push(args) };
  require("node:vm").runInNewContext(read(appearance + "/" + panel.name + ".js"), { WorkspaceRoutes });
  assert.equal(registrations.length, 1);
  const [slug, name, mount] = registrations[0];
  assert.deepEqual([slug, name], [panel.extends, panel.name]);
  assert.equal(typeof mount, "function");
});

test("only a recognised browser preference overrides the workspace theme", () => {
  for (const value of ["dark", "light", "workspace", null, "purple", "constructor", "Pro"]) {
    const storage = { getItem: () => value };
    assert.equal(themes.readChoice(storage), ["dark", "light"].includes(value) ? value : "workspace");
  }
  assert.equal(themes.readChoice({ getItem() { throw Error(); } }), null);
});

function fixture() {
  const commands = JSON.parse(read(appearance + ".json"));
  const data = { commands, catalog: JSON.parse(read("kit/routes.json")),
    tokens: JSON.parse(read("kit/tokens.json")) };
  data.catalog.modules = [{ slug: commands.slug, page: commands.slug,
    panels: [{ name: panel.name, title: panel.title }] }];
  const styles = ["kit/tokens", "kit/persistence", appearance];
  const scripts = ["kit/routes", "kit/tokens", "kit/registry", "kit/persistence", appearance,
    appearance + "/" + panel.name];
  return {
    html: '<!doctype html><html lang="en"><title>Cyber Controller</title>' +
      styles.map(name => "<style>" + read(name + ".css") + "</style>").join("") +
      '<body id="workspace" data-workspace><main></main>' +
      scripts.map(name => "<script>" + read(name + ".js") + "</script>").join("") +
      "<script>window.sample = " + JSON.stringify(data) + "</script></body></html>",
    fixtures: { routes: { "GET /api/work/state": { body: {
      version: 1, revision: 3, outdated: false, tasks: [],
      state: { sessionRef: null, page: "appearance", selection: {}, layouts: {}, filterRefs: [],
        history: [], theme: "light", density: "compact", depth: "Simple", mode: "Pro" }
    } } } },
    async mount(harness) {
      const { commands, catalog, tokens } = window.sample;
      const values = new Map([["cc.palette", "ocean"], ["cc.workspace", "legacy"]]);
      window.writes = [];
      const storage = {
        getItem: key => values.get(key),
        setItem(key, value) {
          if (window.blocked) throw Error();
          writes.push([key, value]);
          values.set(key, value);
        }
      };
      const context = { documentId: "display", revision: 1, role: "viewer", host: "browser",
        fetch: harness.fetch, catalog, tokens, storage, width: innerWidth, height: innerHeight,
        registry: CCAppearance.createRegistry(commands), router: WorkspaceRoutes.createRouter(catalog) };
      const root = document.querySelector("main");
      window.reopen = async () => {
        window.view?.destroy();
        window.view = await context.router.mountPage("appearance", CCAppearance, root, context);
        await view.ready;
      };
      await reopen();
    }
  };
}

const headless = process.env.THEMES_PROOF || process.env.THEMES_HEADLESS;
test("keyboard previews, persistence and offline help in all four colour modes",
  { skip: !headless && "Set THEMES_HEADLESS with Chrome and playwright-core" }, async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    let proof;
    let completed = 0;
    for (const forcedColors of ["none", "active"]) {
      for (const theme of ["dark", "light"]) {
        await t.test(theme + " with forced colours " + forcedColors, async () => {
          const options = { viewport: { width: 850, height: 640 }, deviceScaleFactor: 2,
            forcedColors, reducedMotion: "reduce", colorScheme: theme };
          await withOfflinePage(browser, options, fixture(), async (page, harness) => {
            const picker = page.getByRole("combobox", { name: "Browser theme", exact: true });
            const palettes = () => page.locator("[data-workspace]").evaluateAll(
              roots => roots.map(root => root.dataset.theme));
            const status = page.getByRole("region", { name: "Browser theme" }).getByRole("status");
            const preview = theme === "dark" ? "ArrowDown" : "End";
            assert.equal(await page.evaluate(() => navigator.onLine), false);
            assert.deepEqual(await palettes(), ["light", "light"]);
            assert.equal(await page.getByLabel("Density").inputValue(), "compact");
            assert.equal(await page.getByLabel("Color palette").inputValue(), "ocean");
            assert.equal(await page.getByRole("heading", { name: panel.title }).count(), 1);
            await page.locator("summary", { hasText: "Platform tips and credits" }).focus();
            await press(page, "Tab", "browser-theme");
            await page.keyboard.press(preview);
            assert.equal(await picker.inputValue(), theme);
            assert.deepEqual(await palettes(), [theme, theme]);
            assert.equal(/forced colours/i.test(await status.innerText()), forcedColors === "active");
            const sample = await picker.evaluate(el => {
              const style = getComputedStyle(el);
              const rgb = color => color.match(/\d+/g).slice(0, 3).map(Number);
              return { focus: rgb(style.outlineColor), text: rgb(style.color),
                canvas: rgb(style.backgroundColor), adjust: style.forcedColorAdjust,
                visible: el.matches(":focus-visible"), scale: devicePixelRatio };
            });
            assert.equal(sample.adjust, "auto");
            assert.equal(sample.visible, true);
            assert.equal(sample.scale, 2);
            assert.ok(contrast(sample.text, sample.canvas) >= 4.5);
            assert.ok(contrast(sample.focus, sample.canvas) >= 3);
            if (!proof) proof = await page.screenshot({ fullPage: true });
            await page.keyboard.press("Escape");
            assert.deepEqual(await palettes(), ["light", "light"]);
            assert.equal(await picker.inputValue(), "workspace");
            await page.keyboard.press(preview);
            await page.keyboard.press("Tab");
            await page.keyboard.press("Tab");
            await page.keyboard.press("Enter");
            assert.equal(await picker.inputValue(), "workspace");
            assert.equal(await page.evaluate(() => writes.length), 0);
            await page.keyboard.press(preview);
            await page.keyboard.press("Tab");
            await page.keyboard.press("Enter");
            assert.deepEqual(await page.evaluate(() => writes), [["cc.appearance.theme", theme]]);
            await page.evaluate(() => reopen());
            assert.equal(await picker.inputValue(), theme);
            assert.deepEqual(await palettes(), [theme, theme]);
            await page.getByRole("button", { name: "Reload appearance" }).evaluate(button =>
              new Promise(resolve => {
                const observer = new MutationObserver(() => {
                  if (!button.disabled) {
                    observer.disconnect();
                    resolve();
                  }
                });
                observer.observe(button, { attributes: true, attributeFilter: ["disabled"] });
                button.click();
              }));
            assert.equal(await page.locator(".ws-persistence").innerText(), "Workspace loaded.");
            assert.equal(await page.getByLabel("Density").isEnabled(), true);
            assert.deepEqual(await palettes(), [theme, theme]);
            const tips = page.locator("#theme-tip");
            await page.getByLabel("Density").focus();
            assert.match(await tips.innerText(), /touch/i);
            await picker.focus();
            assert.match(await tips.innerText(), /arrow/i);
            await page.locator("summary", { hasText: "Workspace credits" }).focus();
            await page.keyboard.press("Enter");
            assert.match(await page.locator("details[open]").innerText(), /Flask.*Pallets/);
            await page.setViewportSize({ width: 360, height: 520 });
            await page.addStyleTag({ content: ".appearance { --ws-control-size: calc(2 * var(--ws-body-size)) }" });
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth), true);
            await picker.focus();
            const other = theme === "dark" ? "light" : "dark";
            await press(page, theme === "dark" ? "ArrowDown" : "ArrowUp", "browser-theme");
            assert.deepEqual(await palettes(), [other, other]);
            assert.ok(await picker.evaluate(el =>
              parseFloat(getComputedStyle(el).fontSize) >= 26 && el.scrollWidth <= el.clientWidth));
            await press(page, "Escape", "browser-theme");
            assert.deepEqual(await palettes(), [theme, theme]);
            assert.equal(await page.evaluate(() => view.update({ documentId: "display", revision: 1 })), false);
            assert.equal(await page.evaluate(() => view.update({ documentId: "display", revision: 2 })), true);
            await page.evaluate(() => view.ready);
            assert.deepEqual(await palettes(), [theme, theme]);
            await page.getByLabel("Density").focus();
            assert.match(await tips.innerText(), /touch/i);
            await page.evaluate(() => { window.blocked = true; });
            await picker.selectOption(other);
            await page.getByRole("button", { name: "Save in this browser" }).click();
            assert.match(await status.innerText(), /could not save/i);
            assert.deepEqual(await palettes(), [theme, theme]);
            await picker.selectOption(other);
            await page.evaluate(() => view.destroy());
            assert.deepEqual(await palettes(), [theme]);
            assert.equal(await picker.count(), 0);
            assert.equal(await page.locator("main").innerText(), "");
            assert.deepEqual(await harness.evaluate(h => h.calls.map(c => c.key)),
              Array(4).fill("GET /api/work/state"));
          });
          completed++;
        });
      }
    }
    if (process.env.THEMES_PROOF && completed === 4) {
      fs.writeFileSync(process.env.THEMES_PROOF, proof, { flag: "wx" });
    }
  });
