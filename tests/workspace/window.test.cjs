"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const fs = require("node:fs");
const path = require("node:path");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const view = require(path.join(workspace, "kit/window.js"));
const { createRegistry } = require(path.join(workspace, "kit/registry.js"));
const manifest = JSON.parse(read("kit/window.json"));
const scan = JSON.parse(read("pages/devices/inventory.json")).commands.find(c => c.id === "inventory.scan");
const commands = [...manifest.commands, scan];
const snapshot = { version: 1, revision: "commands-1", commands, disabled: {} };
const catalog = {
  pages: [...new Set(commands.map(c => c.page))], handlers: commands.map(c => c.handler),
  roles: ["viewer", "operator"], contexts: ["document", "startup", "close"], capabilities: [],
};
const idle = { requested: false, waiting: false, may_close: false, error: "", work: [] };
const image = { kind: "OS image", target: "Sample drive", phase: "writing", stoppable: false,
  consequence: "The drive may be incomplete and need another write." };
const busy = { ...idle, requested: true, work: [image] };

test("the window manifest identifies an approved shared workspace module", () => {
  const routes = JSON.parse(read("kit/routes.json"));
  assert.equal(manifest.version, routes.version);
  assert.equal(manifest.slug, "window");
  assert.ok(routes.kit.includes(manifest.slug));
  assert.equal(manifest.page ?? null, null);
});

test("the registry restricts Quit by host and ending work by role, review area and revision", () => {
  const registry = createRegistry(snapshot, catalog);
  const state = { documentId: "inventory", revision: 7, role: "operator", host: "webview", context: "close" };
  const event = { documentId: "inventory", revision: 7, id: "window.end", request: {},
    registryRevision: registry.revision };
  assert.equal(registry.resolve(event, state).confirmation, "required");
  assert.deepEqual(registry.resolve(event, state).dangerClass, ["WRITES"]);
  assert.throws(() => registry.resolve(event, { ...state, revision: 8 }), /stale/);
  assert.ok(registry.reason("window.end", { ...state, role: "viewer" }));
  assert.ok(registry.reason("window.end", { ...state, context: "global" }));
  assert.ok(registry.reason("window.quit", { ...state, host: "browser" }));
  assert.equal(registry.reason("window.quit", { ...state, host: "qtwebengine" }), null);
  assert.equal(registry.reason("window.quit", { ...state, role: "viewer" }), null);
  assert.equal(registry.resolve({ ...event, id: "window.backup" },
    { ...state, context: "startup" }).confirmation, "required");
});

test("close decisions copy work and reject partial or malformed replies", () => {
  const source = structuredClone(busy);
  const result = view.decision(source);
  source.work[0].phase = "stopped";
  assert.equal(result.work[0].phase, "writing");
  assert.throws(() => { result.work[0].target = "different"; }, TypeError);
  assert.throws(() => view.decision({ requested: true, work: [] }));
  assert.throws(() => view.decision({ ...busy, work: [{ ...image, stoppable: "no" }] }));
  assert.throws(() => view.decision({ ...idle, may_close: 1 }));
});

test("a stopped job, raw write and stop request have distinct consequences", () => {
  assert.equal(view.workText(image, false), image.consequence);
  assert.match(view.workText(image, true), /cannot stop this raw write.*15-minute/);
  assert.match(view.workText({ ...image, phase: "read-back" }, true), /cannot stop/);
  assert.match(view.workText({ ...image, phase: "reading", stoppable: true }, true), /request a stop/);
  const stopped = { ...image, phase: "stopped", consequence: "Nothing was written." };
  assert.equal(view.workText(stopped, true), stopped.consequence);
});

test("desktop aliases leave browser, terminal, composition and modified keys alone", () => {
  const key = { key: "q", ctrlKey: true, target: { closest: () => null } };
  assert.equal(view.shortcut(key, "browser"), undefined);
  assert.equal(view.shortcut(key, "webview"), "window.quit");
  assert.equal(view.shortcut(key, "qtwebengine"), "window.quit");
  for (const field of ["shiftKey", "metaKey", "altKey", "isComposing", "defaultPrevented"]) {
    assert.equal(view.shortcut({ ...key, [field]: true }, "webview"), undefined);
  }
  assert.equal(view.shortcut({ ...key, target: { closest: () => true } }, "webview"), undefined);
  assert.equal(view.shortcut({ ...key, key: "p", shiftKey: true }, "webview"), "palette");
  assert.equal(view.shortcut({ ...key, key: "d", shiftKey: true }, "webview"), "detach");
  assert.equal(view.shortcut({ ...key, key: "x" }, "webview", { "window.quit": "Ctrl+X" }), "window.quit");
});

if (process.env.WINDOW_PROOF || process.env.WINDOW_HEADLESS) {
  test("offline shell handles busy and native close, focus, failure, host changes and overflow", async t => {
    const { chromium } = require("playwright-core");
    const { withOfflinePage, checkLayout } = require("./headless.cjs");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const html = read("shell.html").replace(/<link .*?>|<script defer.*?<\/script>/g, "")
      .replace("{{ frame | tojson }}", read("kit/frame.json"))
      .replace("{% if standalone %} data-standalone{% endif %}", " data-workspace");
    let proof;
    for (const mode of ["dark", "light", "forced", "zoom"]) {
      const zoom = mode === "zoom";
      const options = {
        viewport: zoom ? { width: 512, height: 384 } : { width: 1024, height: 768 },
        forcedColors: mode === "forced" ? "active" : "none", reducedMotion: "reduce",
        deviceScaleFactor: zoom ? 2 : 1,
      };
      await withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
        for (const name of ["tokens", "frame", "window"]) {
          await page.addStyleTag({ content: read("kit/" + name + ".css") });
        }
        for (const name of ["tokens", "frame", "registry", "routes", "window"]) {
          await page.addScriptTag({ content: read("kit/" + name + ".js") });
        }
        await page.evaluate(async ({ mode, snapshot, catalog, idle, busy }) => {
          document.body.dataset.theme = mode === "light" ? "light" : "dark";
          const initial = { documentId: "inventory", revision: 1, host: "webview", role: "operator",
            connected: true, safety: null, jobs: [], devices: [], session: "Sample session", version: "1.0",
            systemHealth: "CPU 12% · RAM 32%", targets: 0, warnings: 0, recordings: 0 };
          window.calls = [];
          window.peers = [];
          window.responses = { status: idle, request: busy, dismiss: idle, "when-safe": { ...busy, waiting: true },
            "end-now": { ...busy, may_close: true } };
          window.frame = WorkspaceFrame.mount(document, { initial, fetch: async url => {
            if (url !== "/api/broadcast/intent") throw Error("Unexpected frame request");
            calls.push("stop");
            return { status: 200, json: async () => ({}) };
          } });
          window.change = async data => {
            Object.assign(initial, data, { revision: initial.revision + 1 });
            await view.update({ ...initial });
          };
          window.view = WorkspaceRoutes.mountComponent(CCWindow, document.querySelector("#announcements"), {
            ...initial, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            csrf: () => "synthetic",
            fetch: async (url, options) => {
              const verb = url.split("/").pop();
              if (url !== "/api/desktop-close/" + verb || options.method !== "POST" ||
                  options.credentials !== "same-origin" || options.headers["X-CSRF-Token"] !== "synthetic") {
                throw Error("Wrong request");
              }
              calls.push([verb, JSON.parse(options.body)]);
              if (verb === window.delay) await new Promise(resolve => { window.resume = resolve; });
              const reply = responses[verb];
              return { ok: !!reply, json: async () => reply };
            },
            invoke: event => peers.push(event.id),
            subscribeClose: fn => { window.nativeClose = fn; return () => { window.nativeClose = null; }; },
          });
          await view.ready;
          document.querySelector("#navigation").innerHTML = "<button>Inventory</button><button>Devices</button>";
          document.querySelector("#document").innerHTML =
            '<div role="tablist"><button role="tab">Work</button><button role="tab">Files</button></div>' +
            '<input aria-label="Filter"><div data-terminal tabindex="0">Terminal</div>';
        }, { mode, snapshot, catalog, busy, idle });
        const key = name => page.keyboard.press(name);
        const dialog = page.locator("dialog.ws-window");
        const button = name => dialog.getByRole("button", { name });
        const focus = async label => assert.equal(await page.evaluate(() => document.activeElement.textContent), label);
        const calls = () => page.evaluate(() => calls);
        const fit = async () => {
          assert.equal(await page.evaluate(() => {
            const d = document.querySelector(".ws-window");
            const r = d.getBoundingClientRect();
            return r.left >= 0 && r.right <= innerWidth && r.top >= 0 && r.bottom <= innerHeight &&
              document.documentElement.scrollWidth <= innerWidth &&
              [d, ...d.querySelectorAll("*")].every(n => n.scrollWidth <= n.clientWidth) &&
              [...d.querySelectorAll("button")].every(n => n.scrollHeight <= n.clientHeight);
          }), true, mode + " overflow");
          if (!zoom && mode !== "forced") await checkLayout(page);
        };

        assert.equal(await page.title(), "Cyber Controller v1.0");
        await key("F10");
        await key("ArrowDown");
        await key("ArrowUp");
        assert.equal(await page.evaluate(() => document.activeElement.dataset.command), "window.quit");
        await key("Enter");
        await focus("Keep the app open");
        await fit();
        await key("Shift+Tab");
        await focus("STOP ALL");
        await key("Shift+Tab");
        await focus("Check status");
        await key("Tab");
        await focus("STOP ALL");
        await key("Tab");
        await key("Tab");
        await key("Tab");
        await key("Enter");
        await focus("Go back");
        await fit();
        if (mode === "dark") proof = await page.screenshot();
        await key("Tab");
        await key("Enter");
        assert.equal((await calls()).some(c => c[0] === "end-now"), false);
        await key("Escape");
        await focus("Keep the app open");
        await key("Escape");
        await focus("File");
        assert.deepEqual(await calls(), [["status", {}], ["request", {}], ["dismiss", {}]]);

        await page.locator("#warnings").focus();
        await key("Control+q");
        await button("End this work").click();
        await key("Control+Shift+F12");
        assert.equal(await button("Go back").count(), 0);
        assert.equal((await calls()).filter(c => c === "stop").length, 1);
        await button("Keep the app open").click();
        await focus("0 warnings");
        if (zoom) {
          await page.locator("#lamp").focus();
          await key("Escape");
          await focus("Navigation");
          await page.evaluate(() => {
            document.querySelector("#document input").id = "query";
            const edit = document.createElement("button");
            edit.dataset.windowEdit = "query";
            edit.textContent = "Edit";
            document.querySelector("#document").append(edit);
            edit.focus();
          });
          await key("Enter");
          assert.equal(await page.evaluate(() => document.activeElement.id), "query");
          await key("Escape");
          await focus("Edit");
        }
        if (mode !== "dark") return;

        await page.evaluate(busy => { responses.status = busy; return nativeClose(); }, busy);
        await focus("Keep the app open");
        await button("Close when").click();
        assert.equal(await button("Keep the app open").isDisabled(), true);
        await key("Escape");
        assert.equal(await dialog.isVisible(), true);
        await page.evaluate(busy => { responses.status = { ...busy, error: "Still busy" }; return nativeClose(); }, busy);
        assert.match(await dialog.textContent(), /Still busy/);
        assert.equal(await button("Keep waiting").count(), 1);
        await button("End this work").click();
        await page.evaluate(() => { responses.status.work[0].target = "<img>changed"; });
        await button("Yes, end").click();
        assert.match(await dialog.textContent(), /Work changed/);
        assert.equal(await dialog.locator("img").count(), 0);
        await button("Check status").click();
        await button("End this work").click();
        await button("Yes, end").click();
        assert.deepEqual((await calls()).filter(c => c[0] === "end-now"), [["end-now", { confirm: "end-this-work" }]]);
        assert.equal(await dialog.isVisible(), false);

        await page.evaluate(idle => { responses.status = idle; responses.request = null; return change({ host: "qtwebengine" }); }, idle);
        await key("Control+q");
        assert.match(await page.locator(".ws-window-status").textContent(), /Try Quit again/);
        await page.evaluate(busy => { responses.request = busy; window.delay = "status"; window.late = view.refresh(); }, busy);
        await key("Control+q");
        await page.evaluate(() => { window.delay = null; resume(); return late; });
        await focus("Keep the app open");
        await page.evaluate(() => { responses.dismiss = null; });
        await key("Escape");
        assert.match(await dialog.textContent(), /Could not dismiss/);
        await page.evaluate(idle => { responses.dismiss = idle; }, idle);
        await key("Escape");

        await key("Control+=");
        await key("Control+-");
        await key("Control+Shift+s");
        await page.locator("#navigation button").first().focus();
        await key("End");
        await focus("Devices");
        await key("Home");
        await focus("Inventory");
        await key("F5");
        await page.locator("[role=tab]").first().focus();
        await key("ArrowRight");
        await focus("Files");
        assert.deepEqual(await page.evaluate(() => peers), ["window.larger", "window.smaller", "window.setup", "inventory.scan"]);
        await page.evaluate(() => view.invoke("window.send"));
        await page.evaluate(() => view.invoke("window.record"));
        assert.deepEqual(await page.evaluate(() => peers.slice(-2)), ["window.send", "window.record"]);
        for (const [kind, label] of [["fresh", "Fresh start"], ["authorized", "Authorized Use Only"],
          ["update", "Update didn't finish"], ["failed", "Send Error"], ["offline", "No Connection"],
          ["confirm", "Confirm dangerous command"]]) {
          await page.evaluate(kind => view.showNotice({ kind, text: "Sample notice" }), kind);
          assert.equal(await dialog.locator("h2").textContent(), label);
          await key("Escape");
        }
        for (const selector of ["input", "[data-terminal]"]) {
          await page.locator(selector).focus();
          await key("Control+q");
          assert.equal(await dialog.isVisible(), false);
        }
        await page.evaluate(() => view.showNotice({ kind: "configuration", text: "Newer settings found." }));
        await focus("Keep & Continue");
        await button("Back up").click();
        await focus("Go back");
        await key("Escape");
        await button("Keep & Continue").click();
        await page.evaluate(() => view.showNotice({ kind: "configuration", text: "Newer settings found." }));
        await button("Back up").click();
        await button("Back up").click();
        assert.equal(await page.evaluate(() => peers.at(-1)), "window.backup");

        await page.evaluate(() => { responses.request = { ...responses.status, may_close: true }; });
        await page.locator("#warnings").focus();
        await key("Control+q");
        assert.match(await page.locator(".ws-window-status").textContent(), /Closing/);
        const count = (await calls()).length;
        await page.evaluate(() => change({ host: "browser", drive: { counts: { pending: 1 } } }));
        await key("Control+q");
        await key("F10");
        await key("ArrowDown");
        assert.equal(await page.locator('[data-command="window.quit"]').count(), 0);
        assert.equal((await calls()).length, count);
        const leave = () => page.evaluate(() => dispatchEvent(new Event("beforeunload", { cancelable: true })));
        assert.equal(await leave(), false);
        await page.evaluate(() => change({ drive: { active: false } }));
        assert.equal(await leave(), true);
        assert.equal((await calls()).length, count);
        await page.evaluate(() => view.destroy());
        assert.equal(await dialog.count(), 0);
        assert.equal(await page.evaluate(() => nativeClose), null);
      });
      t.diagnostic(mode + " passed keyboard, focus and overflow checks");
    }
    if (process.env.WINDOW_PROOF) fs.writeFileSync(process.env.WINDOW_PROOF, proof, { flag: "wx" });
  });
}
