/* The Settings folder picker needs the desktop bridge.
 * A stub supplies the bridge callbacks so the tests
 * can run without opening a window or using the network.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path"), vm = require("node:vm");

const views = require("./reform_views.cjs");
const source = views.source(), markup = views.template();
const feedback = source.slice(source.indexOf("  function settingsWriteFeedback("),
  source.indexOf("  // ── SETTINGS:"));
const start = source.indexOf("// Every chip is a keyboard-operable switch");
const end = source.indexOf("    // Updates card", start);
assert(start >= 0 && end > start, "settings block markers not found");
const block = source.slice(start, end);

function makeEl() {
  return {
    value: "", textContent: "", hidden: false, disabled: false, _on: false, _attrs: {}, _h: {}, style: {},
    addEventListener(t, fn) { (this._h[t] = this._h[t] || []).push(fn); },
    getAttribute(k) { return (k in this._attrs) ? this._attrs[k] : null; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    matches() { return true; },
    fire(t) { (this._h[t] || []).forEach(function (fn) { fn({ key: "", preventDefault() {} }); }); },
  };
}

// Each bridge slot takes the callback last.
function folderBridge() {
  const asked = [];
  return { asked, pickFolder(kind, current, answer) { asked.push({ kind, current, answer }); } };
}

function setup(bridge) {
  const els = {}, calls = [], listeners = {};
  const document = { getElementById(id) { return els[id] || (els[id] = makeEl()); } };
  const window = {
    confirm() { return true; },
    addEventListener(t, fn) { (listeners[t] = listeners[t] || []).push(fn); },
  };
  if (bridge) window.ccbridge = bridge;
  const ctx = vm.createContext({
    document, window,
    getJSON(url) { return new Promise(function (res, rej) { calls.push({ url, type: "get", res, rej }); }); },
    postJSON(url, body) { return new Promise(function (res, rej) { calls.push({ url, body, type: "post", res, rej }); }); },
    chipOn(el) { return !!(el && el._on); },
    setChip(el, on) { if (el) el._on = !!on; },
    setSelect(el, val) { if (el) el.value = String(val); },
    setDepth() {},
  });
  vm.runInContext(feedback, ctx);
  vm.runInContext(block, ctx);
  return {
    window,
    el(id) { return document.getElementById(id); },
    status() { return els["set-status"].textContent; },
    posts() { return calls.filter(function (c) { return c.type === "post"; }); },
    load(reply) { calls[0].res(reply); },
    ready() { (listeners["ccbridge-ready"] || []).forEach(function (fn) { fn(); }); },
  };
}

function settings(vaultDir) {
  return {
    ok: true,
    settings: {
      serial: { default_baud: 115200 }, flash: { flash_baud: null }, interface: { mode: "pro", theme: "dark" },
      updates: { enabled: true }, safety: { confirm_dangerous: true, suppress_all_warnings: false, identify_on_connect: false },
      security: { secure_container: false }, vault: { dir: vaultDir }, uploads: { wigle_token_set: false },
    },
  };
}
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

async function loaded(bridge) {
  const f = setup(bridge);
  f.load(settings("/data/vault"));
  await flush();
  return f;
}

async function saved(f, vaultDir) {
  f.el("set-save").fire("click");
  await flush();
  const post = f.posts()[f.posts().length - 1];
  post.res(settings(vaultDir));
  await flush();
  return post;
}

test("the button is out of the page until a bridge with a folder dialog is there", async () => {
  assert.match(markup, /<button[^>]*id="set-vault-browse"[^>]*\shidden[\s>]/,
    "the template leaves the button out for a browser");

  const browser = await loaded(null);
  assert.equal(browser.el("set-vault-browse").hidden, true);

  // A bridge that only picks files has no folder dialog to offer.
  const filesOnly = await loaded({ pick() {} });
  assert.equal(filesOnly.el("set-vault-browse").hidden, true);

  const early = await loaded(folderBridge());
  assert.equal(early.el("set-vault-browse").hidden, false);

  const late = await loaded(null);
  late.window.ccbridge = folderBridge();
  late.ready();
  assert.equal(late.el("set-vault-browse").hidden, false);
});

test("without a bridge the typed folder is still what Save sends", async () => {
  const f = await loaded(null);
  f.el("set-vault-browse").fire("click");
  assert.equal(f.el("set-vault-dir").value, "/data/vault");
  f.el("set-vault-dir").value = "/typed/vault";
  f.el("set-vault-dir").fire("input");
  const post = await saved(f, "/typed/vault");
  assert.equal(post.body.vault.dir, "/typed/vault");
});

test("the dialog is asked for the vault folder, starting from what the field holds", async () => {
  const bridge = folderBridge();
  const f = await loaded(bridge);
  f.el("set-vault-browse").fire("click");
  assert.equal(bridge.asked.length, 1);
  assert.equal(bridge.asked[0].kind, "firmware_vault");
  assert.equal(bridge.asked[0].current, "/data/vault");
});

test("a chosen folder is an edit: nothing is sent until Save, and Discard takes it back", async () => {
  const bridge = folderBridge();
  const f = await loaded(bridge);
  await saved(f, "/data/vault");
  assert.equal(f.status(), "saved ✓");

  f.el("set-vault-browse").fire("click");
  bridge.asked[0].answer("/picked/vault");
  assert.equal(f.el("set-vault-dir").value, "/picked/vault");
  assert.equal(f.status(), "", "a saved confirmation does not outlive the edit");
  assert.equal(f.posts().length, 1, "choosing a folder saves nothing by itself");

  f.el("set-discard").fire("click");
  assert.equal(f.el("set-vault-dir").value, "/data/vault");
  assert.equal(f.status(), "Edits discarded.");

  f.el("set-vault-browse").fire("click");
  bridge.asked[1].answer("/picked/vault");
  const post = await saved(f, "/picked/vault");
  assert.equal(post.body.vault.dir, "/picked/vault");
  assert.equal(f.el("set-vault-dir").value, "/picked/vault");
});

test("cancelling the dialog changes nothing", async () => {
  const bridge = folderBridge();
  const f = await loaded(bridge);
  await saved(f, "/data/vault");

  f.el("set-vault-browse").fire("click");
  for (const nothing of ["", null, undefined]) bridge.asked[0].answer(nothing);
  assert.equal(f.el("set-vault-dir").value, "/data/vault");
  assert.equal(f.status(), "saved ✓");
  assert.equal(f.posts().length, 1);
});

test("the dialog does not open while the settings are loading or being saved", async () => {
  const bridge = folderBridge();
  const f = setup(bridge);
  assert.equal(f.el("set-vault-browse").disabled, true);
  f.el("set-vault-browse").fire("click");
  assert.equal(bridge.asked.length, 0);

  f.load(settings("/data/vault"));
  await flush();
  assert.equal(f.el("set-vault-browse").disabled, false);

  f.el("set-save").fire("click");
  await flush();
  assert.equal(f.el("set-vault-browse").disabled, true);
  f.el("set-vault-browse").fire("click");
  assert.equal(bridge.asked.length, 0);
});

test("the card says where downloads are kept, by the names the core gives that folder", () => {
  const note = /id="set-vault-note"[^>]*>(.*?)<\/div>/s.exec(markup);
  assert(note, "the vault card has no note");
  const words = note[1].replace(/<[^>]+>/g, "");

  // Where the core keeps downloads: a folder of this name, in the app's own folder under home.
  const core = name => fs.readFileSync(path.join(__dirname, "../src/core", name), "utf8");
  const store = /^_STORE = kept_files\.Kept\("([^"]+)"/m.exec(core("downloads.py"));
  const appFolder = /os\.path\.expanduser\("~"\), "([^"]+)", self\.name\)/.exec(core("kept_files.py"));
  assert(store && appFolder, "the core no longer names the folder of its downloads this way");

  assert(words.includes("the " + store[1] + " folder inside " + appFolder[1] + " in your home folder"), words);
  assert.match(words, /not kept in this folder/);
  assert.match(words, /Kept downloads/);
  assert(markup.includes('aria-describedby="set-vault-note"'), "the path field is described by the note");
});
