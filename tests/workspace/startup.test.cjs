"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const ui = path.resolve(__dirname, "../../src/ui");
const read = file => fs.readFileSync(path.join(ui, file), "utf8");
const workspace = file => read("web/workspace/" + file);
const startup = require("../../src/ui/web/workspace/kit/startup.js");
const { createRegistry } = require("../../src/ui/web/workspace/kit/registry.js");
const manifest = JSON.parse(workspace("kit/startup.json"));
const snapshot = { version: 1, revision: "registry-1", commands: manifest.commands, disabled: {} };
const catalog = { pages: ["access"], handlers: ["startup.accept"], roles: ["operator", "viewer"],
  contexts: ["startup"], capabilities: [] };
const initial = { documentId: "inventory", revision: 1, host: "webview", role: "operator",
  first_run_due: true, first_run_text: "Use Cyber Controller only on systems you own or have permission to test.\n\n" +
    "Check the scope of your authorization before starting work.\n\n" +
    "Select Accept if you understand and agree to this sample notice." };
const current = { ...initial, registry: createRegistry(snapshot, catalog), csrf: () => "sample" };
const event = { id: "startup.accept", documentId: initial.documentId, revision: initial.revision,
  registryRevision: snapshot.revision, request: {} };

test("the chooser, unlock, recovery and startup diagnostics stay with their local owners", () => {
  const dialogs = read("dialogs.py");
  for (const label of ["Normal GUI (Recommended)", "Web based", "Yes, go on without a recovery code"]) {
    assert.ok(dialogs.includes(label));
  }
  for (const file of ["native/chooser_dialog.py", "launcher.py"]) {
    const picker = read(file);
    assert.match(picker, /Select Interface/);
    assert.match(picker, /"Launch"/);
    assert.match(picker, /"quit"/);
  }
  for (const file of ["native/gate_dialog.py", "qtshell/access_gate_dialog.py"]) {
    const prompt = read(file);
    for (const label of ["This Cyber Controller is locked.", "asks.policy", "Admin password:",
      "Recheck key", "Password forgotten or key lost? Recovery code:", "answer.message",
      "Unlock", "Cancel", "Yes, go on without a recovery code", "Not now"]) {
      assert.ok(prompt.includes(label), file + " " + label);
    }
  }
  const qt = read("qtshell/access_gate_dialog.py");
  assert.equal(qt.match(/returnPressed\.connect\(self\._attempt\)/g).length, 2);
  assert.match(dialogs, /recovery_input_native\(words\)/);
  assert.match(dialogs, /from src\.ui\.qtshell\.access_gate_dialog import recovery_input as recovery_input_qt\s+return recovery_input_qt\(words\)/);
  const recovery = qt.split("def recovery_input(words: str)")[1].split("\ndef ")[0];
  assert.match(recovery, /answer, ok = QInputDialog\.getText\(/);
  assert.match(recovery, /words, QLineEdit\.Password\)\s+return answer if ok else None/);
  const app = read("../app.py");
  assert.match(app, /args\.ui = select_ui\(\)[\s\S]+_gate\.enforce\([\s\S]+_offer_recovery\(_gate, args\.ui\)[\s\S]+ = _bootstrap\(\)/);
  assert.match(app, /_launch_notice\(args\.ui, f"Cyber Controller could not start/);
  assert.match(app, /_launch_notice\(args\.ui, "Cyber Controller stopped because of an error/);
  assert.ok(JSON.parse(workspace("kit/routes.json")).kit.includes(manifest.slug));
  assert.deepEqual(manifest.commands.map(item => item.id), ["startup.accept"]);
});

test("only an explicit server decision opens the workspace", () => {
  for (const value of [undefined, null, "", "false", 0, 1]) {
    assert.equal(startup.screen({ ...initial, first_run_due: value }), "unavailable");
  }
  assert.equal(startup.screen({ ...initial, first_run_text: " " }), "unavailable");
  assert.equal(startup.screen({ ...initial, starting: true }), "starting");
  assert.equal(startup.screen({ startupError: true, first_run_due: false }), "failed");
  assert.equal(startup.screen(initial), "notice");
  assert.equal(startup.screen({ first_run_due: false }), "ready");
});

test("the registry confines acceptance to the authenticated notice and its exact revision", async () => {
  for (const role of catalog.roles) {
    for (const host of ["browser", "webview", "qtwebengine"]) {
      const access = { ...current, role, host, context: "startup" };
      const item = current.registry.resolve(event, access);
      assert.equal(item.label, "Accept");
      assert.equal(item.confirmation, "required");
      assert.deepEqual(item.dangerClass, ["WRITES"]);
      assert.ok(current.registry.reason(event.id, { ...access, context: "global" }));
    }
  }
  let calls = 0;
  const context = { ...current, fetch: () => { calls++; } };
  const denied = createRegistry({ ...snapshot, disabled: { [event.id]: "Denied." } }, catalog);
  for (const change of [{ registry: denied }, { host: "remote" }, { role: "unknown" }, { revision: 2 },
    { first_run_due: false }, { csrf: () => "" }, { documentId: "other" }]) {
    await assert.rejects(startup.acknowledge({ ...context, ...change }, event));
  }
  for (const change of [{ request: { name: "extra" } }, { registryRevision: "old" }]) {
    await assert.rejects(startup.acknowledge(context, { ...event, ...change }));
  }
  assert.equal(calls, 0);
});

test("the first-run POST sends no notice data and distinguishes persistence problems", async () => {
  function submit(body, ok = true) {
    return startup.acknowledge({ ...current, fetch: async (url, options) => {
      assert.equal(url, "/api/first-run");
      assert.equal(options.method, "POST");
      assert.equal(options.credentials, "same-origin");
      assert.equal(options.mode, "same-origin");
      assert.equal(options.redirect, "error");
      assert.deepEqual(options.headers, { "Content-Type": "application/json", "X-CSRF-Token": "sample" });
      assert.equal(options.body, "{}");
      return { ok, json: async () => body };
    } }, event);
  }
  for (const body of [null, {}, { due: true }, { due: 0 }, { due: false, run_only: "no" },
    { due: false, ok: false }, { due: false, error: "failed" }]) {
    await assert.rejects(submit(body));
  }
  await assert.rejects(submit({ due: false }, false));
  assert.equal(await submit({ due: false }), "Acceptance saved.");
  assert.match(await submit({ due: false, run_only: true }), /session only/);
  assert.doesNotMatch(await submit({ due: false, problem: "local details" }), /local details/);
});

if (process.env.STARTUP_PROOF || process.env.STARTUP_HEADLESS) {
  test("offline startup in the shell preserves keyboard access and ignores superseded replies", async t => {
    const { chromium } = require("playwright-core");
    const { withOfflinePage, press, checkLayout } = require("./headless.cjs");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const html = workspace("shell.html").replace(/<link .*?>|<script defer.*?<\/script>/g, "")
      .replace("{{ frame | tojson }}", workspace("kit/frame.json"))
      .replace("{% if standalone %} data-standalone{% endif %}", " data-workspace");
    let proof;
    for (const mode of ["dark", "light", "forced", "zoom"]) {
      const zoom = mode === "zoom";
      const options = { viewport: zoom ? { width: 512, height: 384 } : { width: 1024, height: 768 },
        deviceScaleFactor: zoom ? 2 : 1, reducedMotion: "reduce",
        forcedColors: mode === "forced" ? "active" : "none" };
      await withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
        for (const file of ["tokens", "frame", "startup"]) {
          await page.addStyleTag({ content: workspace("kit/" + file + ".css") });
        }
        for (const file of ["tokens", "routes", "registry", "frame", "startup"]) {
          await page.addScriptTag({ content: workspace("kit/" + file + ".js") });
        }
        await page.evaluate(({ mode, initial, snapshot, catalog }) => {
          document.body.dataset.theme = mode === "light" ? "light" : "dark";
          if (mode === "light") document.body.dataset.density = "touch";
          window.calls = [];
          window.accepted = [];
          document.addEventListener("firstRunAccepted", e => accepted.push(e.detail));
          WorkspaceFrame.mount(document, { initial: { ...initial, devices: [], jobs: [], connected: true, safety: null },
            fetch: async url => {
              calls.push(url);
              return { status: 200, json: async () => ({}) };
            } });
          document.querySelector("#stop-all").focus();
          window.view = WorkspaceRoutes.mountComponent(CCStartup, document.querySelector("#announcements"), {
            ...initial, starting: true, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            csrf: () => "sample", fetch: async (url, options) => {
              calls.push(url);
              if (window.delay) await new Promise(resolve => { window.resume = resolve; });
              return { ok: true, json: async () => window.answer };
            },
          });
          let revision = initial.revision;
          window.change = data => view.update({ documentId: initial.documentId, revision: ++revision, ...data });
        }, { mode, initial, snapshot, catalog });
        const dialog = page.locator("#startup");
        const accept = page.locator("#first-run-accept");
        assert.equal(await page.locator("progress:not([value])").count(), 1);
        await checkLayout(page);
        await page.evaluate(() => change({ starting: false, startupError: "private diagnostic" }));
        assert.doesNotMatch(await dialog.innerText(), /private diagnostic/);
        assert.match(await dialog.innerText(), /Startup error/);
        await checkLayout(page);
        await page.evaluate(() => change({ startupError: false }));
        assert.equal(await page.getByRole("dialog", { name: "Authorized use only" }).count(), 1);
        assert.equal(await page.locator("#first-run-text").textContent(), initial.first_run_text);
        await press(page, "Shift+Tab", "startup-stop");
        await press(page, "Shift+Tab", "first-run-accept");
        await press(page, "Tab", "startup-stop");
        await press(page, "Tab", "first-run-text");
        await press(page, "Escape", "first-run-text");
        await press(page, "F10", "first-run-text");
        await press(page, "Tab", "first-run-accept");
        await checkLayout(page);
        assert.deepEqual(await page.evaluate(() => calls), []);
        if (mode === "dark") proof = await page.screenshot();
        await press(page, "Enter", "first-run-accept");
        assert.match(await dialog.innerText(), /Could not save/);
        await checkLayout(page);
        await page.evaluate(() => { window.delay = true; window.answer = { due: false }; });
        await page.keyboard.press("Enter");
        assert.ok(await accept.isDisabled());
        await page.evaluate(() => document.querySelector("#first-run-accept").click());
        await page.keyboard.press("Control+Shift+F12");
        await page.evaluate(() => resume());
        assert.ok(await dialog.isVisible());
        assert.match(await dialog.innerText(), /Acceptance unconfirmed/);
        assert.match(await dialog.innerText(), /STOP ALL requested · Press 1/);
        await page.locator("#startup-stop").click();
        assert.match(await dialog.innerText(), /STOP ALL requested · Press 2/);
        await checkLayout(page);
        assert.deepEqual(await page.evaluate(() => calls), ["/api/first-run", "/api/first-run",
          "/api/broadcast/intent", "/api/broadcast/intent"]);
        await accept.click();
        await page.keyboard.press("Escape");
        await page.evaluate(() => resume());
        assert.ok(await dialog.isVisible());
        assert.ok(await accept.isEnabled());
        await accept.click();
        await page.evaluate(() => {
          change({ first_run_text: "<b>Updated</b>\n\n" + "Long sample paragraph.\n\n".repeat(50) });
          resume();
          view.update({ documentId: "inventory", revision: 1, first_run_due: false });
          view.update({ documentId: "other", revision: 99, first_run_due: false });
        });
        assert.ok(await dialog.isVisible());
        assert.equal(await dialog.locator("b").count(), 0);
        assert.deepEqual(await page.evaluate(() => accepted), []);
        assert.ok(await page.locator("#first-run-text").evaluate(el =>
          el.scrollWidth <= el.clientWidth && el.scrollHeight > el.clientHeight));
        await press(page, "Tab", "first-run-accept");
        await page.evaluate(() => {
          change({ first_run_text: "Revised notice", role: "unknown" });
        });
        assert.ok(await accept.isDisabled());
        assert.match(await dialog.innerText(), /unavailable/i);
        await page.evaluate(() => {
          window.delay = false;
          window.answer = { due: false, run_only: true, problem: "private diagnostic" };
          change({ role: "viewer" });
        });
        await press(page, "Tab", "first-run-accept");
        await press(page, "Enter", "stop-all", { closesDialog: true });
        assert.match(await page.locator("#startup-outcome").innerText(), /session only/);
        assert.deepEqual(await page.evaluate(() => accepted), [{ documentId: "inventory", revision: 6, due: false }]);
        await page.evaluate(() => {
          change({ first_run_due: false });
          view.destroy();
          change({ first_run_due: true });
        });
        assert.equal(await dialog.count(), 0);
      });
    }
    if (process.env.STARTUP_PROOF) fs.writeFileSync(process.env.STARTUP_PROOF, proof, { flag: "wx" });
  });
}
