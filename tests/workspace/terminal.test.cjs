"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const terminal = require(path.join(kit, "terminal.js"));
const manifest = require(path.join(kit, "terminal.json"));
const routes = require(path.join(kit, "routes.json"));
const { createRouter } = require(path.join(kit, "routes.js"));
const { createRegistry } = require(path.join(kit, "registry.js"));
const { withOfflinePage } = require("./headless.cjs");
const commands = [
  ...require(path.join(kit, "dock.json")).commands,
  ...require(path.join(kit, "../pages/devices/inventory.json")).commands,
  ...manifest.commands,
];
const catalog = {
  // The terminal's own line commands belong to every page.
  pages: ["inventory", "context"], roles: ["operator", "viewer"],
  contexts: ["terminal", "document", "global"],
  handlers: commands.map(c => c.handler), capabilities: ["serial", "hostShell", "localOnly"],
};
const registry = { version: 1, revision: "example", commands, disabled: {} };
const access = { role: "operator", host: "browser", capabilities: { serial: true, hostShell: true } };
const bindings = [
  { kind: "host", id: "local", link: "connected" },
  { kind: "serial", id: "a", port: "demo-A", device: "reader", link: "connected" },
  { kind: "serial", id: "b", port: "demo-B", device: "clock", link: "connected" },
];
const devices = [
  { port: "demo-A", id: "reader", name: "Field reader", connected: true, port_state: "identified" },
  { port: "demo-B", id: "clock", name: "Time source", connected: true, port_state: "identified" },
  { port: "demo-C", id: "logger", name: "Data logger", connected: false },
];
const route = createRouter(routes, {
  resolvePort: port => devices.find(d => d.port === port)?.id, authorize: () => true,
}).resolve("/terminal/demo-B");

test("CLI actions are local and a mistyped alias never becomes a device command", () => {
  for (const [line, action] of Object.entries({
    "/help": "help", "/ports": "scan", "/disconnect": "disconnect", "/exit": "quit", "/quit": "quit",
  })) assert.deepEqual(terminal.parse(" " + line + " "), { action });
  assert.deepEqual(terminal.parse("/connect  demo-A"), { action: "connect", port: "demo-A" });
  for (const line of ["/connect", "/connect demo-A demo-B", "/ports extra", "/unknown",
    "x\ny", "x\ty", "x\u007f", "x".repeat(257)]) assert.ok(terminal.parse(line).error, line);
  assert.equal(terminal.parse("  ").action, "empty");
  const line = "π".repeat(255) + "🌐";
  assert.deepEqual(terminal.parse(" " + line), { action: "send", line });
});

test("the route resolves to a serial device and the shared registry owns each command once", () => {
  assert.equal(route.dock, "terminal");
  assert.equal(route.refs.device, "clock");
  assert.ok(routes.kit.includes(manifest.slug));
  const table = createRegistry(registry, catalog);
  for (const id of manifest.uses) {
    const command = table.commands.find(c => c.id === id);
    assert.ok(command, id);
    const current = { ...access, context: command.context[0] };
    if (id === "terminal.exclude") {
      assert.equal(table.reason(id, current), "Requires local-only access.");
      current.capabilities = { ...access.capabilities, localOnly: true };
    }
    assert.equal(table.reason(id, current), null);
    if (id !== "inventory.scan") assert.ok(table.reason(id, { ...current, role: "viewer" }));
  }
});

test("only authorized bindings reach the dock, including after a role change", () => {
  const snapshot = { access, bindings, registry: createRegistry(registry, catalog) };
  const visible = overrides => terminal.visibleBindings({ ...snapshot, ...overrides }).map(b => b.id);
  assert.deepEqual(visible({}), ["local", "a", "b"]);
  assert.deepEqual(visible({ access: { ...access, capabilities: { serial: true } } }), ["a", "b"]);
  assert.deepEqual(visible({ access: { ...access, capabilities: { hostShell: true } } }), ["local"]);
  assert.deepEqual(visible({ access: { ...access, role: "viewer" } }), []);
  assert.deepEqual(visible({ access: { ...access, host: "other" } }), []);
  assert.deepEqual(visible({ access: null }), []);
});

test("serial checks cover every selected port before requesting review", () => {
  const check = (change, links = bindings) => terminal.targets(
    [devices[0], { ...devices[1], ...change }], links);
  assert.deepEqual(check({}).bindings, bindings.slice(1));
  assert.match(check({ busy: true }).error, /busy/i);
  assert.match(check({ owner: "Recording" }).error, /Recording/);
  assert.match(check({ port_state: "gated" }).error, /access gate/);
  assert.match(check({ connected: false }).error, /connect/i);
  assert.ok(check({ id: "replacement" }).error);
  assert.ok(check({}, bindings.slice(0, 2)).error);
  assert.ok(check({}, [...bindings, bindings[2]]).error);
  assert.ok(check({}, [...bindings.slice(0, 2), { ...bindings[2], link: "lost" }]).error);
  assert.ok(terminal.targets([], bindings).error);
});

test("uncertain writes and low control lines do not claim delivery or invite resends", () => {
  assert.match(terminal.result("uncertain"), /uncertain/i);
  assert.match(terminal.result("line-low"), /DTR/);
  assert.match(terminal.result("gated"), /access gate/);
  assert.match(terminal.result("failed"), /No line was sent/);
  assert.match(terminal.result("unexpected"), /unknown/i);
});

function specimen() {
  const data = window.fixture;
  const table = CCCommandRegistry.createRegistry(data.registry, data.catalog);
  window.calls = [];
  window.reviews = [];
  window.stops = 0;
  document.querySelector("#stop-all").onclick = () => window.stops++;
  window.current = { ...data, registry: table };
  window.entry = WorkspaceRoutes.mountComponent(CCTerminal, document.querySelector("#dock"), {
    ...current, opener: document.querySelector("#device"),
    inspect: event => ({
      masked: "sample [hidden]", danger: event.request.line.startsWith("sample") ? "lab-only" : "",
      warning: "Synthetic review only.",
    }),
    invoke: (event, item, decision) => {
      // The workspace asks for confirmation on port changes. Serial commands
      // have their own review in the dock.
      if (["inventory.connect", "inventory.disconnect"].includes(event.id)) {
        if (item.confirmation !== "required" || !window.confirm(item.label + " " + event.request.port)) {
          return { status: "denied" };
        }
        decision = Object.freeze({event, confirmed: true});
      }
      if (item.confirmation === "required" && !(decision?.confirmed && decision.event === event &&
          Object.isFrozen(event.request) && Object.isFrozen(decision))) return { status: "denied" };
      calls.push(event);
      return { status: event.id === "terminal.send" ? "uncertain" : "requested" };
    },
    review: (event, descriptor, valid) => reviews.push({ event, valid }),
  });
  window.update = next => {
    window.current = { ...current, ...next, revision: current.revision + 1 };
    return entry.update(current);
  };
  for (const b of data.bindings) {
    entry.receive({ documentId: data.documentId, revision: data.revision, bindingId: b.id,
      ...(b.kind === "host" ? { type: "host_shell_output", text: "Local only" } :
        { type: "serial_output", port: b.port, line: b.id === "a" ? "A only" : "Clock synchronized" }) });
  }
}

if (process.env.TERMINAL_PROOF || process.env.TERMINAL_HEADLESS) test(
  "offline dock routes, keyboard, confirmation, host isolation and overflow", async t => {
    const { chromium } = require("playwright-core");
    const browser = await chromium.launch({ channel: "chrome", headless: true,
      args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
    t.after(() => browser.close());
    const source = file => fs.readFileSync(path.join(kit, file), "utf8");
    const data = { access, registry, catalog, bindings, devices, route, documentId: "inventory", revision: 1,
      preferred: "demo-B", palette: [{ label: "Sample", line: "sample <count>", danger: "lab-only",
        description: "Choose a sample count." }] };
    const html = '<!doctype html><style>' +
      ["tokens", "dock", "terminal"].map(n => source(n + ".css")).join("") +
      'body{margin:0} header{display:flex;align-items:center;gap:var(--ws-gap-md);' +
      'padding:var(--ws-pane-inset);background:var(--ws-header);flex-wrap:wrap}</style>' +
      '<body data-workspace><header><button id="stop-all" class="ws-danger">STOP ALL</button>' +
      '<strong>Devices / Inventory</strong><button id="device">Time source</button>' +
      '<span class="ws-secondary">Synthetic replay</span></header><div id="dock"></div>' +
      '<script>window.fixture=' + JSON.stringify(data) + '</script>' +
      ["routes", "registry", "dock", "terminal"].map(n => "<script>" + source(n + ".js") + "</script>").join("");
    const png = await withOfflinePage(browser, { viewport: { width: 1024, height: 720 } },
      { html, mount: specimen }, async page => {
        const press = key => page.keyboard.press(key);
        const active = () => page.evaluate(() => document.activeElement.getAttribute("aria-label"));
        const input = page.getByRole("textbox", { name: "Command for demo-B" });
        const history = page.locator(".dock-history");
        const status = page.locator(".terminal-feedback");
        const submit = async line => { await input.fill(line); await press("Enter"); };
        const ids = () => page.evaluate(() => calls.map(c => c.id));
        const bounds = async () => assert.deepEqual(await page.evaluate(() => [
          document.documentElement.scrollWidth <= innerWidth,
          ...Array.from(document.querySelectorAll("button,select,section,[role=tabpanel],dialog,pre"))
            .filter(el => el.getClientRects().length && (el.scrollWidth > el.clientWidth ||
              el.getBoundingClientRect().right > innerWidth)).map(el => el.tagName),
        ]), [true]);
        assert.equal(await active(), "Command for demo-B");
        assert.equal(await history.innerText(), "Clock synchronized\n");
        assert.equal(await page.evaluate(() => entry.receive({ type: "host_shell_output",
          bindingId: "b", documentId: "inventory", revision: 1, text: "Wrong" })), false);
        await page.getByRole("separator").focus();
        await press("End");
        await submit("/ports");
        assert.deepEqual(await ids(), ["inventory.scan"]);
        assert.match(await page.innerText("#dock"), /preferred/);
        await submit("/help");
        assert.match(await status.innerText(), /\/exit/);
        await submit("/connect demo-A demo-B");
        await submit("/mistake");
        assert.deepEqual(await ids(), ["inventory.scan"]);
        page.once("dialog", dialog => dialog.dismiss());
        await submit("/connect demo-C");
        assert.deepEqual(await ids(), ["inventory.scan"]);
        page.once("dialog", dialog => dialog.accept());
        await submit("/connect demo-C");
        assert.equal(await page.evaluate(() => calls.at(-1).request.port), "demo-C");
        await input.fill("status");
        await press("Shift+Tab");
        await press("Tab");
        assert.equal(await active(), "Command for demo-B");
        assert.equal(await page.evaluate(() => document.activeElement.matches(":focus-visible")), true);
        await bounds();
        const proof = await page.locator("body").screenshot();
        await press("Enter");
        assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
        await press("Escape");
        assert.equal(await active(), "Command for demo-B");
        const target = page.getByLabel("Target", { exact: true });
        await target.selectOption({ label: "Computer" });
        const host = page.getByLabel("Host command");
        assert.equal(await host.inputValue(), "");
        assert.equal(await history.innerText(), "Local only");
        await host.fill("/ports");
        await press("Enter");
        assert.equal(await page.evaluate(() => reviews.at(-1).event.id), "terminal.run");
        await page.evaluate(() => entry.openTerminal({ id: "inventory.terminal", registryRevision: "example",
          documentId: "inventory", revision: 1, request: { port: "demo-B" } }));
        assert.equal(await page.evaluate(() => reviews.at(-1).valid()), false);
        assert.equal(await input.inputValue(), "status");
        assert.equal(await history.innerText(), "Clock synchronized\n");
        await page.getByLabel("Command palette").selectOption({ index: 1 });
        await page.getByRole("dialog").getByLabel("count").fill("12");
        await page.getByRole("button", { name: "OK", exact: true }).click();
        assert.equal(await input.inputValue(), "sample 12");
        await input.focus();
        await press("Enter");
        const dialog = page.getByRole("dialog");
        assert.match(await dialog.innerText(), /Confirm dangerous command/);
        assert.doesNotMatch(await dialog.innerText(), /sample 12/);
        const yes = dialog.getByRole("textbox");
        const send = dialog.getByRole("button", { name: /^Send/ });
        assert.ok(await send.isDisabled());
        await yes.fill("yes");
        await send.click();
        assert.match(await status.innerText(), /uncertain/);
        assert.deepEqual(await ids(), ["inventory.scan", "inventory.connect", "terminal.send"]);
        await submit("sample 14");
        await page.evaluate(() => update({}));
        assert.equal(await dialog.count(), 0);
        assert.equal(await page.evaluate(() => entry.update(fixture)), false);
        await submit("sample 15");
        await press("Control+Shift+F12");
        assert.equal(await page.evaluate(() => stops), 1);
        assert.equal(await dialog.count(), 0);
        assert.deepEqual(await ids(), ["inventory.scan", "inventory.connect", "terminal.send"]);
        await target.selectOption({ label: "Device(s)" });
        await page.getByLabel("Select All").check();
        await submit("sample 16");
        assert.match(await status.innerText(), /demo-C/);
        assert.equal(await dialog.count(), 0);
        await page.getByRole("checkbox", { name: /demo-C/ }).uncheck();
        await submit("sample 16");
        assert.match(await dialog.innerText(), /demo-A/);
        assert.match(await dialog.innerText(), /demo-B/);
        await yes.fill("yes");
        await send.click();
        assert.deepEqual(await page.evaluate(() => calls.slice(-2).map(c => c.request.bindingId)), ["a", "b"]);
        await target.selectOption({ label: "Auto" });
        page.once("dialog", dialog => dialog.accept());
        await submit("/disconnect");
        assert.equal(await page.evaluate(() => calls.at(-1).id), "inventory.disconnect");
        await page.setViewportSize({ width: 360, height: 500 });
        await page.evaluate(() => document.body.dataset.density = "touch");
        await page.evaluate(() => entry.receive({ type: "serial_output", documentId: "inventory",
          revision: current.revision, bindingId: "b", port: "demo-B", line: "<b>sample</b>".repeat(80) }));
        assert.equal(await history.locator("b").count(), 0);
        await bounds();
        await submit("/exit");
        assert.equal(await page.evaluate(() => document.activeElement.id), "device");
        await page.evaluate(() => { entry.open("terminal"); update({ bindings: [], devices: [] }); });
        const local = page.getByLabel("Console command");
        await local.fill("/ports");
        await press("Enter");
        assert.match(await page.innerText("#dock"), /No serial ports are available/);
        assert.match(await page.innerText("#dock"), /preferred port is not available/);
        await page.evaluate(() => update({ devices: fixture.devices }));
        await local.fill("/connect demo-C");
        page.once("dialog", dialog => dialog.accept());
        await press("Enter");
        await page.evaluate(() => update({
          devices: fixture.devices.map(d => ({ ...d, connected: true })),
          bindings: [...fixture.bindings,
            { kind: "serial", id: "c", port: "demo-C", device: "logger", link: "connected" }],
        }));
        assert.equal(await active(), "Command for demo-C");
        await page.getByLabel("Command for demo-C").fill("/quit");
        await press("Enter");
        assert.deepEqual(await page.evaluate(() => calls.at(-1).request), { port: "demo-C" });
        await page.evaluate(() => entry.open("terminal"));
        await page.evaluate(() => update({ ...fixture, registry: current.registry,
          access: { ...current.access, role: "viewer" } }));
        assert.doesNotMatch(await page.innerText("#dock"), /Clock synchronized|Local only|demo-A/);
        assert.equal(await page.evaluate(() => entry.receive({ type: "serial_output", documentId: "inventory",
          bindingId: "a", port: "demo-A", revision: current.revision, line: "hidden" })), false);
        await page.evaluate(() => entry.destroy());
        assert.equal(await page.locator(".ws-dock").count(), 0);
        return proof;
      });
    if (process.env.TERMINAL_PROOF) fs.writeFileSync(process.env.TERMINAL_PROOF, png, { flag: "wx" });
  });
