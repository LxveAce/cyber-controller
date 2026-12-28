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
  assert.equal(commands.commands.length, 2);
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
    alerts: [{ severity: "Warning", message: "Reader link lost" }],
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
  const at = Date.now() / 1000;
  const reading = value => ({at, good_for: 30, value});
  dock.setStatus({instance: "fixture", revision: 1, at, log: reading(data.log),
    jobs: {...reading(data.tasks), complete: true}, alerts: reading(data.alerts)});
  get("row").onclick = () => dock.open("terminal", get("row"));
  get("warnings").onclick = () => document.dispatchEvent(new CustomEvent("openDock", {
    detail: { ...identity, pane: "alerts" },
  }));
  for (const sample of [data.serial, data.host]) dock.receive({ ...identity, ...sample });
}

test("offline dock keyboard, layout and focus return", async t => {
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
    assert.equal(await pane.getByRole("button").count(), 0);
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
    assert.equal(await page.evaluate(() => window.review), undefined);
    const select = page.getByRole("combobox");
    await select.selectOption("c");
    assert.match(await pane.innerText(), /Local/);
    assert.doesNotMatch(await pane.innerText(), /First/);
    const local = page.getByRole("textbox", { name: "Host command" });
    assert.equal(await local.inputValue(), "");
    await local.fill("sample");
    await press("Enter");
    assert.equal(await page.evaluate(() => review.event.id), "terminal.run");
    await select.selectOption("a");
    assert.equal(await page.evaluate(() => review.current()), false);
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
    assert.deepEqual(events.map(e => e.name), ["find", "follow", "returnToRow", "returnToRow"]);
    assert.ok(events.every(e => e.documentId === "recording" && e.revision));
    await page.setViewportSize({ width: 512, height: 384 });
    await page.evaluate(() => document.body.dataset.theme = "light");
    await press("Enter");
    await checkBounds();
    await page.getByRole("separator").focus();
    await press("ArrowUp");
    assert.equal(await height(), 144);
    const exclude = pane.getByRole("link", {name: /Exclude earlier serial lines/});
    assert.equal(await exclude.getAttribute("href"), "/work/settings/help#report-history");
    await page.evaluate(() => dock.update({ ...fixture, revision: 3,
      bindings: [{ ...fixture.bindings[0], device: "replacement" },
        { ...fixture.bindings[2], link: "closed" }] }));
    assert.equal(await page.evaluate(() => review.current()), false);
    assert.equal(await select.inputValue(), "");
    assert.doesNotMatch(await pane.innerText(), /First/);
    await select.selectOption("c");
    await button("Reopen shell · ADMIN").click();
    assert.equal(await page.evaluate(() => review.event.id), "terminal.reopen");
    await press("a");
    assert.match(await pane.innerText(), /Reader link lost/);
    await page.evaluate(() => {
      document.dispatchEvent(new CustomEvent("openDock", {
        detail: { documentId: fixture.documentId, revision: 2, pane: "terminal" },
      }));
    });
    assert.match(await pane.innerText(), /Reader link lost/);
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
  if (file) {
    if (fs.existsSync(file)) assert.ok(proof.equals(fs.readFileSync(file)), "Saved dock image differs");
    else fs.writeFileSync(file, proof, { flag: "wx" });
  }
});

const [first, second, third] = ["20261227-104500-ab12", "20261227-104733-ab12", "20261227-104733-cd34"];
const surveys = [[first, "wifi"], [second, "wifi"], [third, "bluetooth"]];
const scan = ["private scan", false, "scan", "private-target"];
const backup = ["private backup", true, "backup", "COM5"];

// The signed-in Wi-Fi page on the running clock, with its Tasks pane open.
async function tasksPage(t, work, path = "/work/scan/wifi") {
  const {open} = require("./panel-page.cjs");
  const view = await open(t, {server: "tests.workspace.tasks_shell", path,
    live: true, hasTouch: true});
  const {page, invokes} = view;
  const pane = page.locator("#dock-tab-tasks-pane");
  const arrives = async value => {
    await view.tell(value);
    const reply = page.waitForResponse(response => response.url().endsWith("/api/work/status"));
    await page.evaluate(() => document.dispatchEvent(new Event("visibilitychange")));
    await reply;
  };
  const show = async (value, words) => {
    await arrives(value);
    await page.waitForFunction(expected => JSON.stringify([...document.querySelectorAll(
      "#dock-tab-tasks-pane strong")].map(el => el.textContent)) === JSON.stringify(expected), words);
  };
  const stopped = () => invokes.filter(entry => /stop/i.test(entry.id)).map(entry => [entry.id, entry.request]);
  const settled = () => page.evaluate(() => new Promise(resolve => setTimeout(resolve, 600)));
  const finger = async () => {
    const touch = await page.context().newCDPSession(page);
    return {
      async down(target) {
        const box = await target.boundingBox();
        await touch.send("Input.dispatchTouchEvent", {type: "touchStart",
          touchPoints: [{x: box.x + box.width / 2, y: box.y + box.height / 2}]});
      },
      up: () => touch.send("Input.dispatchTouchEvent", {type: "touchEnd", touchPoints: []}),
    };
  };
  await view.tell(work);
  await page.locator("#dock-tab-tasks").tap();
  return {...view, pane, arrives, show, stopped, settled, finger};
}

test("each survey's Stop asks for its own run, whatever arrives under the finger", async t => {
  const wifi = run => "Wi-Fi survey " + run;
  const order = [wifi(first), wifi(second), "Bluetooth survey " + third, "Scan"];
  const turned = ["Bluetooth survey " + third, wifi(second), wifi(first), "Scan"];
  const rows = [scan, scan, scan, scan];
  const {page, pane, arrives, show, stopped, settled, finger, tell, errors} =
    await tasksPage(t, {rows, surveys});
  const stop = run => pane.getByRole("button", {name: "Stop " + wifi(run), exact: true});
  await show({}, order);
  assert.doesNotMatch(await page.locator("#dock").innerHTML(), /private/);
  await show({surveys: surveys.toReversed()}, turned);
  await stop(second).tap();
  await pane.getByText("Stop sent. Waiting for the task to end.").waitFor();
  assert.deepEqual(stopped(), [["wifi.stop", {runId: second}]]);
  assert.deepEqual((await tell({})).cancelled, [second]);

  // The list turns round between the touch and its click, and draws after it.
  const touch = await finger();
  await touch.down(stop(first));
  await arrives({surveys});
  await touch.up();
  await pane.getByText("Stop sent. Waiting for the task to end.").nth(1).waitFor();
  await show({}, order);
  assert.deepEqual(stopped().slice(1), [["wifi.stop", {runId: first}]]);

  // What the page can no longer stop is not stopped by a press that began before.
  for (const [change, after, back] of [
    [{surveys: surveys.slice(1)}, [wifi(second), "Bluetooth survey " + third, "Scan", "Scan"], {surveys}],
    [{role: "viewer"}, ["Wi-Fi survey", "Wi-Fi survey", "Bluetooth survey", "Scan"], {role: "operator"}],
    [{age: 60}, [], {age: 0}],
    [{fail: true}, ["Scan", "Scan", "Scan", "Scan"], {fail: false}],
  ]) {
    await touch.down(stop(first));
    await arrives(change);
    await touch.up();
    await settled();
    await show({}, after);
    if (after.length && !change.surveys) assert.equal(await pane.getByRole("button").count(), 0);
    if (change.role) assert.doesNotMatch(await pane.innerHTML(), /ab12|cd34/);
    if (change.fail) assert.match(await pane.textContent(), /More tasks may be running\./);
    if (change.age) assert.match(await pane.textContent(), /Unknown/);
    await show(back, order);
    assert.equal(stopped().length, 2, JSON.stringify(change));
  }
  assert.deepEqual(errors, []);
});

// A partner's Stop carries no run id, so only the lists between tell one partner from the next.
test("a held Stop never passes to a partner that started after its own ended", async t => {
  const {page, pane, arrives, show, stopped, settled, finger, errors} = await tasksPage(t,
    {partner: true, log: "first"}, "/work/devices/scanner-nodes");
  const stop = pane.getByRole("button", {name: "Stop Partner session", exact: true});
  await show({}, ["Partner session"]);
  const touch = await finger();
  const logged = text => page.waitForFunction(text =>
    document.querySelector("#dock-tab-log-pane").textContent === text, text);
  await touch.down(stop);
  for (const [partner, log] of [[false, "ended"], [true, "next"]]) {
    await arrives({partner, log});
    await logged(log);
  }
  await touch.up();
  await settled();
  assert.deepEqual(stopped(), []);
  // The next partner's own Stop works at once, also when the same list came twice under the finger.
  await stop.waitFor();
  await touch.down(stop);
  await arrives({log: "same"});
  await logged("same");
  const answered = page.waitForResponse(response =>
    response.request().postDataJSON()?.id === "partners.stop");
  await touch.up();
  await answered;
  assert.deepEqual(stopped(), [["partners.stop", {}]]);
  assert.deepEqual(errors, []);
});

test("a Stop drawn for a task that a whole list showed gone sends nothing", async t => {
  const {page} = await tasksPage(t, {rows: [], surveys: []});
  const sent = await page.evaluate(async () => {
    const root = document.createElement("div");
    root.id = "probe";
    document.body.append(root);
    const calls = [];
    const dock = CCDock.mount(root, {documentId: "probe", revision: 1, bindings: [],
      registry: {commands: [{id: "halt", dangerClass: ["STOP"]}], reason: () => null},
      attempt: (id, request) => { calls.push([id, request]); return {state: "done"}; }});
    const pane = root.querySelector("#probe-tab-tasks-pane");
    const partner = [{kind: "qm_hub", label: "Partner session", stop: {id: "halt", request: {}}}];
    let revision = 0;
    const list = (value, {instance = "test", ...fields} = {}) => {
      const at = Date.now() / 1000;
      dock.setStatus({instance, at, revision: ++revision, operator: true,
        jobs: {at, good_for: 30, complete: true, value, ...fields}});
    };
    const button = () => pane.querySelector("button");
    const down = () => button().dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}));
    const click = (node, detail) => node.dispatchEvent(
      new MouseEvent("click", {bubbles: true, cancelable: true, detail}));
    const free = () => new Promise(resolve => setTimeout(resolve, 1100));
    const cases = {
      "ended, then another": () => { down(); list([]); list(partner); },
      "press begun on the row of one that ended": () => { down(); list([]); down(); list(partner); },
      "another run of the app": () => { down(); list(partner, {instance: "later"}); },
      "released, and the rows drawn again": async () => {
        down();
        list([]);
        list(partner);
        root.dispatchEvent(new PointerEvent("pointerup", {bubbles: true}));
        await free();
      },
      "a button that a repaint took off the page": async () => {
        list([...partner, {kind: "scan", label: "Scan"}]);
        list([]);
        list(partner);
      },
      "a list that is not whole": () => { down(); list([], {complete: false}); list(partner); },
      "the same task": () => { down(); list(partner); },
    };
    const found = {};
    for (const [name, step] of Object.entries(cases)) {
      for (const detail of [1, 0]) {
        list(partner);
        const pressed = button();
        await step();
        const before = calls.length;
        click(pressed, detail);
        const old = calls.length - before;
        await free();
        click(button(), 0);
        (found[name] ||= []).push([old, calls.length - before - old]);
      }
    }
    dock.destroy();
    return found;
  });
  const [refused, passed] = [[[0, 1], [0, 1]], [[1, 1], [1, 1]]];
  assert.deepEqual(sent, {
    "ended, then another": refused, "press begun on the row of one that ended": refused,
    "another run of the app": refused, "released, and the rows drawn again": refused,
    "a button that a repaint took off the page": refused,
    "a list that is not whole": passed, "the same task": passed});
});

// Each way to press a control. Each gives the release of the press it began.
const pressing = (page, touch) => ({
  async mouse(target) {
    await target.hover();
    await page.mouse.down();
    return () => page.mouse.up();
  },
  async space(target) {
    await target.focus();
    await page.keyboard.down("Space");
    return () => page.keyboard.up("Space");
  },
  async finger(target) {
    await touch.down(target);
    return touch.up;
  },
});

// Each press is held past the time a list used to wait, while only the other survey changes.
test("a slow press still stops its own survey when another one changes", async t => {
  const wifi = run => "Wi-Fi survey " + run;
  const {page, pane, arrives, show, stopped, finger, errors} =
    await tasksPage(t, {rows: [scan, scan], surveys: []});
  const presses = pressing(page, await finger());
  const got = {};
  for (const [name, press] of Object.entries(presses)) {
    for (const [change, others] of Object.entries({
      none: [[second, "wifi"]], replaced: [[third, "bluetooth"]], ended: [],
    })) {
      // The other survey is above the pressed one, so its row would move were the list drawn.
      await show({surveys: [[second, "wifi"], [first, "wifi"]]}, [wifi(second), wifi(first)]);
      const before = stopped().length;
      const release = await press(pane.getByRole("button", {name: "Stop " + wifi(first), exact: true}));
      await arrives({surveys: [...others, [first, "wifi"]]});
      await page.waitForTimeout(1250);
      await release();
      await show({}, change === "none" ? [wifi(second), wifi(first)]
        : change === "ended" ? [wifi(first), "Scan"] : ["Bluetooth survey " + third, wifi(first)]);
      got[name + " " + change] = stopped().slice(before);
    }
  }
  const own = [["wifi.stop", {runId: first}]];
  assert.deepEqual(got, Object.fromEntries(Object.keys(got).map(name => [name, own])));
  assert.deepEqual(errors, []);
});

test("a held press keeps no port, run or Stop on the list once operator access is lost", async t => {
  const wifi = "Wi-Fi survey " + first;
  const {page, pane, show, stopped, settled, finger, errors} = await tasksPage(t,
    {rows: [backup, scan], surveys: surveys.slice(0, 1)});
  for (const press of Object.values(pressing(page, await finger()))) {
    await show({role: "operator"}, ["Backup of COM5", wifi]);
    const release = await press(pane.getByRole("button", {name: "Stop " + wifi, exact: true}));
    await show({role: "viewer"}, ["Backup", "Wi-Fi survey"]);
    assert.equal(await pane.getByRole("button").count(), 0);
    assert.doesNotMatch(await pane.innerHTML(), /COM5|ab12/);
    await release();
    await settled();
  }
  assert.deepEqual(stopped(), []);
  assert.deepEqual(errors, []);
});

test("a press left behind in another window does not keep the list waiting", async t => {
  const wifi = run => "Wi-Fi survey " + run;
  const {page, pane, show, stopped, finger, errors} = await tasksPage(t,
    {rows: [scan, scan], surveys: []});
  const {mouse, space} = pressing(page, await finger());
  for (const press of [mouse, space]) {
    await show({role: "operator", surveys: surveys.slice(0, 2)}, [wifi(first), wifi(second)]);
    await press(pane.getByRole("button", {name: "Stop " + wifi(second), exact: true}));
    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await show({surveys: surveys.slice(1, 2)}, [wifi(second), "Scan"]);
    await show({role: "viewer"}, ["Wi-Fi survey", "Scan"]);
    assert.doesNotMatch(await pane.innerHTML(), /ab12/);
  }
  assert.deepEqual(stopped(), []);
  assert.deepEqual(errors, []);
});

test("the list waits for a press only as long as a reading is good for", async t => {
  const {page} = await tasksPage(t, {rows: [], surveys: []});
  const drawn = await page.evaluate(async () => {
    const root = document.createElement("div");
    document.body.append(root);
    const dock = CCDock.mount(root, {documentId: "probe", revision: 1, bindings: [],
      registry: {commands: [{id: "halt", dangerClass: ["STOP"]}], reason: () => null}});
    let revision = 0;
    const list = label => {
      const at = Date.now() / 1000;
      dock.setStatus({instance: "test", at, revision: ++revision, operator: true, jobs: {at, good_for: 2, complete: true,
        value: [{kind: "scan", label, stop: {id: "halt", request: {runId: label}}}]}});
    };
    const seen = [];
    const wait = async ms => {
      await new Promise(resolve => setTimeout(resolve, ms));
      seen.push(root.querySelector("strong")?.textContent);
    };
    list("one");
    // No release ever comes.
    root.querySelector("strong + span + button").dispatchEvent(new PointerEvent("pointerdown", {bubbles: true}));
    await wait(1000);
    list("two");
    await wait(300);
    await wait(1200);
    dock.destroy();
    return seen;
  });
  assert.deepEqual(drawn, ["one", "one", "two"]);
});

test("a click on another control than the press began on does nothing", async t => {
  const {page, pane, show, stopped, settled} = await tasksPage(t,
    {rows: [scan, scan], surveys: surveys.slice(0, 2)});
  await show({}, ["Wi-Fi survey " + first, "Wi-Fi survey " + second]);
  await pane.evaluate(node => {
    const [one, two] = node.querySelectorAll("button");
    const event = (type, detail) => new PointerEvent(type, {bubbles: true, cancelable: true, detail});
    one.dispatchEvent(event("pointerdown", 0));
    two.dispatchEvent(event("click", 1));
    node.querySelector("a").dispatchEvent(event("click", 1));
  });
  await settled();
  assert.match(page.url(), /\/work\/scan\/wifi$/);
  assert.deepEqual(stopped(), []);
});

test("a task's title opens its page by keyboard and by touch", async t => {
  const words = ["Backup of COM5", "Wi-Fi survey " + first, "Wi-Fi survey " + second, "Scan"];
  const {page, pane, show, invokes, errors} = await tasksPage(t,
    {rows: [backup, scan, scan, scan], surveys: surveys.slice(0, 2)});
  const link = pane.getByRole("link", {name: words[0], exact: true});
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    for (const size of ["normal", "largest"]) {
      await show({}, words);
      await page.locator("#workspace").evaluate((node, value) => node.dataset.textSize = value, size);
      assert.equal(await link.getAttribute("href"), "/work/devices/firmware");
      assert.equal(await pane.getByRole("link").count(), 3);
      if (process.env.TASKS_PROOF) {
        await page.screenshot({path: path.join(process.env.TASKS_PROOF, width + "-" + size + "-tasks.png")});
      }
      const wide = await pane.evaluate(node => [node.scrollWidth <= node.clientWidth,
        document.documentElement.scrollWidth <= innerWidth]);
      assert.deepEqual(wide, [true, true]);
      await pane.focus();
      await page.keyboard.press("Tab");
      assert.ok(await link.evaluate(node => node === document.activeElement && node.matches(":focus-visible")));
      // A poll that brings the same list leaves the link where the keyboard is.
      await page.waitForResponse(response => response.url().endsWith("/api/work/status"), {timeout: 15000});
      await show({}, words);
      const sent = invokes.length;
      await page.keyboard.press("Enter");
      await page.waitForURL("**/work/devices/firmware");
      await page.goBack();
      await page.locator("#dock-tab-tasks").tap();
      await show({}, words);
      await link.tap();
      await page.waitForURL("**/work/devices/firmware");
      assert.ok(invokes.slice(sent).every(entry => !/backup|stop|start/i.test(entry.id)),
        JSON.stringify(invokes.slice(sent).map(entry => entry.id)));
      await page.goBack();
      await page.locator("#dock-tab-tasks").tap();
    }
  }
  assert.deepEqual(errors, []);
});

test("a title is a link only where the catalogue has its page and the router opens it", async t => {
  const {page} = await tasksPage(t, {rows: [], surveys: []});
  const drawn = await page.evaluate(() => {
    const root = document.createElement("div");
    document.body.append(root);
    const manifest = {stages: [{id: "devices", pages: [{slug: "firmware"}, {slug: "older"}, {slug: "refused"}]}]};
    const router = {resolve(address) {
      if (address.endsWith("refused")) throw new Error("Unavailable");
      return {href: address, fallback: address.endsWith("older") ? "/reform#older" : undefined};
    }};
    const at = Date.now() / 1000;
    const value = ["firmware", "older", "refused", "missing", null]
      .map(page => ({kind: "work", label: String(page), page}));
    const show = context => {
      const dock = CCDock.mount(root, {documentId: "probe", revision: 1, bindings: [], ...context});
      dock.setStatus({instance: "test", at, revision: 1, jobs: {at, good_for: 30, complete: true, value}});
      const found = [...root.querySelectorAll("strong")].map(el => [el.textContent,
        el.closest("a")?.getAttribute("href") || null]);
      dock.destroy();
      return found;
    };
    return [show({manifest, router}), show({})];
  });
  const plain = ["firmware", "older", "refused", "missing", "null"].map(name => [name, null]);
  assert.deepEqual(drawn, [[["firmware", "/work/devices/firmware"], ["older", "/reform#older"],
    ...plain.slice(2)], plain]);
});
