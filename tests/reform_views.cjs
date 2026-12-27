const fs = require("node:fs");
const path = require("node:path");

const web = path.join(__dirname, "../src/ui/web");
const include = /{%\s*include\s+['"]([^'"]+)['"]\s*%}/g;
const script = /<script\b[^>]*filename=['"]([^'"]+\.js)['"]/g;

function template(root = path.join(web, "templates")) {
  const seen = new Set();
  function expand(name) {
    if (seen.has(name)) throw new Error("Repeated or cyclic include " + name);
    seen.add(name);
    return fs.readFileSync(path.join(root, name), "utf8").replace(include, (_, file) => expand(file));
  }
  return expand("reform.html");
}

function scripts() {
  const files = new Map();
  for (const [, name] of template().matchAll(script)) {
    if (files.has(name)) throw new Error("Repeated script " + name);
    files.set(name, fs.readFileSync(path.join(web, "static", name), "utf8"));
  }
  return files;
}

function source() {
  return [...scripts()]
    .filter(([name]) => name === "reform.js" || name.startsWith("views/"))
    .map(([, text]) => text).join("\n");
}

function devicePanels() {
  const files = scripts();
  const gate = files.get("views/device-gate.js");
  const identify = files.get("views/device-identify.js");
  return gate.slice(0, gate.indexOf("  Object.assign(ctx,")) +
    identify.slice(identify.indexOf("  function connectionText("));
}

module.exports = { template, scripts, source, devicePanels };

if (require.main === module) {
  const assert = require("node:assert/strict");
  const vm = require("node:vm");
  const files = scripts();
  const views = [...files.keys()].filter(name => name.startsWith("views/"));

  function boot(username) {
    const events = [], nodes = new Map(), listeners = {}, acks = [], timers = [];
    let shared;
    const element = id => ({
      id, getAttribute: () => null, matches: () => false,
      dataset: {}, style: {}, value: "", textContent: "", options: [],
      classList: { contains: () => false, toggle() {}, add() {}, remove() {} },
      addEventListener() {}, setAttribute() {}, removeAttribute() {},
      appendChild: child => child, insertBefore: child => child,
      querySelectorAll: () => [], querySelector: () => null,
      focus() { document.activeElement = this; events.push("focus " + id); },
    });
    const document = {
      getElementById(id) {
        if (!nodes.has(id)) nodes.set(id, element(id));
        return nodes.get(id);
      },
      // A view may build its own controls; they are never looked up by id.
      createElement: () => element(""),
      querySelector: () => null, querySelectorAll: () => [],
      addEventListener(type, fn, capture) { listeners[capture ? "capture " + type : type] = fn; },
    };
    const location = {
      username, origin: "https://example.test", pathname: "/reform", search: "?x", hash: "#device",
      replace(url) { events.push(url); },
    };
    const context = vm.createContext({
      document, location,
      addEventListener() {}, matchMedia: () => ({addEventListener() {}}),
      MutationObserver: class { observe() {} disconnect() {} },
      fetch(url) { events.push(url); return new Promise(() => {}); },
      setTimeout(fn, delay) { events.push(delay); timers.push(fn); return 1; },
      clearTimeout() { events.push("cancel"); },
      io() {
        events.push("socket");
        return {
          on(type, fn) { events.push("on " + type); listeners[type] = fn; },
          timeout() { return this; },
          emit(type, data, ack) {
            events.push(type + " " + data.port);
            if (ack) acks.push(reply => ack(null, reply));
          },
        };
      },
      CCUpdatesTransport: {create() {}}, CCUpdatesCard: {create: () => ({ start() {} })},
      CCTargetSelection: { mount: () => ({}) },
      CCTargetSnapshots: { create: () => ({ refresh() { events.push("targets"); } }) },
      CCBLEReports: { create: () => ({}) }, CCBLEHistory: { create: () => ({}) },
    });
    context.window = context;
    // The firmware view reads its result display when it starts, so the page has to load that file.
    for (const name of ["firmware_end.js", ...views]) {
      assert.ok(files.has(name), "The page does not load " + name);
      vm.runInContext(files.get(name), context, { filename: name });
    }
    assert.deepEqual(events, []);
    for (const name of views) {
      const key = path.basename(name, ".js");
      const factory = context.CCViews[key];
      context.CCViews[key] = ctx => {
        if (!shared) shared = ctx;
        assert.equal(ctx, shared);
        events.push(key);
        return factory(ctx);
      };
    }
    vm.runInContext(files.get("reform.js"), context, { filename: "reform.js" });
    return { events, listeners, document, shared, acks, timers };
  }

  assert.deepEqual(boot("user").events, ["https://example.test/reform?x#device"]);
  const { events, listeners, document, shared, acks, timers } = boot("");
  for (const name of views) assert.equal(events.filter(x => x === path.basename(name, ".js")).length, 1, name);
  for (const event of ["socket", "on connect", "on serial_output", "on safety_changed", 5000, "targets"]) {
    assert.equal(events.filter(x => x === event).length, 1, event);
  }
  assert.ok(events.includes("focus first-run-text"));
  listeners["capture keydown"]({ key: "Tab", preventDefault() {} });
  assert.equal(events.at(-1), "focus first-run-accept");
  assert.ok(events.indexOf("settings") < events.indexOf("first-run"));
  assert.ok(events.indexOf("first-run") < events.indexOf("navigation"));
  assert.equal(typeof shared.settingsWriteFeedback, "function");
  const pane = document.getElementById("dash-term");
  shared.bindTerminal("test", pane);
  shared.bindTerminal("test", pane);
  assert.equal(events.filter(x => x === "subscribe_serial test").length, 1);
  listeners.connect();
  assert.equal(events.filter(x => x === "subscribe_serial test").length, 2);
  shared.unbindTerminalEl(pane);
  listeners.connect();
  assert.equal(events.filter(x => x === "subscribe_serial test").length, 2);
  // The app sends a board's lines only to a socket whose subscription it took. One turned away
  // for the request limit is asked again while a terminal still shows the port, and only then.
  const asked = port => events.filter(x => x === "subscribe_serial " + port).length;
  shared.bindTerminal("limited", pane);
  acks.at(-1)({ port: "limited", following: false, reason: "limited" });
  assert.equal(events.at(-1), 2000);
  listeners.serial_open({ port: "limited" });
  shared.resubscribeSubscription("limited");
  assert.equal(asked("limited"), 1);
  timers.at(-1)();
  assert.equal(asked("limited"), 2);
  acks.at(-1)({ port: "limited", following: true });
  assert.equal(events.at(-1), "subscribe_serial limited");
  shared.unbindTerminalEl(pane);
  shared.bindTerminal("gone", pane);
  acks.at(-1)({ port: "gone", following: false, reason: "limited" });
  shared.unbindTerminalEl(pane);
  timers.at(-1)();
  assert.equal(asked("gone"), 1);
  shared.bindTerminal("absent", pane);
  acks.at(-1)({ port: "absent", following: false, reason: "not-connected" });
  assert.equal(events.at(-1), "subscribe_serial absent");
  shared.unbindTerminalEl(pane);
  for (const reply of [null, { reason: "signed-out" }, { reason: "stale" }, { reason: "other" }]) {
    const port = reply?.reason || "empty";
    shared.bindTerminal(port, pane);
    acks.at(-1)(reply);
    assert.equal(asked(port), 1);
    listeners.serial_open({ port });
    assert.equal(asked(port), 2);
    acks.at(-1)({ port, following: true });
    shared.resubscribeSubscription(port);
    assert.equal(asked(port), 2);
    shared.unbindTerminalEl(pane);
  }
  shared.bindTerminal("early", pane);
  shared.resubscribeSubscription("early");
  assert.equal(asked("early"), 1);
  acks.at(-1)(null);
  assert.equal(asked("early"), 2);
  shared.unbindTerminalEl(pane);
  document.hidden = true;
  listeners.visibilitychange();
  assert.equal(events.at(-1), "cancel");
}
