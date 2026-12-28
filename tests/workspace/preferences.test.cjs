"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { withOfflinePage } = require("./headless.cjs");
const preferences = require("../../src/ui/web/workspace/pages/settings/preferences.js");
const manifest = require("../../src/ui/web/workspace/pages/settings/preferences.json");
const routes = require("../../src/ui/web/workspace/kit/routes.json");

const settings = {
  serial: { default_port: "sample-A", default_baud: 115200 },
  flash: { flash_baud: null },
  interface: { theme: "dark", mode: "simple", loadout: {
    configured: true, full_stack: false, tools: ["drive", "map"], hardware: ["gps"], firmwares: []
  } },
  uploads: { wigle_token_set: true },
  vault: { dir: "sample/archive" }, updates: { enabled: true }
};

test("the standalone form leaves Reset to the reviewed workspace panel", () => {
  const stage = routes.stages.find(group => group.id === "settings");
  assert.equal(stage.pages.find(page => page.slug === manifest.slug).label, "Preferences");
  assert.deepEqual(preferences.createRegistry(manifest).commands, []);
});

test("the Reset panel checks the operator, host and local access", () => {
  const declared = require("./declared_items.json");
  const commands = declared.commands.filter(item => item.id === "preferences.reset");
  const registry = require("../../src/ui/web/workspace/kit/registry.js").createRegistry(
    {version: 1, commands, revision: declared.revision, disabled: {}},
    {pages: ["preferences"], contexts: ["document"], roles: ["operator", "viewer"],
      capabilities: ["madeHere", "localOnly"], handlers: ["preferences.reset"]});
  const here = { role: "operator", host: "browser", context: "document",
    capabilities: { localOnly: true, madeHere: true, picker: true } };
  for (const command of registry.commands) {
    assert.equal(command.handler, command.id);
    assert.ok(registry.reason(command.id, { ...here, role: "guest" }));
    assert.ok(registry.reason(command.id, { ...here, host: "unknown" }));
  }
  for (const host of ["browser", "webview", "qtwebengine"]) {
    const current = { ...here, host };
    assert.equal(registry.reason("preferences.reset", current), null);
    assert.ok(registry.reason("preferences.reset", { ...current, role: "viewer" }));
    assert.ok(!declared.commands.some(command => ["preferences.save", "preferences.discard"].includes(command.id)));
    for (const key of ["localOnly", "madeHere"]) {
      const capabilities = { ...here.capabilities, [key]: false };
      assert.ok(registry.reason("preferences.reset", { ...current, capabilities }));
    }
    assert.ok(!declared.commands.some(command => command.id === "preferences.browse"));
  }
  const reset = registry.commands.find(command => command.id === "preferences.reset");
  assert.ok(reset.dangerClass.includes("ERASES"));
  assert.equal(reset.confirmation, "required");
});

test("Preferences accepts only settings reads and rejects unexpected resets", () => {
  const reply = { ok: true, settings };
  const reset = { ...reply, reset: true, removed: ["serial.default_port"], removed_more: 0 };
  assert.ok(preferences.validReply(reply));
  for (const bad of [null, reset, { ...reply, reset: true, removed: [], removed_more: 0 },
    { ...reset, removed_more: -1 }, { ...reset, removed: Array(65).fill("x") },
    { ...reply, settings: null }, { ...reply, run_only: "false" }, { ...reply, settings: [] }]) {
    assert.equal(preferences.validReply(bad), false);
  }
});

function shell() {
  const read = file => fs.readFileSync(path.join(__dirname, "../../src/ui/web/workspace", file), "utf8");
  const parts = ["kit/frame", "kit/tokens", "pages/settings/preferences"];
  const scripts = ["kit/routes", "kit/frame", "kit/registry", "kit/window", "pages/settings/preferences"];
  const html = read("shell.html")
    .replace(/{% if standalone %}.*?{% endif %}/, "")
    .replace("{{ frame | tojson }}", read("kit/frame.json"))
    .replace("</body>", () => parts.map(p => "<style>" + read(p + ".css") + "</style>").join("") +
      scripts.map(p => "<script>" + read(p + ".js") + "</script>").join("") +
      "<script>window.sample = " + JSON.stringify({ settings, routes, manifest }) + "</script></body>");
  return { html, fixtures: {}, async mount() {
    const initial = { documentId: "choices", revision: 1, page: "Preferences",
      breadcrumb: "Settings / Preferences", session: "Sample session", connected: false };
    const frame = WorkspaceFrame.mount(document, { initial });
    window.testFrame = frame;
    document.querySelector(".stage").firstChild.textContent = "Settings ";
    const values = new Map();
    window.calls = [];
    window.options = {
      ...initial, registry: CCPreferences.createRegistry(sample.manifest),
      host: "webview", role: "operator", capabilities: { madeHere: true, localOnly: true },
      csrf: "sample", stopAll: frame.requestStop, router: WorkspaceRoutes.createRouter(sample.routes),
      storage: { getItem: key => values.get(key), setItem: (key, value) => values.set(key, value) },
      async fetch(url, init) {
        const body = init.body && JSON.parse(init.body);
        calls.push({ url, method: init.method, csrf: init.headers?.["X-CSRF-Token"], body });
        if (url !== "/api/settings") throw Error("Unexpected endpoint");
        if (window.respond) return window.respond(body);
        return Response.json({ ok: true, settings: sample.settings });
      }
    };
    window.view = await options.router.mountPage("preferences", CCPreferences,
      document.getElementById("document"), options);
    await view.ready;
    if (calls.some(call => call.url !== "/api/settings")) throw Error("Unexpected Preferences read");
  } };
}

test("STOP ALL leaves room for the radio warning and a touch control at 512 by 384", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  for (const size of ["normal", "largest"]) {
    for (const dock of [false, true]) {
      await t.test(size + (dock ? " with dock" : " without dock"), async () => {
        await withOfflinePage(browser, { viewport: { width: 512, height: 384 } }, shell(), async page => {
          await page.locator("#pref-size").selectOption(size);
          await page.evaluate(async dock => {
            document.body.dataset.density = "touch";
            document.querySelector("#tools").innerHTML = "<button>Detach</button>";
            if (dock) document.querySelector("#dock").innerHTML = "<div><button>Alerts</button></div><button>Clear</button>";
            testFrame.update({ ...options, revision: 2, connected: true });
            const warn = () => {
              const at = Date.now() / 1000;
              const value = { still_running: [{ port: "demo", what: ["survey"] }] };
              testFrame.setStatus({ at, safety: { at, good_for: 30, value } });
            };
            if (dock) warn();
            await testFrame.requestStop();
            if (!dock) warn();
          }, dock);
          assert.match(await page.locator("#field-safety-root").innerText(), /demo/);
          assert.match(await page.locator("#stop-status").innerText(), /Latest request/);
          const clipped = await page.evaluate(() => {
            const doc = document.querySelector("#document");
            const row = document.querySelector("#pref-size");
            doc.scrollTop += row.getBoundingClientRect().top - doc.getBoundingClientRect().top
              - (doc.clientHeight - row.offsetHeight) / 2;
            return ["#stop-all", "#field-safety-root span", "#field-safety-root button",
              "#stop-status", "#hide-results", "#pref-size"].filter(selector => {
              const node = document.querySelector(selector);
              const box = node.getBoundingClientRect();
              return [box.top + 1, box.bottom - 1].some(y =>
                !node.contains(document.elementFromPoint(box.left + box.width / 2, y)));
            });
          });
          assert.deepEqual(clipped, []);
          await page.locator("#receipts").press("End");
          await page.waitForFunction(() => document.querySelector("#receipts").scrollTop > 0);
        });
      });
    }
  }
});

async function bounds(page) {
  const overflow = await page.evaluate(() => {
    const nodes = document.querySelectorAll("html, main, #document, .preferences, .preferences :not(input, option)");
    return [...nodes].filter(el => el.clientWidth && el.scrollWidth > el.clientWidth + 1)
      .map(el => el.className || el.tagName);
  });
  assert.deepEqual(overflow, []);
  const stop = page.locator("dialog[open] .emergency, body:not(:has(dialog[open])) #stop-all");
  assert.ok(await stop.evaluate(el => {
    const rect = el.getBoundingClientRect();
    return rect.width && rect.left >= 0 && rect.right <= innerWidth && rect.bottom <= innerHeight;
  }));
}

test("keyboard, review, access and stale replies in the offline shell", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const png = await withOfflinePage(browser, { viewport: { width: 1360, height: 900 } }, shell(), async page => {
    const root = page.locator(".preferences");
    const button = name => root.getByRole("button", { name }).first();
    const field = name => root.getByLabel(name, { exact: true });
    const dialog = root.getByRole("dialog");
    const focused = el => el.evaluate(node => node === document.activeElement);
    const posts = () => page.evaluate(() => calls.filter(call => call.method === "POST"));
    const press = key => page.keyboard.press(key);
    assert.equal(await root.getByRole("button", {name: /Reset/}).count(), 0);
    assert.ok(await root.evaluate(node => {
      const columns = node.querySelector(".pref-columns");
      return columns.children.length === 1 &&
        columns.lastElementChild.getBoundingClientRect().right === columns.getBoundingClientRect().right;
    }));
    await bounds(page);
    assert.equal(await button(/Save Settings|Discard Changes/).count(), 0);
    assert.equal(await root.getByRole("switch").count(), 0);
    for (const name of ["Default baud", "Flash baud", "WiGLE token", "Vault directory", "Terminal"]) {
      assert.equal(await field(name).count(), 0);
    }
    await page.locator("main").focus();
    await press("Tab");
    assert.ok(await page.evaluate(() => document.activeElement.matches(".preferences :focus-visible")));
    const proof = await page.screenshot();
    await field("Text size").selectOption("largest");
    await field("Touch-friendly controls").check();
    await page.setViewportSize({ width: 512, height: 384 });
    await bounds(page);
    const touch = field("Touch-friendly controls");
    await touch.focus();
    await press("Enter");
    assert.ok(await focused(touch));
    assert.ok(!await touch.isChecked());
    assert.doesNotMatch(await root.innerText(), /before saving|unsaved edits/i);
    await bounds(page);
    await press("Escape");
    await press("Enter");
    assert.ok(await touch.isChecked());
    await press("Control+Shift+F12");
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await posts(), []);
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.evaluate(() => view.update({ documentId: "choices", revision: 2 }));
    await page.evaluate(() => view.ready);
    assert.ok(await touch.isChecked());
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await posts(), []);
    await page.evaluate(async () => {
      window.respond = () => Response.json({ ok: true, reset: true, removed_more: 2,
        removed: ["serial.default_baud", "sample_import.folder"], settings: sample.settings });
      view.update({ documentId: "choices", revision: 3 });
      await view.ready;
    });
    assert.match(await root.innerText(), /Could not load settings/);
    assert.doesNotMatch(await root.innerText(), /sample_import|serial.default_baud/);
    assert.ok(await touch.isDisabled());
    assert.ok(await touch.isChecked());
    await page.evaluate(() => {
      window.respond = () => Response.json({}, { status: 409 });
    });
    await button(/Retry loading/).click();
    await root.getByText(/Settings changed elsewhere/).waitFor();
    assert.ok(await touch.isDisabled());
    await page.evaluate(() => {
      window.respond = () => Response.json({ ok: true, settings: sample.settings, run_only: true });
    });
    await button(/Reload saved settings/).click();
    await root.getByText(/until the app closes/).first().waitFor();
    assert.ok(await touch.isEnabled());
    assert.ok(await touch.isChecked());
    assert.deepEqual(await posts(), []);
    return proof;
  });
  await withOfflinePage(browser, { viewport: { width: 1024, height: 768 } }, shell(), async page => {
    await page.evaluate(async () => {
      window.respond = () => new Promise(resolve => { window.finish = resolve; });
      view.update({ documentId: "choices", revision: 2 });
      window.late = view.ready;
      await Promise.resolve();
      window.respond = null;
      view.update({ documentId: "choices", revision: 3 });
      await view.ready;
    });
    const touch = page.getByLabel("Touch-friendly controls", { exact: true });
    await touch.check();
    await page.evaluate(async () => {
      finish(Response.json({ ok: true, settings: sample.settings }));
      await late;
    });
    assert.ok(await touch.isChecked());
    const before = await page.evaluate(() => calls.length);
    await page.evaluate(async () => {
      view.update({ documentId: "choices", revision: 4, role: "viewer" });
      await view.ready;
    });
    assert.equal(await page.evaluate(() => calls.length), before);
    assert.doesNotMatch(await page.locator(".preferences").innerText(), /sample-A/);
    assert.equal(await page.getByLabel("WiGLE token").count(), 0);
    await page.evaluate(async () => {
      window.respond = () => Response.json({}, { status: 403 });
      view.update({ documentId: "choices", revision: 5, role: "operator" });
      await view.ready;
    });
    assert.match(await page.locator(".preferences").innerText(), /denied/i);
    await page.evaluate(() => view.destroy());
    assert.equal(await page.locator(".preferences").count(), 0);
  });
  if (process.env.PREFERENCES_PROOF) fs.writeFileSync(process.env.PREFERENCES_PROOF, png);
});

test("Preferences shows a recovery notice only when the settings reply supplies one", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  await withOfflinePage(browser, { viewport: { width: 390, height: 844 } }, shell(), async page => {
    const root = page.locator(".preferences");
    await page.evaluate(() => {
      window.respond = () => new Promise(resolve => { window.finish = resolve; });
      view.update({ documentId: "choices", revision: 2 });
    });
    await root.getByText("Loading settings…").waitFor();
    assert.doesNotMatch(await root.innerText(), /before saving/i);
    await page.evaluate(async () => {
      finish(Response.json({ ok: true, settings: sample.settings, recovery: { state: "defaults",
        message: "The damaged settings file was kept. Defaults are shown below for review before saving." } }));
      await view.ready;
    });
    assert.match(await root.innerText(), /The damaged settings file was kept\. The app loaded default settings\./);
    assert.doesNotMatch(await root.innerText(), /before saving/i);
    await page.evaluate(async () => {
      window.respond = null;
      view.update({ documentId: "choices", revision: 3 });
      await view.ready;
    });
    assert.doesNotMatch(await root.innerText(), /before saving|damaged (settings )?file/i);
  });
});
