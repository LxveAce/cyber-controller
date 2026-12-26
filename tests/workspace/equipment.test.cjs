"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const root = "../../src/ui/web/workspace/";
const equipment = require(root + "pages/settings/equipment.js");
const manifest = require(root + "pages/settings/equipment.json");
const catalog = require(root + "kit/routes.json");
const tokens = require(root + "kit/tokens.json");
const startup = require(root + "kit/startup.json");
const registry = require(root + "kit/registry.js");
const routes = require(root + "kit/routes.js");

const legacy = { configured: true, full_stack: false, firmwares: ["bruce", "retired", "bruce"],
  hardware: ["esp32", "gps"] };

test("older loadouts keep all tools and custom selections keep their tool subset", () => {
  const prior = equipment.loadout(legacy);
  assert.deepEqual(prior.firmwares, ["bruce"]);
  assert.deepEqual(prior.hardware, ["esp32", "gps"]);
  assert.equal(prior.tools.length, 13);
  assert.deepEqual(equipment.loadout({ ...legacy, tools: ["map"] }).tools, ["map"]);
  for (const tools of [null, [], ["map", "obsolete"], ["map", "map"]]) {
    assert.deepEqual(equipment.loadout({ ...legacy, tools }), prior);
  }
  assert.deepEqual(equipment.loadout(null).hardware, ["esp32"]);
  assert.deepEqual(equipment.loadout({ hardware: "gps" }).hardware, []);
  const all = equipment.loadout({ full_stack: true });
  assert.equal(all.firmwares.length, 9);
  assert.equal(all.hardware.length, 7);
  assert.deepEqual(all.tools, prior.tools);
});

test("the vault folder goes back to the one the app names, wherever its data lies", () => {
  const usual = "/drive/data/firmware_vault";
  assert.deepEqual(equipment.defaults({ serial: { default_baud: 9600 }, flash: { flash_baud: 9600 },
    vault: { dir: "/sample/archive", default_dir: usual } }),
  { serial: { default_baud: 115200 }, flash: { flash_baud: null }, vault: { dir: usual } });
});

test("Preferences owns Equipment and the registry limits access to private settings", () => {
  const address = "/work/settings/preferences?pane=equipment";
  assert.throws(() => routes.createRouter(catalog).resolve(address), routes.LocationError);
  const router = routes.createRouter(catalog, {
    authorize: (slug, refs) => slug === "preferences" && refs.pane === "equipment" &&
      Object.keys(refs).length === 1
  });
  const route = router.resolve(address);
  assert.equal(route.slug, manifest.page);
  assert.equal(route.refs.pane, manifest.slug);
  const commands = registry.createRegistry({ version: 1, revision: "test", disabled: {},
    commands: manifest.commands }, equipment.catalog);
  const access = { role: "operator", host: "browser", context: "document", capabilities: { local: false } };
  for (const command of commands.commands) {
    assert.equal(command.page, "preferences");
    assert.equal(command.handler, command.id);
    assert.equal(command.shortcut, null);
    assert.ok(commands.reason(command.id, { ...access, role: "viewer" }));
    if (command.confirmation === "required") assert.match(command.menuPath.at(-1), /WRITES|ERASES/);
  }
  assert.ok(commands.reason("equipment.browse", access));
  assert.ok(commands.reason("equipment.token", access));
  assert.equal(commands.reason("equipment.save", access), null);
});

function shell() {
  const read = file => fs.readFileSync(path.resolve(__dirname, root, file), "utf8");
  const files = ["kit/frame", "kit/tokens", "kit/persistence", "kit/startup", "pages/settings/equipment"];
  const styles = files.map(file => "<style>" + read(file + ".css") + "</style>");
  const scripts = ["kit/routes", "kit/registry", ...files].map(file =>
    "<script>" + read(file + ".js") + "</script>");
  const data = JSON.stringify({ catalog, tokens, manifest, startup, legacy });
  const html = read("shell.html").replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => [...styles, ...scripts, "<script>window.sample=" + data + "</script></body>"].join(""));
  return { html, fixtures: {}, async mount() {
    const { catalog, tokens, manifest, startup, legacy } = sample;
    const initial = { documentId: "preferences", revision: 1, page: "Preferences",
      session: "Offline sample", breadcrumb: "Settings / Preferences / Equipment", connected: true,
      devices: [{ id: "sample", label: "Sample board", connected: true, hardware: "esp32" }] };
    const frame = WorkspaceFrame.mount(document, { initial });
    document.querySelector(".stage").replaceChildren(CCWorkspaceTokens.symbol("settings"), "Settings",
      document.getElementById("device-count"));
    const router = WorkspaceRoutes.createRouter(catalog);
    const commands = CCCommandRegistry.createRegistry({ version: 1, revision: "test", disabled: {},
      commands: [...manifest.commands, ...startup.commands] }, CCEquipment.catalog);
    window.calls = [];
    window.saved = { serial: { default_baud: 74880 }, flash: { flash_baud: null },
      interface: { loadout: legacy, mode: "simple" },
      vault: { dir: "/sample/archive", default_dir: "/sample/data/firmware_vault" },
      uploads: { wigle_token_set: true } };
    window.workspaceState = { version: 1, revision: 2, tasks: [], outdated: false,
      state: { mode: "Pro", page: "preferences", sessionRef: null, selection: {}, layouts: {},
        theme: "dark", density: "compact", filterRefs: [], history: ["saved"] } };
    window.options = { ...initial, catalog, tokens, router, registry: commands, role: "operator",
      host: "webview", capabilities: { local: true, picker: true }, csrf: "sample",
      width: innerWidth, height: innerHeight, stopAll: frame.requestStop,
      pickFolder(kind, draft, done) { window.picker = { kind, draft, done }; },
      async fetch(url, init) {
        const body = init.body && JSON.parse(init.body);
        calls.push({ url, body, csrf: init.headers?.["X-CSRF-Token"] });
        if (url === "/api/work/state") {
          if (body) workspaceState = { ...workspaceState, state: body.state, revision: body.revision + 1 };
          return Response.json(workspaceState);
        }
        if (url === "/api/first-run") return Response.json({ due: false });
        if (url !== "/api/settings") throw Error("Unexpected endpoint");
        if (window.hold) {
          window.hold = false;
          return new Promise(resolve => { window.release = resolve; });
        }
        if (window.rejectSave && body) return Response.json({ ok: false }, { status: 400 });
        if (body) Object.assign(saved, body, { vault: { ...saved.vault, ...body.vault } });
        return Response.json({ ok: true, settings: saved, run_only: !!window.runOnly });
      }
    };
    window.view = await router.mountPage("equipment", CCEquipment, document.getElementById("document"), options);
    await view.ready;
  } };
}

async function bounds(page) {
  const overflow = await page.evaluate(() =>
    [document.documentElement, document.querySelector("main"), ...document.querySelectorAll(".equipment, .equipment *")]
      .filter(el => el.clientWidth && !el.matches("input,option,select") && el.scrollWidth > el.clientWidth + 1)
      .map(el => el.className || el.tagName));
  assert.deepEqual(overflow, []);
  const stop = await page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all").boundingBox();
  assert.ok(stop && stop.x >= 0 && stop.y >= 0 && stop.x + stop.width <= page.viewportSize().width);
}

if (process.env.EQUIPMENT_PROOF) test("offline shell handles keyboard edits, replacement devices and stale results", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  await withOfflinePage(browser, { viewport: { width: 1280, height: 800 } }, shell(), async page => {
    const pane = page.locator(".equipment");
    const button = name => pane.getByRole("button", { name, exact: true });
    const field = name => pane.getByLabel(name, { exact: true });
    const dialog = page.locator("dialog[open]");
    const confirm = () => dialog.getByRole("button", { name: /WRITES|ERASES/ }).click();
    const save = () => button("Save Settings · WRITES").click();
    const focused = () => page.evaluate(() => document.activeElement.textContent);
    const choose = button("Choose your loadout");
    const baud = field("Default Baud Rate");
    assert.equal(await baud.inputValue(), "74880");
    assert.equal(await field("Flash Baud Rate").inputValue(), "auto");
    assert.equal(await pane.getByText(/simple|pro mode/i).count(), 0);
    await bounds(page);
    await choose.focus();
    await page.keyboard.press("Enter");
    assert.equal(await dialog.getByRole("checkbox").count(), 16);
    assert.ok(await field("Bruce").isChecked());
    assert.ok(await field("GPS module (wardriving)").isChecked());
    await field("BW16 / RTL8720DN").focus();
    await page.keyboard.press("Tab");
    await page.keyboard.press("Tab");
    assert.ok(await field("Raspberry Pi").evaluate(el => el.matches(":focus-visible")));
    await page.keyboard.press("Space");
    await bounds(page);
    await page.screenshot({ path: process.env.EQUIPMENT_PROOF });
    await page.keyboard.press("Escape");
    assert.equal(await focused(), "Choose your loadout");
    await choose.click();
    assert.equal(await field("Raspberry Pi").isChecked(), false);
    await field("Raspberry Pi").check();
    await button("Apply selection").click();
    await save();
    assert.equal(await focused(), "Cancel");
    await page.keyboard.press("Escape");
    assert.equal(await focused(), "Save Settings · WRITES");
    await save();
    await confirm();
    await page.evaluate(() => view.ready);
    const write = await page.evaluate(() => calls.find(call => call.body));
    assert.equal(write.csrf, "sample");
    assert.deepEqual(write.body, { interface: { loadout: { ...equipment.loadout(legacy),
      hardware: ["esp32", "raspberry_pi", "gps"] } } });
    assert.equal(await dialog.getAttribute("aria-label"), "Settings");
    await page.keyboard.press("Escape");
    await button("Browse...").click();
    await page.evaluate(() => picker.done("/sample/new"));
    assert.equal(await field("Vault Directory").inputValue(), "/sample/new");
    await save();
    await page.evaluate(async () => {
      view.update({ documentId: "preferences", revision: 2, devices: [] });
      await view.ready;
    });
    assert.equal(await dialog.count(), 0);
    assert.match(await pane.innerText(), /No device/);
    assert.equal(await field("Vault Directory").inputValue(), "/sample/archive");
    assert.equal(await page.evaluate(() => calls.filter(c => c.body).length), 1);
    await page.setViewportSize({ width: 390, height: 720 });
    await bounds(page);
    await choose.click();
    await bounds(page);
    await button("Full Stack (everything)").click();
    await button("Reset to Defaults · ERASES").click();
    await confirm();
    assert.equal(await baud.inputValue(), "115200");
    assert.equal(await field("Vault Directory").inputValue(), "/sample/data/firmware_vault");
    assert.equal(await page.evaluate(() => calls.filter(c => c.body).length), 1);
    await page.evaluate(() => { window.rejectSave = true; });
    await save();
    await confirm();
    await page.evaluate(() => view.ready);
    assert.match(await dialog.innerText(), /Error/);
    await page.keyboard.press("Escape");
    await page.evaluate(() => { window.rejectSave = false; window.runOnly = true; });
    await save();
    await confirm();
    await page.evaluate(() => view.ready);
    assert.match(await dialog.innerText(), /session only/);
    await page.keyboard.press("Escape");
    await field("Touch mode").selectOption("on");
    await button("Save touch mode · WRITES").click();
    await confirm();
    await page.evaluate(() => view.ready);
    assert.deepEqual(await page.evaluate(() => [workspaceState.state.density, workspaceState.state.history,
      Object.hasOwn(workspaceState.state, "mode")]), ["touch", ["saved"], false]);
    await bounds(page);
    await page.evaluate(async () => {
      const { vault } = saved;
      saved.vault = { dir: vault.dir };
      view.update({ documentId: "preferences", revision: 3 });
      await view.ready;
      saved.vault = vault;
    });
    assert.match(await pane.innerText(), /Equipment unavailable/);
    await page.evaluate(async () => {
      window.hold = true;
      view.update({ documentId: "preferences", revision: 4 });
      view.update({ documentId: "preferences", revision: 5, role: "viewer" });
      release(Response.json({ ok: true, settings: saved }));
      await view.ready;
    });
    assert.equal(await pane.locator("input").count(), 0);
    assert.doesNotMatch(await pane.innerText(), /archive|sample\/new/);
    assert.match(await pane.innerText(), /operator/i);
    await page.evaluate(() => view.update({ documentId: "preferences", revision: 6,
      first_run_due: true, first_run_text: "Authorized use only. Sample notice." }));
    await page.keyboard.press("Escape");
    assert.match(await dialog.innerText(), /Sample notice/);
    assert.equal(await dialog.getByRole("button", { name: /I Understand/ }).count(), 1);
    await page.evaluate(() => view.destroy());
    assert.equal(await dialog.count(), 0);
  });
});
