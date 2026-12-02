/* Pro / Simple depth: Ctrl+M toggles it and the choice is stored through /api/settings.
 * Drives the real reform.js depth block in a vm context with a stub DOM.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../src/ui/web/static/reform.js"), "utf8");
const feedback = source.slice(source.indexOf("  function settingsWriteFeedback("),
  source.indexOf("  (function firstRunNotice()"));
const start = source.indexOf('document.querySelectorAll("#depth button").forEach');
const endMarker = "});   // Ctrl+M";
const end = source.indexOf(endMarker, start);
assert(start >= 0 && end > start, "depth block markers not found");
const block = source.slice(start, end + endMarker.length);
const settingsStart = source.indexOf("// Every chip is a keyboard-operable switch");
const resetAnchor = source.indexOf('setStatus("reset failed"', settingsStart);
const settingsEnd = source.indexOf("\n    });", resetAnchor) + "\n    });".length;
assert(settingsStart >= 0 && resetAnchor > settingsStart && settingsEnd > resetAnchor);
const settingsBlock = source.slice(settingsStart, settingsEnd);

function makeEl() {
  const handlers = {}, attrs = {};
  return {
    value: "", textContent: "", hidden: false, disabled: false, style: {},
    addEventListener(type, fn) { (handlers[type] ||= []).push(fn); },
    fire(type) { (handlers[type] || []).forEach(fn => fn({ key: "", preventDefault() {} })); },
    getAttribute(name) { return attrs[name] || null; },
    setAttribute(name, value) { attrs[name] = String(value); },
    matches() { return true; },
  };
}

function setup(storedMode) {
  const posts = [], keyHandlers = [], depthHandlers = [];
  function button(mode, on) {
    const classes = new Set(on ? ["on"] : []), attrs = {};
    const b = {
      dataset: { depth: mode },
      classList: { contains: c => classes.has(c), toggle(c, v) { if (v) classes.add(c); else classes.delete(c); } },
      setAttribute(k, v) { attrs[k] = String(v); },
      getAttribute(k) { return attrs[k]; },
      click() { depthHandlers.forEach(fn => fn({ target: { closest: () => b } })); },
    };
    return b;
  }
  const simple = storedMode === "simple";
  const pro = button("pro", !simple), simpleBtn = button("simple", simple);
  const appClasses = new Set(simple ? ["pro-hidden"] : []);
  const firstRun = { hidden: true };
  const els = {
    depth: { addEventListener(type, fn) { if (type === "click") depthHandlers.push(fn); } },
    app: { classList: { contains: c => appClasses.has(c), toggle(c, v) { if (v) appClasses.add(c); else appClasses.delete(c); } } },
    "first-run": firstRun,
    "set-status": Object.assign(makeEl(), { innerHTML: "untouched" }),
  };
  const document = {
    getElementById(id) { return els[id] || (els[id] = makeEl()); },
    querySelectorAll(selector) { return selector === "#depth button" ? [pro, simpleBtn] : []; },
    querySelector(selector) {
      if (selector === "#depth button:not(.on)") return pro.classList.contains("on") ? simpleBtn : pro;
      const wanted = /data-depth="(\w+)"/.exec(selector);
      return wanted ? (wanted[1] === "simple" ? simpleBtn : pro) : null;
    },
    addEventListener(type, fn) { if (type === "keydown") keyHandlers.push(fn); },
  };
  const ctx = vm.createContext({
    document,
    window: { confirm() { return true; } },
    getJSON() { return Promise.resolve({ ok: true, settings: {
      serial: { default_baud: 115200 }, flash: { flash_baud: null },
      interface: { mode: storedMode, theme: "dark" }, updates: { enabled: true },
      safety: { confirm_dangerous: true, suppress_all_warnings: false, identify_on_connect: false },
      security: { secure_container: false }, vault: { dir: "/data/vault" }, uploads: { wigle_token_set: false },
    } }); },
    chipOn(el) { return !!el._on; },
    setChip(el, on) { el._on = !!on; },
    setSelect(el, value) { el.value = String(value); },
    // The body is built inside the vm realm; copy it so deepEqual compares plain host objects.
    postJSON(url, body) { posts.push({ url, body: JSON.parse(JSON.stringify(body)) }); return Promise.resolve({ ok: true }); },
  });
  vm.runInContext(feedback, ctx);
  vm.runInContext(block, ctx);
  function key(name, mods) {
    const event = Object.assign({ key: name, ctrlKey: false, altKey: false, shiftKey: false, metaKey: false,
      prevented: false, preventDefault() { this.prevented = true; } }, mods || {});
    keyHandlers.forEach(fn => fn(event));
    return event;
  }
  return {
    posts, key, firstRun, pro, simple: simpleBtn, ctx, els,
    mode() { return appClasses.has("pro-hidden") ? "simple" : "pro"; },
  };
}

test("Ctrl+M switches depth and stores each choice", () => {
  const f = setup("pro");
  const first = f.key("m", { ctrlKey: true });
  assert.equal(first.prevented, true);
  assert.equal(f.mode(), "simple");
  assert.equal(f.simple.getAttribute("aria-pressed"), "true");
  assert.equal(f.pro.getAttribute("aria-pressed"), "false");
  f.key("M", { ctrlKey: true });                      // Caps Lock reports an upper-case key
  assert.equal(f.mode(), "pro");
  assert.deepEqual(f.posts, [
    { url: "/api/settings", body: { interface: { mode: "simple" } } },
    { url: "/api/settings", body: { interface: { mode: "pro" } } },
  ]);
});

test("a clean depth switch leaves the Settings status as it was", async () => {
  const f = setup("pro");
  vm.runInContext(settingsBlock, f.ctx);
  for (let i = 0; i < 8; i++) await Promise.resolve();
  f.simple.click();
  for (let i = 0; i < 8; i++) await Promise.resolve();
  f.ctx.document.getElementById("set-serial-baud").fire("change");
  assert.equal(f.els["set-status"].textContent, "");
});

test("a depth change held for this run warns in the Settings status", async () => {
  const f = setup("pro");
  const problem = "Could not write <b>settings.json</b>.";
  f.ctx.postJSON = (url, body) => Promise.resolve({ ok: true, run_only: true, problem });
  f.simple.click();
  for (let i = 0; i < 8; i++) await Promise.resolve();
  assert.equal(f.els["set-status"].textContent,
    "In use now, but not written to disk. This change will be lost when the app closes. " + problem);
  assert.equal(f.els["set-status"].style.color, "var(--red)");
  assert.equal(f.els["set-status"].innerHTML, "untouched");
});

test("other keys and other modifier combinations do nothing", () => {
  const f = setup("pro");
  for (const [name, mods] of [["m", {}], ["m", { ctrlKey: true, shiftKey: true }], ["m", { ctrlKey: true, altKey: true }],
    ["m", { metaKey: true }], ["n", { ctrlKey: true }], ["Enter", { ctrlKey: true }]]) {
    assert.equal(f.key(name, mods).prevented, false);
  }
  assert.equal(f.mode(), "pro");
  assert.deepEqual(f.posts, []);
});

test("Ctrl+M is ignored while the first-run notice is open", () => {
  const f = setup("pro");
  f.firstRun.hidden = false;
  f.key("m", { ctrlKey: true });
  assert.equal(f.mode(), "pro");
  assert.deepEqual(f.posts, []);
});

test("clicking a depth button stores it, and clicking the active one stores nothing", () => {
  const f = setup("pro");
  f.pro.click();
  assert.deepEqual(f.posts, []);
  f.simple.click();
  assert.equal(f.mode(), "simple");
  assert.deepEqual(f.posts, [{ url: "/api/settings", body: { interface: { mode: "simple" } } }]);
  f.simple.click();
  assert.equal(f.posts.length, 1);
});

test("showing a stored depth changes the view without saving it again", () => {
  const f = setup("pro");
  f.ctx.setDepth("simple");
  assert.equal(f.mode(), "simple");
  f.ctx.setDepth("simple");
  f.ctx.setDepth("something else");                  // anything but simple is Pro
  assert.equal(f.mode(), "pro");
  assert.deepEqual(f.posts, []);
  f.key("m", { ctrlKey: true });                     // the next real change is saved against what is stored
  assert.deepEqual(f.posts, [{ url: "/api/settings", body: { interface: { mode: "simple" } } }]);
});

test("a page rendered in Simple toggles back to Pro on the first Ctrl+M", () => {
  const f = setup("simple");
  assert.equal(f.simple.getAttribute("aria-pressed"), "true");
  f.key("m", { ctrlKey: true });
  assert.equal(f.mode(), "pro");
  assert.deepEqual(f.posts, [{ url: "/api/settings", body: { interface: { mode: "pro" } } }]);
});
