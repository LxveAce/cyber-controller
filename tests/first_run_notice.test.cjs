/* First-run notice: drives the real reform.js block in a vm context with a stub DOM.
 * The server renders the notice open when it is due, so the script never asks. Covered here: it
 * holds keyboard focus while open, no key dismisses it, and Accept stores the answer, shows the
 * page to assistive technology again and gives focus to the rail.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../src/ui/web/static/reform.js"), "utf8");
const feedback = source.slice(source.indexOf("  function settingsWriteFeedback("),
  source.indexOf("  (function firstRunNotice()"));
const start = source.indexOf("(function firstRunNotice() {");
const endMarker = "})();   // firstRunNotice";
const end = source.indexOf(endMarker, start);
assert(start >= 0 && end > start, "first-run block markers not found");
const block = source.slice(start, end + endMarker.length);

function makeEl(name) {
  const attrs = {}, handlers = {};
  return {
    name, hidden: false, disabled: false, textContent: "", children: [], style: {},
    appendChild(child) { this.children.push(child); },
    addEventListener(t, fn) { (handlers[t] = handlers[t] || []).push(fn); },
    getAttribute(k) { return (k in attrs) ? attrs[k] : null; },
    setAttribute(k, v) { attrs[k] = String(v); },
    removeAttribute(k) { delete attrs[k]; },
    hasAttribute(k) { return k in attrs; },
    fire(t, event) { (handlers[t] || []).forEach(function (fn) { fn(event || {}); }); },
  };
}

function setup(due) {
  const calls = [], keyHandlers = [];
  const els = {
    "first-run": makeEl("overlay"), "first-run-text": makeEl("text"), "first-run-accept": makeEl("accept"),
    "first-run-status": makeEl("status"), app: makeEl("app"),
    rail: makeEl("rail"), "rail-menu": makeEl("menu"), "set-status": makeEl("settings-status"),
  };
  els["first-run"].hidden = !due;
  if (due) els.app.setAttribute("aria-hidden", "true");   // as the template renders it
  const railTab = makeEl("rail-tab"), body = makeEl("body");
  const document = {
    body, activeElement: body,
    getElementById(id) { return els[id] || null; },
    querySelector(selector) { return selector === "#rail .navitem.on" ? railTab : null; },
    addEventListener(type, fn, capture) { if (type === "keydown") keyHandlers.push({ fn, capture }); },
    removeEventListener(type, fn) {
      const at = keyHandlers.findIndex(function (h) { return h.fn === fn; });
      if (at >= 0) keyHandlers.splice(at, 1);
    },
  };
  for (const el of [...Object.values(els), railTab, body]) el.focus = function () { document.activeElement = el; };
  const ctx = vm.createContext({
    document,
    postJSON(url, body) { return new Promise(function (res, rej) { calls.push({ url, body, type: "post", res, rej }); }); },
  });
  vm.runInContext(feedback, ctx);
  vm.runInContext(block, ctx);
  function key(name, shiftKey) {
    const event = { key: name, shiftKey: !!shiftKey, prevented: false, preventDefault() { this.prevented = true; } };
    keyHandlers.slice().forEach(function (h) { h.fn(event); });
    return event;
  }
  return { els, calls, document, railTab, keyHandlers, key };
}
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

test("a page rendered without the notice is left alone", () => {
  const f = setup(false);
  assert.equal(f.els["first-run"].hidden, true);
  assert.equal(f.keyHandlers.length, 0);
  assert.equal(f.document.activeElement, f.document.body);
  assert.equal(f.calls.length, 0);
});

test("a page rendered with the notice open takes focus and asks the server nothing", () => {
  const f = setup(true);
  assert.equal(f.els["first-run"].hidden, false);
  assert.equal(f.document.activeElement, f.els["first-run-text"]);
  assert.equal(f.keyHandlers.length, 1);
  assert.equal(f.keyHandlers[0].capture, true);
  assert.equal(f.calls.length, 0);
});

test("Tab and Shift+Tab stay inside the dialog and other keys are left alone", async () => {
  const f = setup(true);
  const text = f.els["first-run-text"], accept = f.els["first-run-accept"];
  assert.equal(f.key("Tab").prevented, true);
  assert.equal(f.document.activeElement, accept);
  f.key("Tab");
  assert.equal(f.document.activeElement, text);
  f.key("Tab", true);
  assert.equal(f.document.activeElement, accept);
  f.key("Tab", true);
  assert.equal(f.document.activeElement, text);
  f.document.activeElement = f.railTab;                // focus pulled outside by a script or a click
  f.key("Tab");
  assert.ok([text, accept].includes(f.document.activeElement));
  for (const name of ["Escape", "Enter", " ", "ArrowDown"]) {
    assert.equal(f.key(name).prevented, false);
    assert.equal(f.els["first-run"].hidden, false, name + " must not dismiss the notice");
  }
});

test("Accept stores the acknowledgement, closes the dialog and gives focus to the rail", async () => {
  const f = setup(true);
  f.els["first-run-accept"].fire("click");
  assert.equal(f.els["first-run-accept"].disabled, true);
  await flush();
  const post = f.calls.find(c => c.type === "post");
  assert.equal(post.url, "/api/first-run");
  assert.equal(f.els["first-run"].hidden, false, "it stays open until the server confirms");
  post.res({ due: false });
  await flush();
  assert.equal(f.els["first-run"].hidden, true);
  assert.equal(f.els.app.hasAttribute("aria-hidden"), false);
  assert.equal(f.keyHandlers.length, 0);
  assert.equal(f.document.activeElement, f.railTab);
});

test("a clean acceptance leaves the Settings status as it was", async () => {
  const f = setup(true);
  f.els["first-run-accept"].fire("click");
  f.calls[0].res({ due: false });
  await flush();
  assert.equal(f.els["first-run"].hidden, true);
  assert.equal(f.els["set-status"].textContent, "");
});

test("a run-only acceptance closes the notice and warns in Settings as text", async () => {
  const f = setup(true);
  const problem = "Could not write <img src=x> in settings.json.";
  f.els["set-status"].innerHTML = "untouched";
  f.els["first-run-accept"].fire("click");
  f.calls[0].res({ due: false, run_only: true, problem });
  await flush();
  assert.equal(f.els["first-run"].hidden, true);
  assert.equal(f.els["set-status"].textContent,
    "In use now, but not written to disk. This change will be lost when the app closes. " + problem);
  assert.equal(f.els["set-status"].style.color, "var(--red)");
  assert.equal(f.els["set-status"].innerHTML, "untouched");
});

test("a failed save keeps the dialog open, says so and lets the user try again", async () => {
  const f = setup(true);
  const accept = f.els["first-run-accept"];
  accept.fire("click");
  await flush();
  f.calls.find(c => c.type === "post").rej(500);
  await flush();
  assert.equal(f.els["first-run"].hidden, false);
  assert.equal(accept.disabled, false);
  assert.match(f.els["first-run-status"].textContent, /Could not save/);
  assert.equal(f.keyHandlers.length, 1);
  accept.fire("click");
  await flush();
  assert.equal(f.calls.filter(c => c.type === "post").length, 2);
});
