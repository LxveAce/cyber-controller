"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const dock = require(path.join(kit, "dock.js"));
const manifest = require(path.join(kit, "dock.json"));
const routes = require(path.join(kit, "routes.json"));
const { createRegistry } = require(path.join(kit, "registry.js"));
const { rawStream } = require(path.join(kit, "run-bar.js"));
const { withOfflinePage } = require("./headless.cjs");

const bindings = [
  { id: "a", kind: "serial", device: "reader", port: "demo-A", link: "connected" },
  { id: "b", kind: "serial", device: "sensor", port: "demo-B", link: "connected" },
  { id: "c", kind: "host", link: "connected" },
];
const serial = { type: "serial_output", bindingId: "a", port: "demo-A", line: "First" };
const host = { type: "host_shell_output", bindingId: "c", text: "Local" };
const catalog = {
  pages: ["inventory"], roles: ["operator"], contexts: ["terminal"],
  capabilities: ["serial", "hostShell", "localOnly"],
  handlers: manifest.commands.map(item => item.handler),
};
const registry = { version: 1, revision: "fixture", commands: manifest.commands, disabled: {} };

test("four panes, separate output and classified terminal review requests", () => {
  assert.deepEqual(manifest.panes, ["Log", "Tasks", "Alerts", "Terminal"]);
  assert.deepEqual(manifest.inputs, routes.signatures.dock.inputs);
  assert.deepEqual(manifest.events, routes.signatures.dock.events);
  assert.equal(dock.version, routes.version);
  assert.equal(dock.raw.version, routes.version);
  const commands = createRegistry(registry, catalog);
  assert.equal(commands.commands.length, 4);
  for (const item of commands.commands) {
    assert.equal(item.confirmation, "required");
    assert.ok(commands.reason(item.id, {
      role: "operator", host: "browser", context: "terminal", capabilities: {},
    }));
  }
});

test("raw output keeps byte boundaries, gaps and redactions in one run", () => {
  const stream = rawStream(true);
  stream.append({ channel: "stdout", bytes: Uint8Array.of(207), redacted: true });
  stream.append({ channel: "stderr", bytes: Uint8Array.of(65), redacted: true });
  stream.append({ channel: "stdout", bytes: Uint8Array.of(128), redacted: true });
  stream.append({ channel: "serial", loss: "gap", count: 8 });
  stream.append({ channel: "serial", bytes: Uint8Array.of(66, 67) });
  stream.append({ channel: "stderr", loss: "truncated", count: 3 });
  const streams = [rawStream().export("other"), stream.export("sample")];
  const output = dock.runOutput(streams, "sample");
  assert.deepEqual(output.losses, { gap: 8, withheld: 2, truncated: 3 });
  assert.equal(output.frames[2].text, "π");
  assert.deepEqual(output.frames.slice(0, 3).map(frame => frame.bytes), [[207], [65], [128]]);
  assert.equal(output.frames[4].bytes, undefined);
  assert.equal(dock.runOutput(streams, "missing"), undefined);
  assert.equal(dock.runOutput([{ ...output, frames: [{ channel: "log" }] }], "sample"), undefined);
});

test("terminal input, notices, output and clear stay with one binding", () => {
  const terms = dock.createTerminals();
  terms.sync(bindings);
  assert.ok(terms.receive(serial));
  assert.ok(terms.receive(host));
  assert.ok(terms.receive({ ...serial, type: "serial_notice", message: "Paused" }));
  assert.ok(terms.receive({ ...serial, bindingId: "b", port: "demo-B", line: "Second" }));
  assert.equal(terms.receive({ ...serial, bindingId: "b" }), false);
  assert.equal(terms.receive({ ...host, bindingId: "a" }), false);
  assert.equal(terms.receive({ ...serial, bindingId: "c" }), false);
  assert.equal(terms.receive({ ...serial, bindingId: "unknown" }), false);
  assert.equal(terms.read("a").text, "First\nNotice · Paused\n");
  terms.read("a").draft = "Draft A";
  terms.clear("a");
  assert.equal(terms.read("a").text, "");
  assert.equal(terms.read("b").text, "Second\n");
  assert.equal(terms.read("b").draft, "");
  assert.equal(terms.read("c").text, "Local");
});

test("lost links freeze output and a replaced device never inherits a draft", () => {
  const terms = dock.createTerminals(8);
  terms.sync(bindings);
  terms.receive(serial);
  terms.receive({ ...serial, line: "Next" });
  assert.equal(terms.read("a").removed, 3);
  assert.equal(terms.read("a").text, "st\nNext\n");
  terms.read("a").draft = "Keep local";
  for (const link of ["stale", "lost"]) {
    terms.sync([{ ...bindings[0], link }]);
    assert.equal(terms.receive(serial), false);
    assert.equal(terms.read("a").text, "st\nNext\n");
    assert.equal(terms.read("c"), undefined);
  }
  terms.sync([{ ...bindings[0], device: "replacement" }]);
  assert.equal(terms.read("a").draft, "");
  assert.equal(terms.read("a").text, "");
});

function specimen() {
  const stream = rawStream();
  const add = (channel, text) => stream.append({ channel, bytes: new TextEncoder().encode(text) });
  add("stdout", "Reading recording 04");
  add("serial", "Temperature   21.4 °C");
  add("serial", "Humidity      52 %");
  stream.append({ channel: "serial", loss: "gap", count: 8 });
  add("stderr", "Incomplete sample at offset 96");
  stream.append({ channel: "stdout", loss: "withheld", count: 6 });
  add("serial", "Temperature   21.6 °C");
  stream.append({ channel: "serial", loss: "truncated", count: 2 });
  add("stdout", "End of recording");
  return {
    catalog, registry, bindings, serial, host, streams: [stream.export("run-04")],
    documentId: "recording", revision: 1, runId: "run-04", device: "reader",
    log: ["Opened recording 04"], tasks: [{ kind: "replay", label: "Recording 04" }],
    alerts: [{ id: "link", severity: "Warning", message: "Reader link lost" }],
    access: { role: "operator", host: "browser",
      capabilities: { serial: true, hostShell: true, localOnly: true } },
  };
}

function mountFixture() {
  const data = window.fixture;
  const get = id => document.getElementById(id);
  const mount = WorkspaceRoutes.mountComponent;
  const events = window.events = [];
  const emit = (name, detail) => events.push({ name, ...detail });
  const identity = { documentId: data.documentId, revision: data.revision };
  window.raw = mount(CCDock.raw, get("raw"), { ...data, emit, save: output => window.saved = output });
  window.dock = mount(CCDock, get("dock"), {
    ...data, emit, registry: CCCommandRegistry.createRegistry(data.registry, data.catalog),
    review: (event, descriptor, current, opener, consequence) => {
      window.review = { event, label: descriptor.label, current, opener, consequence };
    },
  });
  window.report = (revision, quiet) => {
    const at = Date.now() / 1000;
    const reading = value => ({at, good_for: 30, value});
    dock.setStatus({instance: "fixture", revision, at, log: reading(data.log), quiet,
      jobs: {...reading(data.tasks), complete: true},
      alerts: reading([{...data.alerts[0], acknowledged: quiet}])});
  };
  report(1, false);
  get("row").onclick = () => dock.open("terminal", get("row"));
  get("warnings").onclick = () => document.dispatchEvent(new CustomEvent("openDock", {
    detail: { ...identity, pane: "alerts" },
  }));
  for (const sample of [data.serial, data.host]) dock.receive({ ...identity, ...sample });
}

if (process.env.DOCK_PROOF) test("offline dock keyboard, layout and focus return", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const source = name => fs.readFileSync(path.join(kit, name), "utf8");
  const html = `<!doctype html><style>${source("tokens.css")}${source("dock.css")}
    body { margin:0; height:100vh; display:flex; flex-direction:column }
    #raw { flex:1; min-height:0 }
    nav { display:flex; flex-wrap:wrap; gap:var(--ws-gap-sm); align-items:center;
      background:var(--ws-header); padding:var(--ws-gap-sm) var(--ws-pane-inset) }
    #warnings { margin-inline-start:auto }
    </style><body data-workspace>
    <nav><strong>Recording 04 · Synthetic replay</strong>
    <button id="row">Reader</button><button id="warnings">1 warning</button></nav>
    <main id="raw"></main><div id="dock"></div>
    <script>window.fixture=${JSON.stringify(specimen())}</script>
    ${["routes", "registry", "frame", "dock"].map(file => "<script>" + source(file + ".js") + "</script>").join("")}`;
  const viewport = { width: 1024, height: 540 };
  const proof = await withOfflinePage(browser, { viewport }, { html, mount: mountFixture }, async page => {
    const press = key => page.keyboard.press(key);
    const button = name => page.getByRole("button", { name, exact: true });
    const active = () => page.evaluate(() => document.activeElement.id);
    const pane = page.locator('[role="tabpanel"]:visible');
    const checkBounds = async () => assert.deepEqual(await page.evaluate(() => {
      const bad = [...document.querySelectorAll("button, [role=tabpanel], nav, section, input, select")]
        .filter(el => el.getClientRects().length && (el.scrollWidth > el.clientWidth ||
          el.getBoundingClientRect().right > innerWidth));
      return [document.documentElement.scrollWidth <= innerWidth,
        document.documentElement.scrollHeight <= innerHeight, bad.map(el => el.outerHTML.slice(0, 80))];
    }), [true, true, []]);
    assert.equal(await page.getByRole("tab").count(), 4);
    assert.equal(await page.getByRole("tab", { name: /Alerts/ }).count(), 1);
    assert.doesNotMatch(await page.innerText("#raw"), /Opened recording/);
    await page.getByRole("region", { name: "Raw output" }).focus();
    await press("Control+f");
    await page.keyboard.type("Incomplete");
    await press("Enter");
    assert.match(await page.innerText("#raw"), /Paused/);
    assert.match(await page.innerText("#raw"), /Frame 5/);
    await page.evaluate(() => {
      const latest = structuredClone(fixture);
      latest.streams[0].frames.push({ channel: "stdout", text: "!", bytes: [33] });
      raw.update({ ...latest, revision: 2, link: "stale" });
    });
    assert.match(await page.innerText("#raw"), /Stale/);
    await button("Save output").click();
    const saved = await page.evaluate(() => window.saved);
    assert.equal(saved.runId, "run-04");
    assert.equal(saved.frames.length, 10);
    assert.deepEqual(saved.losses, { gap: 8, withheld: 6, truncated: 2 });
    await page.getByRole("region", { name: "Raw output" }).focus();
    await press("End");
    assert.match(await page.innerText("#raw"), /Following/);
    await page.focus("#warnings");
    await press("Enter");
    assert.match(await pane.innerText(), /Reader link lost/);
    await press("q");
    await press("Delete");
    assert.match(await pane.innerText(), /Reader link lost/);
    await press("Escape");
    assert.equal(await active(), "warnings");
    await page.focus("#row");
    await press("Enter");
    await press("ArrowLeft");
    assert.match(await pane.innerText(), /Reader link lost/);
    await press("ArrowLeft");
    assert.match(await pane.innerText(), /Recording 04.*Running/s);
    await press("Home");
    assert.match(await pane.innerText(), /Opened recording/);
    await press("End");
    const input = page.getByRole("textbox", { name: /Command for/ });
    await input.fill("aq");
    await press("Enter");
    assert.equal(await page.evaluate(() => review.event.request.port), "demo-A");
    const select = page.getByRole("combobox");
    await select.selectOption("c");
    assert.equal(await page.evaluate(() => review.current()), false);
    assert.match(await pane.innerText(), /Local/);
    assert.doesNotMatch(await pane.innerText(), /First/);
    const local = page.getByRole("textbox", { name: "Host command" });
    assert.equal(await local.inputValue(), "");
    await local.fill("sample");
    await press("Enter");
    assert.equal(await page.evaluate(() => review.event.id), "terminal.run");
    await select.selectOption("a");
    assert.equal(await input.inputValue(), "aq");
    await page.evaluate(() => {
      dock.update({ ...fixture, revision: 2, bindings: [{ ...fixture.bindings[0], link: "lost" }] });
      dock.update(fixture);
      dock.receive({ ...fixture.serial, revision: 1, documentId: fixture.documentId, line: "Late" });
    });
    assert.match(await pane.innerText(), /Link lost/);
    assert.match(await pane.innerText(), /First/);
    assert.doesNotMatch(await pane.innerText(), /Local|Late/);
    assert.ok(await input.isDisabled());
    await checkBounds();
    const tab = page.getByRole("tab", { name: "Terminal" });
    await tab.focus();
    await press("ArrowLeft");
    await press("ArrowRight");
    assert.ok(await tab.evaluate(el => el.matches(":focus-visible") && getComputedStyle(el).outlineStyle !== "none"));
    const png = await page.screenshot();
    const height = () => page.locator("#dock section").evaluate(el => el.offsetHeight);
    await page.getByRole("separator").focus();
    await press("ArrowUp");
    assert.equal(await height(), 152);
    await press("Escape");
    assert.equal(await active(), "row");
    const events = await page.evaluate(() => window.events);
    assert.deepEqual(events.map(e => e.name), ["find", "follow", "quiet", "acknowledge", "returnToRow", "returnToRow"]);
    assert.ok(events.every(e => e.documentId === "recording" && e.revision));
    await page.setViewportSize({ width: 512, height: 384 });
    await page.evaluate(() => document.body.dataset.theme = "light");
    await press("Enter");
    await checkBounds();
    await page.getByRole("separator").focus();
    await press("ArrowUp");
    assert.equal(await height(), 144);
    await button("Exclude earlier serial lines · ERASES").click();
    assert.equal(await page.evaluate(() => review.event.request.scope), "all_ports");
    assert.match(await page.evaluate(() => review.consequence), /every port/);
    assert.ok(await page.evaluate(() => review.current() && Object.isFrozen(review.event.request)));
    await page.evaluate(() => dock.update({ ...fixture, revision: 3,
      bindings: [{ ...fixture.bindings[0], device: "replacement" },
        { ...fixture.bindings[2], link: "closed" }] }));
    await page.evaluate(() => report(2, true));
    assert.equal(await page.evaluate(() => review.current()), false);
    assert.equal(await select.inputValue(), "");
    assert.doesNotMatch(await pane.innerText(), /First/);
    await select.selectOption("c");
    await button("Reopen shell · ADMIN").click();
    assert.equal(await page.evaluate(() => review.event.id), "terminal.reopen");
    await press("a");
    assert.match(await pane.innerText(), /Reader link lost/);
    assert.match(await pane.innerText(), /Acknowledged/);
    await button("Resume").click();
    assert.equal(await page.evaluate(() => events.at(-1).minutes), 0);
    await page.evaluate(() => {
      document.dispatchEvent(new CustomEvent("openDock", {
        detail: { documentId: fixture.documentId, revision: 2, pane: "terminal" },
      }));
    });
    assert.match(await pane.innerText(), /Acknowledged/);
    await page.evaluate(() => dock.update({ ...fixture, revision: 4 }));
    await tab.click();
    await select.selectOption("a");
    await page.evaluate(() => dock.receive({ ...fixture.serial, documentId: fixture.documentId,
      revision: 4, line: "<em>fixture</em>" + "x".repeat(500) }));
    assert.match(await pane.innerText(), /<em>fixture<\/em>/);
    assert.equal(await pane.locator("em").count(), 0);
    await press("Control+f");
    await page.keyboard.type("fixture");
    await press("Enter");
    assert.match(await page.innerText("#dock"), /1 of 1/);
    await press("Escape");
    assert.equal(await active(), await tab.getAttribute("id"));
    await button("Clear").click();
    assert.doesNotMatch(await pane.innerText(), /fixture/);
    await press("Escape");
    assert.equal(await height(), 28);
    await checkBounds();
    await page.evaluate(() => { dock.destroy(); raw.destroy(); });
    await page.click("#warnings");
    assert.equal(await page.locator("#dock *").count(), 0);
    return png;
  });
  const file = process.env.DOCK_PROOF;
  if (fs.existsSync(file)) assert.ok(proof.equals(fs.readFileSync(file)), "Saved dock image differs");
  else fs.writeFileSync(file, proof, { flag: "wx" });
});
