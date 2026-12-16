"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const workspace = path.resolve(__dirname, "../../src/ui/web/workspace");
const read = name => fs.readFileSync(path.join(workspace, name), "utf8");
const { createRegistry } = require(path.join(workspace, "kit/registry.js"));
const hosts = require(path.join(workspace, "kit/host-adapters.js"));
const manifest = JSON.parse(read("kit/host-adapters.json"));
const quit = JSON.parse(read("kit/window.json")).commands.find(item => item.id === "window.quit");
const snapshot = { version: 1, revision: "commands-1", disabled: {},
  commands: [...manifest.commands, quit] };
const catalog = { ...hosts.catalog, handlers: [...hosts.catalog.handlers, quit.handler] };
const registry = createRegistry(snapshot, catalog);
const initial = { host: "qtwebengine", connected: true, role: "operator", tray: true,
  documentId: "inventory", revision: 3, picker: { mode: "file", kind: "capture" } };

function setup(overrides = {}, bridge = {}) {
  const win = new EventTarget();
  win.ccbridge = bridge;
  const log = [];
  const adapter = hosts.createAdapter(win, { ...initial, registry,
    windowView: { invoke: id => log.push(id) }, showWindow: () => log.push("show"),
    ...overrides });
  return { adapter, win, log };
}

test("the approved kit module shares Quit and limits native selection to Qt operators", () => {
  const routes = JSON.parse(read("kit/routes.json"));
  assert.equal(manifest.slug, "host-adapters");
  assert.ok(routes.kit.includes(manifest.slug));
  assert.equal(manifest.version, routes.version);
  assert.equal(snapshot.commands.filter(item => item.label === "Quit").length, 1);
  for (const id of ["host.pick", "host.pickFolder", "host.pickSave"]) {
    const command = registry.commands.find(item => item.id === id);
    assert.deepEqual(command.hosts, ["qtwebengine"]);
    assert.deepEqual(command.roles, ["operator"]);
    assert.deepEqual(command.outputs[0].redact, ["path"]);
  }
});

test("the native dialog titles and fallback kinds match the desktop picker contract", async () => {
  const cases = [
    ["file", "firmware", "Select firmware image"], ["file", "wordlist", "Select wordlist"],
    ["file", "os_image", "Select OS image"], ["file", "capture", "Select capture"],
    ["file", "wardrive", "Select WiGLE CSV"], ["file", "other", "Select file"],
    ["folder", "firmware_vault", "Select firmware vault folder"], ["folder", "", "Select folder"],
    ["save", "", "Save file"],
  ];
  for (const [mode, kind, title] of cases) {
    const calls = [];
    const record = name => (...args) => {
      const reply = args.pop();
      calls.push([name, ...args]);
      reply("C:/Sample/chosen");
      reply("C:/Sample/late");
    };
    const picker = { mode, kind, current: "C:/Sample", suggested: "report.csv" };
    const { adapter } = setup({ picker }, {
      pick: record("pick"), pickFolder: record("pickFolder"), pickSave: record("pickSave"),
    });
    assert.equal(adapter.field().title, title);
    const result = await adapter.choose();
    assert.deepEqual(calls, [mode === "save" ? ["pickSave", "Save file", "report.csv"] :
      mode === "folder" ? ["pickFolder", kind, picker.current] : ["pick", kind]]);
    assert.deepEqual(result, { state: "selected", path: "C:/Sample/chosen",
      documentId: initial.documentId, revision: initial.revision });
    assert.ok(Object.isFrozen(result));
  }
});

test("save suggestions cannot send a remote path or device name to a dialog", async () => {
  for (const suggested of ["//example.invalid/x", "C:\\Sample\\test", "AUX.txt", "..", "bad\0name"]) {
    let received;
    const { adapter } = setup({ picker: { mode: "save", suggested } }, {
      pickSave(title, name, reply) { received = name; reply(""); },
    });
    assert.equal((await adapter.choose()).state, "cancelled");
    assert.equal(received, "");
  }
});

test("cancellation, invalid replies, host errors and unavailable pickers stay distinct", async () => {
  for (const [bridge, state] of [
    [{ pick(kind, reply) { reply(""); } }, "cancelled"],
    [{ pick(kind, reply) { reply(null); } }, "failed"],
    [{ pick() { throw Error("private details"); } }, "failed"],
    [{}, "unavailable"],
  ]) {
    const { adapter } = setup({}, bridge);
    const result = await adapter.choose();
    assert.equal(result.state, state);
    assert.ok(!("path" in result));
    assert.doesNotMatch(JSON.stringify(result), /private/);
  }
});

test("one pending dialog per field, invalidated on disconnect, replacement or teardown", async () => {
  for (const change of ["disconnect", "role", "document", "replace", "destroy"]) {
    let reply;
    const { adapter, win } = setup({}, { pick(kind, cb) { reply = cb; } });
    const pending = adapter.choose();
    assert.equal((await adapter.choose()).state, "busy");
    adapter.update({ revision: 2, connected: false });
    assert.equal(adapter.field().busy, true);
    if (change === "disconnect") adapter.update({ revision: 4, connected: false });
    if (change === "role") adapter.update({ revision: 4, role: "viewer" });
    if (change === "document") adapter.update({ revision: 1, documentId: "library" });
    if (change === "replace") {
      win.ccbridge = {};
      win.dispatchEvent(new Event("ccbridge-ready"));
    }
    if (change === "destroy") adapter.destroy();
    const stale = await pending;
    reply("C:/Sample/old");
    assert.equal(stale.state, "stale");
    assert.equal(stale.revision, 3);
    assert.ok(!("path" in stale));
    if (change === "document") assert.equal((await adapter.choose()).state, "unavailable");
    if (change === "disconnect") {
      adapter.update({ revision: 5, connected: true });
      assert.equal(adapter.field().busy, false);
    }
  }
});

test("browser, webview, denied, disabled and disconnected contexts never reach a native picker", async () => {
  let calls = 0;
  const disabled = createRegistry({ ...snapshot, disabled: { "host.pick": "Access denied." } }, catalog);
  for (const overrides of [{ host: "browser" }, { host: "webview" }, { role: "viewer" },
    { connected: false }, { registry: disabled }]) {
    const { adapter } = setup(overrides, { pick(kind, reply) { ++calls; reply("private"); } });
    assert.equal((await adapter.choose()).state, "unavailable");
    assert.ok(adapter.field().reason);
  }
  assert.equal(calls, 0);
});

test("both hosts request a reviewed close, only the Qt tray restores and requests notifications", () => {
  for (const host of ["webview", "qtwebengine", "browser"]) {
    const notices = [];
    const { adapter, log } = setup({ host }, { notify: (...args) => notices.push(args) });
    adapter.quit();
    adapter.tray("Show");
    adapter.tray("click");
    adapter.tray("Quit");
    adapter.tray("unknown");
    const qt = host === "qtwebengine";
    assert.equal(adapter.notify("Export", "Ready"), qt ? "requested" : "unavailable");
    assert.deepEqual(log, qt ? ["window.quit", "show", "show", "window.quit"] :
      host === "webview" ? ["window.quit"] : []);
    assert.deepEqual(notices, qt ? [["Export", "Ready"]] : []);
    adapter.update({ revision: 4, connected: false });
    const before = log.length;
    adapter.tray("Show");
    adapter.quit();
    assert.equal(adapter.notify("Export", "Ready"), "unavailable");
    assert.equal(log.length, before);
  }
});

test("missing tray and notification failures never report delivery", () => {
  const { adapter, log } = setup({ tray: false }, { notify() { throw Error("unavailable"); } });
  adapter.tray("Show");
  adapter.tray("Quit");
  assert.deepEqual(log, []);
  assert.equal(adapter.notify("Export", "Ready"), "unavailable");
  adapter.update({ revision: 4, tray: true });
  assert.equal(adapter.notify("Export", "Ready"), "failed");
});

if (process.env.HOST_ADAPTERS_PROOF || process.env.HOST_ADAPTERS_HEADLESS) {
  test("offline shell preserves native keys, focus, close review and file drafts", async t => {
    const { chromium } = require("playwright-core");
    const { withOfflinePage } = require("./headless.cjs");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const html = read("shell.html").replace(/<link .*?>|<script defer.*?<\/script>/g, "")
      .replace("{{ frame | tojson }}", read("kit/frame.json"))
      .replace("{% if standalone %} data-standalone{% endif %}", " data-workspace");
    let proof;
    for (const mode of ["dark", "light", "zoom", "forced"]) {
      const zoom = mode === "zoom";
      const options = { viewport: zoom ? { width: 512, height: 384 } : { width: 1024, height: 576 },
        forcedColors: mode === "forced" ? "active" : "none", reducedMotion: "reduce",
        deviceScaleFactor: zoom ? 2 : 1 };
      await withOfflinePage(browser, options, { html, fixtures: {}, mount() {} }, async page => {
        for (const name of ["tokens", "frame", "window", "host-adapters"]) {
          await page.addStyleTag({ content: read("kit/" + name + ".css") });
        }
        for (const name of ["tokens", "frame", "routes", "registry", "window", "host-adapters"]) {
          await page.addScriptTag({ content: read("kit/" + name + ".js") });
        }
        await page.evaluate(async ({ initial, mode, snapshot, catalog }) => {
          document.body.dataset.theme = mode === "light" ? "light" : "dark";
          if (mode === "light") document.body.dataset.density = "touch";
          window.paths = [];
          window.closes = [];
          const context = { ...initial, session: "Sample session", devices: [], jobs: [],
            registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            picker: { ...initial.picker, current: "C:/Sample/original.pcap",
              onSelect: result => paths.push(result) },
            post: async url => {
              const action = url.split("/").pop();
              closes.push(action);
              return { requested: action === "request", waiting: false, may_close: false,
                work: [], error: "" };
            } };
          const frame = WorkspaceFrame.mount(document, { initial: context });
          const view = WorkspaceRoutes.mountComponent(CCWindow, document.querySelector("#announcements"), context);
          await view.ready;
          window.panel = WorkspaceRoutes.mountComponent(CCHostAdapters,
            document.querySelector("#document"), { ...context, windowView: view });
          window.change = async data => {
            Object.assign(context, data, { revision: context.revision + 1 });
            frame.update(context);
            await view.update(context);
            panel.update({ ...context });
          };
        }, { initial, mode, snapshot, catalog });
        const root = page.locator("#document");
        const input = root.getByRole("textbox", { name: "Select capture" });
        const select = root.getByRole("button", { name: "Select file" });
        const key = name => page.keyboard.press(name);
        const fit = async () => {
          const overflow = await root.evaluate(node => {
            const items = [node, ...node.querySelectorAll("*")].filter(item => item.getClientRects().length);
            return [
              ...(document.documentElement.scrollWidth > innerWidth ? ["page"] : []),
              ...items.filter(item => item.scrollWidth > item.clientWidth ||
                item.scrollHeight > item.clientHeight).map(item => item.tagName + "." + item.className),
            ];
          });
          assert.deepEqual(overflow, [], mode);
        };
        assert.ok(await select.isDisabled());
        assert.equal(await input.inputValue(), "C:/Sample/original.pcap");
        await input.fill("");
        await page.evaluate(() => {
          window.ccbridge = { pick(kind, callback) { window.reply = callback; }, notify() {} };
          dispatchEvent(new Event("ccbridge-ready"));
        });
        assert.equal(await input.inputValue(), "");
        await input.fill("C:/Sample/draft.pcap");
        await key("Tab");
        assert.ok(await select.evaluate(node => node.matches(":focus-visible") &&
          getComputedStyle(node).outlineStyle !== "none"));
        await key("Enter");
        await page.evaluate(() => reply(""));
        assert.equal(await input.inputValue(), "C:/Sample/draft.pcap");
        assert.match(await root.innerText(), /cancelled/i);
        await key("Space");
        await page.evaluate(() => reply("C:/Sample/session.pcapng"));
        assert.equal(await input.inputValue(), "C:/Sample/session.pcapng");
        assert.equal(await page.evaluate(() => paths.at(-1).path), "C:/Sample/session.pcapng");
        assert.ok(await select.evaluate(node => node === document.activeElement));
        for (const chord of ["Ctrl+Q", "Ctrl++", "Ctrl+=", "Ctrl+-", "Ctrl+0", "F5", "F11"]) {
          assert.ok((await root.innerText()).includes(chord), chord);
        }
        await fit();
        if (mode === "dark") proof = await page.screenshot();
        await key("Enter");
        await page.evaluate(() => change({ connected: false }));
        await page.evaluate(() => reply("C:/Sample/stale.pcap"));
        assert.equal(await input.inputValue(), "C:/Sample/session.pcapng");
        assert.ok(await select.isDisabled());
        assert.ok(await input.isDisabled());
        assert.equal(await page.evaluate(() => paths.at(-1).path), "C:/Sample/session.pcapng");
        await fit();
        for (const host of ["qtwebengine", "webview"]) {
          await page.evaluate(host => change({ host, connected: true }), host);
          if (host === "webview") {
            assert.equal(await select.count(), 0);
            assert.doesNotMatch(await root.innerText(), /F11|System tray/);
            await input.fill("C:/Sample/manual.pcap");
            await key("Tab");
            assert.equal(await page.evaluate(() => paths.at(-1).path), "C:/Sample/manual.pcap");
          }
          const quitButton = root.getByRole("button", { name: "Quit" });
          await quitButton.focus();
          await key("Enter");
          assert.equal(await page.evaluate(() => closes.at(-1)), "request");
          assert.ok(await page.getByRole("dialog", { name: "Close requested" }).isVisible());
          await key("Escape");
          assert.equal(await page.evaluate(() => closes.at(-1)), "dismiss");
          assert.ok(await quitButton.evaluate(node => node === document.activeElement));
          await fit();
        }
        await page.evaluate(() => change({ host: "browser" }));
        assert.equal(await root.getByRole("button").count(), 0);
        assert.ok(await input.isEditable());
        await page.evaluate(() => change({ role: "viewer", host: "qtwebengine" }));
        assert.equal(await input.count(), 0);
        assert.doesNotMatch(await root.innerText(), /Sample|pcap/);
        assert.equal(await root.locator("input").inputValue(), "");
        await page.evaluate(() => { panel.destroy(); dispatchEvent(new Event("ccbridge-ready")); });
        assert.equal(await root.innerText(), "");
      });
      t.diagnostic(mode + " passed keyboard, focus and overflow checks");
    }
    if (process.env.HOST_ADAPTERS_PROOF) {
      fs.writeFileSync(process.env.HOST_ADAPTERS_PROOF, proof, { flag: "wx" });
    }
  });
}
