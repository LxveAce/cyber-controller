"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const manifest = name => JSON.parse(read("kit/" + name + ".json"));
const {createRegistry} = require(path.join(workspace, "kit/registry.js"));
const routes = manifest("routes");
const detach = manifest("detach");
const commands = [...manifest("documents").commands, ...detach.commands, manifest("frame").commands[0]];
const snapshot = {version: 1, revision: "sample", commands, disabled: {}};
const catalog = {pages: ["inventory", "broadcast"], roles: ["viewer", "operator"],
  handlers: commands.map(item => item.handler), contexts: [], capabilities: ["detach"]};

test("the kit shares the document command and owns only Re-dock", () => {
  assert.ok(routes.kit.includes(detach.slug));
  assert.equal(detach.version, routes.version);
  assert.deepEqual(detach.commands.map(item => item.id), ["redock"]);
  const registry = createRegistry(snapshot, catalog);
  for (const host of ["browser", "webview", "qtwebengine"]) {
    for (const role of catalog.roles) {
      const access = {role, host, capabilities: {detach: true}};
      for (const id of ["detach", "redock"]) {
        const action = registry.commands.find(item => item.id === id);
        assert.deepEqual(action.menuPath, ["View", action.label]);
        assert.deepEqual(action.dangerClass, ["READ"]);
        assert.equal(registry.reason(id, access), null);
        assert.ok(registry.reason(id, {...access, role: "unknown"}));
      }
      assert.match(registry.reason("detach", {...access, capabilities: {}}), /second window/);
    }
  }
});

test("the server can disable Detach even on a host with popup support", () => {
  const registry = createRegistry({...snapshot, disabled: {detach: "Unavailable"}}, catalog);
  assert.equal(registry.reason("detach", {
    role: "operator", host: "browser", capabilities: {detach: true}
  }), "Unavailable");
});

test("offline windows preserve edits, stop receipts, keyboard focus and tab identity", async t => {
  const {chromium} = require("playwright-core");
  const {withOfflinePage} = require("./headless.cjs");
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const html = read("shell.html").replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("{% if standalone %} data-standalone{% endif %}", " data-workspace");
  let proof;
  for (const narrow of [false, true]) {
    const viewport = narrow ? {width: 320, height: 384} : {width: 640, height: 360};
    const options = {viewport, reducedMotion: "reduce", deviceScaleFactor: narrow ? 2 : 1};
    await withOfflinePage(browser, options, {html, fixtures: {}, mount() {}}, async page => {
      const errors = [];
      page.context().on("page", child => child.on("pageerror", e => errors.push(e.message)));
      for (const name of ["tokens", "frame", "documents", "detach"]) {
        await page.addStyleTag({content: read("kit/" + name + ".css")});
      }
      for (const name of ["tokens", "frame", "documents", "registry", "theme", "routes", "detach"]) {
        await page.addScriptTag({content: read("kit/" + name + ".js")});
      }
      await page.evaluate(({routes, snapshot, catalog, narrow}) => {
        const host = document.getElementById("document");
        const strip = document.createElement("div");
        host.before(strip);
        window.presses = 0;
        window.events = [];
        const initial = {documentId: "first", revision: 1, host: "browser", role: "viewer",
          connected: true, devices: [], capabilities: {detach: true},
          state: {theme: narrow ? "light" : "dark", density: narrow ? "touch" : "default"},
          registry: CCCommandRegistry.createRegistry(snapshot, catalog, {serverChecks: true})};
        initial.appearance = CCTheme.create(document, initial.state);
        WorkspaceFrame.mount(document, {initial, invoke() {}, fetch: async url => {
          if (url !== "/api/broadcast/intent") throw Error("Unexpected request");
          window.presses++;
          return {status: 200, json: async () => ({})};
        }});
        const router = WorkspaceRoutes.createRouter(routes, {available: ["inventory", "packets"],
          authorize: () => true});
        window.tabs = CCDocuments.mount(strip, {
          ...initial, manifest: routes, router,
          host: {location: {href: "https://workspace.invalid/"}, addEventListener() {},
            removeEventListener() {}, history: {replaceState() {}, pushState() {}}},
          emit() { if (window.view) window.refresh(); }
        });
        tabs.navigate("/work/analyze/packets?file=04");
        const {documentIds} = tabs.snapshot();
        for (const [index, id] of documentIds.entries()) {
          const panel = document.createElement("section");
          panel.dataset.documentId = id;
          const title = document.createElement("h2");
          title.textContent = index ? "Recording 04" : "Inventory";
          const filter = document.createElement("input");
          filter.setAttribute("aria-label", "Filter");
          filter.value = index ? "channel == 6" : "";
          const label = document.createElement("label");
          label.append("Filter ", filter);
          const table = document.createElement("table");
          for (const row of [["Time", "Channel", "Signal"], ["09:10:04", "6", "−52 dBm"],
            ["09:10:08", "6", "−61 dBm"], ["09:10:12", "6", "Unknown"]]) {
            const tr = table.insertRow();
            for (const value of row) {
              const cell = document.createElement(tr.rowIndex ? "td" : "th");
              cell.textContent = value;
              tr.append(cell);
            }
          }
          panel.append(title, label, table);
          host.append(panel);
        }
        window.original = host.lastElementChild;
        window.current = {...initial, ...tabs.snapshot(), emit: event => events.push(event)};
        window.view = WorkspaceRoutes.mountComponent(CCDetach, host, current);
        window.refresh = (changes = {}) => {
          current = {...current, ...tabs.snapshot(), revision: current.revision + 1, ...changes};
          return view.update(current);
        };
      }, {routes, snapshot, catalog, narrow});
      const trigger = page.getByRole("button", {name: "Detach", exact: true});
      await page.evaluate(() => {
        window.realOpen = window.open;
        window.open = () => null;
      });
      await trigger.focus();
      await page.keyboard.press("Enter");
      assert.match(await page.locator(".ws-detach-status").innerText(), /blocked/i);
      assert.equal(await page.evaluate(() => original.isConnected && original.ownerDocument === document), true);
      assert.equal(page.context().pages().length, 1);
      await page.evaluate(() => {
        window.open = realOpen;
        refresh({capabilities: {detach: false}});
      });
      assert.ok(await trigger.isDisabled());
      await page.evaluate(() => refresh({capabilities: {detach: true}}));
      assert.equal(await page.evaluate(() => view.invoke({id: "detach", registryRevision: "sample",
        documentId: current.documentId, revision: current.revision - 1, request: {}})), false);

      async function open(action) {
        const [child] = await Promise.all([page.waitForEvent("popup", {timeout: 5000}), action()]);
        await child.setViewportSize(viewport);
        return child;
      }
      const selected = page.locator('.ws-documents [aria-selected="true"]');
      const child = await open(() => selected.dblclick());
      const originalTheme = narrow ? "light" : "dark";
      assert.equal(await child.locator("body").getAttribute("data-theme"), originalTheme);
      await page.evaluate(() => current.appearance.preview(current.state.theme === "light" ? "dark" : "light"));
      assert.notEqual(await child.locator("body").getAttribute("data-theme"), originalTheme);
      await page.evaluate(() => current.appearance.preview(null));
      assert.equal(await child.locator("body").getAttribute("data-theme"), originalTheme);
      assert.equal(await child.title(), "Cyber Controller – Packets · file 04");
      const stop = child.getByRole("button", {name: "STOP ALL"});
      const back = child.getByRole("button", {name: "Re-dock"});
      assert.ok(await stop.evaluate(node => node === document.activeElement));
      await child.keyboard.press("Tab");
      assert.ok(await back.evaluate(node => node.matches(":focus-visible")));
      await child.keyboard.press("Shift+Tab");
      assert.ok(await stop.evaluate(node => node.matches(":focus-visible")));
      assert.ok(await child.evaluate(() => document.documentElement.scrollWidth <= innerWidth &&
        document.documentElement.scrollHeight <= innerHeight &&
        [...document.querySelectorAll('[role="toolbar"] button')].every(node => {
          const rect = node.getBoundingClientRect();
          return rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight;
        })));
      if (!narrow) proof = await child.screenshot();
      const field = child.getByRole("textbox", {name: "Filter"});
      await field.fill("changed");
      await child.keyboard.press("Control+Shift+F12");
      await stop.click();
      assert.equal(await page.evaluate(() => window.presses), 2);
      assert.equal(await child.locator(".ws-detach-receipt").textContent(),
        await page.locator("#stop-status").textContent());
      await trigger.click();
      assert.equal(page.context().pages().length, 2);
      await page.getByRole("tab", {name: "Inventory"}).focus();
      await page.keyboard.press("Home");
      await page.keyboard.press("Shift+F10");
      const pop = page.getByRole("menuitem", {name: "Pop out"});
      assert.ok(await pop.evaluate(node => node === document.activeElement));
      const second = await open(() => page.keyboard.press("Enter"));
      assert.equal(await second.title(), "Cyber Controller – Inventory");
      await child.bringToFront();
      await back.focus();
      const closed = child.waitForEvent("close", {timeout: 5000});
      // Enter closes this window on keydown, before Playwright can deliver keyup.
      await child.keyboard.press("Enter").catch(error => {
        assert.match(error.message, /has been closed/);
      });
      await closed;
      assert.ok(await page.evaluate(() => original.parentElement.id === "document" &&
        original.querySelector("input").value === "changed"));
      assert.ok(await selected.evaluate(node => node === document.activeElement));
      await second.close({runBeforeUnload: true});
      await page.locator("#document > section").nth(1).waitFor({state: "attached"});
      assert.deepEqual(await page.evaluate(() => events.map(event => event.type)),
        ["blocked", "detached", "detached", "redocked", "redocked"]);
      assert.equal(await page.evaluate(() => window.presses), 2);
      assert.equal(await page.evaluate(() => view.update(current)), false);
      await page.evaluate(() => view.destroy());
      assert.equal(await trigger.count(), 0);
      assert.deepEqual(errors, []);
    });
  }
  if (process.env.DETACH_PROOF) fs.writeFileSync(process.env.DETACH_PROOF, proof, {flag: "wx"});
});
