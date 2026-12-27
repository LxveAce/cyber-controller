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
  safety: { confirm_dangerous: true, suppress_all_warnings: false,
    connect_on_arrival: false, identify_on_connect: false },
  security: { secure_container: false }, uploads: { wigle_token_set: true },
  vault: { dir: "sample/archive" }, updates: { enabled: true }
};

test("Preferences uses the Settings route and checks the operator, host and local access", () => {
  const stage = routes.stages.find(group => group.id === "settings");
  assert.equal(stage.pages.find(page => page.slug === manifest.slug).label, "Preferences");
  const registry = preferences.createRegistry(manifest);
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
    assert.ok(registry.reason("preferences.save", { ...current, role: "viewer" }));
    for (const key of ["localOnly", "madeHere"]) {
      const capabilities = { ...here.capabilities, [key]: false };
      assert.ok(registry.reason("preferences.reset", { ...current, capabilities }));
    }
    assert.equal(!!registry.reason("preferences.browse", current), host === "browser");
  }
  const reset = registry.commands.find(command => command.id === "preferences.reset");
  assert.ok(reset.dangerClass.includes("ERASES"));
  assert.equal(reset.confirmation, "required");
});

test("partial replies, unconfirmed resets and invalid removal counts cannot replace a draft", () => {
  const reply = { ok: true, settings };
  const reset = { ...reply, reset: true, removed: ["serial.default_port"], removed_more: 0 };
  assert.ok(preferences.validReply(reply, false));
  assert.ok(preferences.validReply(reset, true));
  assert.equal(preferences.validReply(reply, true), false);
  for (const bad of [null, { ...reset, removed_more: -1 }, { ...reset, removed: Array(65).fill("x") },
    { ...reset, settings: { ...settings, security: {} } }, { ...reset, run_only: "false" },
    { ...reset, settings: { ...settings, interface: { theme: "dark", loadout: {} } } }]) {
    assert.equal(preferences.validReply(bad, true), false);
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
      pickFolder(kind, draft, done) { window.finishPick = done; },
      async fetch(url, init) {
        const body = init.body && JSON.parse(init.body);
        calls.push({ url, method: init.method, csrf: init.headers?.["X-CSRF-Token"], body });
        if (url === "/api/devices?ports=live") {
          return Response.json([{ port: "sample-A" }, { port: "sample-B" }]);
        }
        if (url !== "/api/settings") throw Error("Unexpected endpoint");
        if (window.respond) return window.respond(body);
        return Response.json({ ok: true, settings: sample.settings });
      }
    };
    window.view = await options.router.mountPage("preferences", CCPreferences,
      document.getElementById("document"), options);
    await view.ready;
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
    const reset = button(/^Reset to Defaults/);
    const save = button(/^Save Settings/);
    const baud = field("Default baud");
    const token = field("WiGLE token");
    await bounds(page);
    assert.ok(await root.evaluate(node => {
      const columns = node.querySelector(".pref-columns");
      return columns.children[1].getBoundingClientRect().right === columns.getBoundingClientRect().right;
    }));
    assert.equal(await token.inputValue(), "");
    assert.equal(await baud.inputValue(), "115200");
    await page.locator("main").focus();
    await press("Tab");
    assert.ok(await page.evaluate(() => document.activeElement.matches(".preferences :focus-visible")));
    const proof = await page.screenshot();
    const arrival = field("Connect boards when they arrive");
    await arrival.focus();
    await press("Enter");
    assert.ok(await arrival.isChecked());
    await press("Space");
    assert.ok(!await arrival.isChecked());
    await field("Vault directory").focus();
    await press("ArrowDown");
    assert.ok(await focused(button(/Browse/)));
    await press("Enter");
    await field("Vault directory").fill("sample/new");
    await page.evaluate(() => finishPick("sample/late"));
    assert.equal(await field("Vault directory").inputValue(), "sample/new");
    await button(/Restore full layout/).click();
    assert.ok(await field("Terminal").isChecked());
    await button(/Discard Changes/).click();
    assert.ok(!await field("Terminal").isChecked());
    await field("Text size").selectOption("largest");
    await field("Touch-friendly controls").check();
    await page.setViewportSize({ width: 512, height: 384 });
    await bounds(page);
    await reset.focus();
    await press("Enter");
    assert.ok(await focused(button(/^Cancel$/)));
    assert.match(await dialog.innerText(), /Wardrift key/);
    assert.match(await dialog.innerText(), /handheld log import folder/);
    assert.match(await dialog.innerText(), /ERASES/);
    await bounds(page);
    await press("Escape");
    assert.ok(await focused(reset));
    await press("Enter");
    await press("Control+Shift+F12");
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await posts(), []);
    await page.setViewportSize({ width: 1280, height: 800 });
    await baud.selectOption("57600");
    await token.fill("synthetic-value");
    await save.click();
    assert.doesNotMatch(await dialog.innerText(), /synthetic-value/);
    assert.match(await dialog.innerText(), /57600/);
    await page.evaluate(() => view.update({ documentId: "choices", revision: 2 }));
    await page.evaluate(() => view.ready);
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await posts(), []);
    await baud.selectOption("57600");
    await page.evaluate(() => {
      window.respond = body => Response.json({ ok: true, run_only: true,
        settings: { ...sample.settings, serial: { ...sample.settings.serial, ...body.serial } } });
    });
    await save.click();
    await dialog.getByRole("button", { name: /^Save Settings/ }).click();
    await root.getByText(/until the app closes/).first().waitFor();
    assert.deepEqual(await posts(), [{ method: "POST", url: "/api/settings", csrf: "sample",
      body: { serial: { default_baud: 57600 } } }]);
    await reset.click();
    await dialog.getByRole("button", { name: /^Reset to Defaults/ }).click();
    assert.deepEqual((await posts())[1].body, { reset: true });
    await root.getByText(/unknown/i).first().waitFor();
    assert.equal(await baud.inputValue(), "57600");
    assert.ok(await reset.isDisabled());
    await page.evaluate(() => {
      window.respond = () => Response.json({ ok: true, settings: sample.settings });
    });
    await button(/Reload saved settings/).click();
    await reset.click();
    await page.evaluate(() => {
      window.respond = () => Response.json({ ok: true, reset: true, removed_more: 2,
        removed: ["serial.default_baud", "sample_import.folder"], settings: sample.settings });
    });
    await dialog.getByRole("button", { name: /^Reset to Defaults/ }).click();
    const result = root.getByText(/serial.default_baud/).first();
    await result.waitFor();
    assert.match(await result.innerText(), /Saved folder location/);
    assert.doesNotMatch(await result.innerText(), /sample_import/);
    assert.equal((await posts()).length, 3);
    await page.evaluate(() => {
      window.respond = () => Response.json({ ok: true, settings: sample.settings });
    });
    await baud.selectOption("9600");
    await save.click();
    await dialog.getByRole("button", { name: /^Save Settings/ }).click();
    await root.getByText(/Write status unknown/).waitFor();
    assert.equal(await baud.inputValue(), "9600");
    return proof;
  });
  await withOfflinePage(browser, { viewport: { width: 1024, height: 768 } }, shell(), async page => {
    await page.evaluate(async () => {
      window.respond = () => new Promise(resolve => { window.finish = resolve; });
      view.update({ documentId: "choices", revision: 2 });
      window.late = view.ready;
      window.respond = null;
      view.update({ documentId: "choices", revision: 3 });
      await view.ready;
    });
    const baud = page.getByLabel("Default baud", { exact: true });
    await baud.selectOption("9600");
    await page.evaluate(async () => {
      finish(Response.json({ ok: true, settings: sample.settings }));
      await late;
    });
    assert.equal(await baud.inputValue(), "9600");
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
