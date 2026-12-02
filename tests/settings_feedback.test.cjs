/* General Settings save/reload feedback — drives the REAL reform.js general-settings block in a vm context with
 * stub DOM + getJSON/postJSON, mirroring operate_request_order.test.cjs. No browser/app/network. Covers the
 * deferred audit: a "saved ✓" confirmation must not survive a later edit (else the displayed saved-state stops
 * matching the form), edits are blocked during an in-flight save, and the retry-button label is not left stale.
 */
const test = require("node:test"), assert = require("node:assert/strict");
const fs = require("node:fs"), vm = require("node:vm"), path = require("node:path");

const source = fs.readFileSync(path.join(__dirname, "../src/ui/web/static/reform.js"), "utf8");
const markup = fs.readFileSync(path.join(__dirname, "../src/ui/web/templates/reform.html"), "utf8");
const feedback = source.slice(source.indexOf("  function settingsWriteFeedback("),
  source.indexOf("  (function firstRunNotice()"));
// The contiguous general-settings block: the chip (switch) wiring through the end of the Reset handler.
const start = source.indexOf("// Every chip is a keyboard-operable switch");
const endAnchor = source.indexOf('setStatus("reset failed"', start);
const end = source.indexOf("\n    });", endAnchor) + "\n    });".length;
assert(start >= 0 && endAnchor > start && end > endAnchor, "settings block markers not found");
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

function setup(src) {
  const els = {}, calls = [];
  const document = { getElementById(id) { return els[id] || (els[id] = makeEl()); } };
  const ctx = vm.createContext({
    document,
    window: { confirm() { return true; } },
    getJSON(url) { return new Promise(function (res, rej) { calls.push({ url, type: "get", res, rej }); }); },
    postJSON(url, body) { return new Promise(function (res, rej) { calls.push({ url, body, type: "post", res, rej }); }); },
    chipOn(el) { return !!(el && el._on); },
    setChip(el, on) { if (el) el._on = !!on; },
    setSelect(el, val) { if (el) el.value = String(val); },
    setDepth() {},
  });
  vm.runInContext(feedback, ctx);
  vm.runInContext(src, ctx);
  return {
    els, calls, ctx,
    el(id) { return els[id] || (els[id] = makeEl()); },
    status() { return els["set-status"].textContent; },
    post() { return calls.find(function (c) { return c.type === "post"; }); },
  };
}

const VALID = {
  ok: true,
  settings: {
    serial: { default_baud: 115200 }, flash: { flash_baud: null }, interface: { mode: "pro", theme: "dark" },
    updates: { enabled: true }, safety: { confirm_dangerous: true, suppress_all_warnings: false, identify_on_connect: false },
    security: { secure_container: false }, vault: { dir: "/data/vault" }, uploads: { wigle_token_set: false },
  },
};
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };

async function loaded(src) {                 // a harness with the initial /api/settings load already resolved
  const f = setup(src);
  f.calls[0].res(VALID);
  await flush();
  return f;
}

async function savedOk(src) {                // ...and one successful save applied ("saved ✓")
  const f = await loaded(src);
  f.el("set-save").fire("click");
  await flush();
  f.post().res(VALID);
  await flush();
  return f;
}

// ── the fix: a "saved ✓" confirmation is invalidated by the next edit ──────────────────────────────

test("initial load clears the status and marks the form ready", async () => {
  const f = await loaded(block);
  assert.equal(f.status(), "");
  f.el("set-save").fire("click"); await flush();
  assert.ok(f.post(), "a ready form allows a save POST");
});

test("the Settings card offers one Dark theme choice and explains it", () => {
  const card = markup.match(/<div class="card"><h3><span class="t">Theme<\/span>.*?<\/div>/s);
  assert.ok(card);
  assert.match(card[0], /<label[^>]*for="set-theme"[^>]*>Theme<\/label>/);
  const select = card[0].match(/<select[^>]*id="set-theme"[^>]*>(.*?)<\/select>/s);
  assert.ok(select);
  assert.deepEqual([...select[1].matchAll(/<option\b[^>]*value="([^"]+)"[^>]*>([^<]+)<\/option>/g)]
    .map(m => [m[1], m[2]]), [["dark", "Dark"]]);
  assert.match(card[0], /Dark is the only available theme/);
});

test("the theme loads, saves, and returns on reset", async () => {
  const f = await loaded(block);
  assert.equal(f.el("set-theme").value, "dark");
  f.el("set-save").fire("click"); await flush();
  assert.equal(f.post().body.interface.theme, "dark");
  f.post().res(VALID); await flush();
  assert.equal(f.el("set-theme").value, "dark");
  f.el("set-reset").fire("click"); await flush();
  const reset = f.calls.find(c => c.type === "post" && c !== f.post());
  assert.deepEqual(JSON.parse(JSON.stringify(reset.body)), { reset: true });
  reset.res({ ...VALID, reset: true }); await flush();
  assert.equal(f.el("set-theme").value, "dark");
});

test("the theme control locks with the rest of the form", async () => {
  const f = setup(block);
  assert.equal(f.el("set-theme").disabled, true);
  f.calls[0].res(VALID); await flush();
  assert.equal(f.el("set-theme").disabled, false);
  f.el("set-save").fire("click"); await flush();
  assert.equal(f.el("set-theme").disabled, true);
  f.post().res(VALID); await flush();
  assert.equal(f.el("set-theme").disabled, false);
});

test("editing Theme clears the saved confirmation", async () => {
  const f = await savedOk(block);
  f.el("set-theme").fire("change");
  assert.equal(f.status(), "");
});

test("a held save says it only lasts for this run", async () => {
  const f = await loaded(block);
  f.el("set-save").fire("click"); await flush();
  f.post().res({ ...VALID, run_only: true }); await flush();
  assert.equal(f.status(), "Changes hold until the app closes. Settings were not written.");
});

test("a held reset also says it only lasts for this run", async () => {
  const f = await loaded(block);
  f.el("set-reset").fire("click"); await flush();
  f.post().res({ ...VALID, reset: true, run_only: true }); await flush();
  assert.equal(f.status(), "Changes hold until the app closes. Settings were not written.");
});

test("saved shows the confirmation", async () => {
  const f = await savedOk(block);
  assert.equal(f.status(), "saved ✓");
});

test("a run-only save says it is not on disk", async () => {
  const f = await loaded(block);
  f.el("set-save").fire("click"); await flush();
  f.post().res({ ...VALID, run_only: true,
    problem: "Your settings could not be opened. What you set now holds until the app closes." });
  await flush();
  assert.match(f.status(), /until the app closes/);
  assert.doesNotMatch(f.status(), /saved/);
});

test("a run-only reset says it is not on disk", async () => {
  const f = await loaded(block);
  f.el("set-reset").fire("click"); await flush();
  f.post().res({ ...VALID, reset: true, run_only: true,
    problem: "Your settings could not be opened. What you set now holds until the app closes." });
  await flush();
  assert.match(f.status(), /until the app closes/);
  assert.doesNotMatch(f.status(), /reset to defaults/);
});

test("a save held for this run warns until the next load and prints the problem as text", async () => {
  const f = await loaded(block);
  const problem = "Could not open <img src=x onerror=alert(1)> in C:/settings.json.";
  f.el("set-status").innerHTML = "untouched";
  f.el("set-save").fire("click");
  f.post().res({ ...VALID, run_only: true, problem });
  await flush();
  assert.equal(f.status(),
    "In use now, but not written to disk. This change will be lost when the app closes. " + problem);
  assert.equal(f.el("set-status").style.color, "var(--red)");
  assert.equal(f.el("set-status").innerHTML, "untouched");
  f.el("set-serial-baud").fire("change");
  assert.equal(f.status().endsWith(problem), true);
  f.el("set-retry").fire("click");
  f.calls.filter(c => c.type === "get")[1].res(VALID);
  await flush();
  assert.equal(f.status(), "");
});

test("a depth warning stays through form edits after an earlier saved confirmation", async () => {
  const f = await savedOk(block);
  f.ctx.settingsWriteFeedback({ run_only: true, problem: "Disk refused the change." }, "saved ✓");
  f.el("set-serial-baud").fire("change");
  assert.equal(f.status(),
    "In use now, but not written to disk. This change will be lost when the app closes. Disk refused the change.");
});

test("a save with a problem but no run-only flag says saved and keeps the problem as text", async () => {
  const f = await loaded(block);
  const problem = "An older file was kept as <b>settings.old</b>.";
  f.el("set-status").innerHTML = "untouched";
  f.el("set-save").fire("click");
  f.post().res({ ...VALID, problem });
  await flush();
  assert.equal(f.status(), "saved ✓. " + problem);
  assert.equal(f.el("set-status").innerHTML, "untouched");
});

test("reset held for this run reports the loss instead of a saved reset", async () => {
  const f = await loaded(block);
  const problem = "Cannot write <script>alert(1)</script>.";
  f.el("set-status").innerHTML = "untouched";
  f.el("set-reset").fire("click");
  f.post().res({ ...VALID, run_only: true, problem });
  await flush();
  assert.equal(f.status(),
    "In use now, but not written to disk. This change will be lost when the app closes. " + problem);
  assert.equal(f.el("set-status").style.color, "var(--red)");
  assert.equal(f.el("set-status").innerHTML, "untouched");
});

test("a reset saved with a problem says saved and shows the problem", async () => {
  const f = await loaded(block);
  const problem = "An older file was kept as <b>settings.old</b>.";
  f.el("set-reset").fire("click");
  f.post().res({ ...VALID, problem });
  await flush();
  assert.equal(f.status(), "saved ✓. Reset to defaults. " + problem);
});

test("load shows a settings problem before any edit", async () => {
  const f = setup(block);
  const problem = "Could not read <b>settings.json</b>.";
  f.el("set-status").innerHTML = "untouched";
  f.calls[0].res({ ...VALID, problem });
  await flush();
  assert.equal(f.status(), "Settings problem. " + problem);
  assert.equal(f.el("set-status").style.color, "var(--red)");
  assert.equal(f.el("set-status").innerHTML, "untouched");
});

test("toggling a settings switch after a save clears the stale 'saved ✓' confirmation", async () => {
  const f = await savedOk(block);
  assert.equal(f.status(), "saved ✓");
  f.el("set-updates-enabled").fire("click");           // an edit
  assert.equal(f.status(), "", "the confirmation must not survive an edit");
});

test("editing an input after a save clears the stale 'saved ✓' confirmation", async () => {
  const f = await savedOk(block);
  f.el("set-serial-baud").fire("change");
  assert.equal(f.status(), "");
});

// ── a reply is used only when every field the form shows is there and has the right type ──────────

function reply(change) {
  const settings = JSON.parse(JSON.stringify(VALID.settings));
  change(settings);
  return { ok: true, settings };
}

const UNUSABLE = [
  ["an empty section", s => { s.serial = {}; }],
  ["eight empty sections", s => { for (const name of Object.keys(s)) s[name] = {}; }],
  ["a baud that is text", s => { s.serial.default_baud = "115200"; }],
  ["a flash baud that is text", s => { s.flash.flash_baud = "auto"; }],
  ["a depth the page does not have", s => { s.interface.mode = "expert"; }],
  ["a theme the page does not have", s => { s.interface.theme = "light"; }],
  ["a missing theme", s => { delete s.interface.theme; }],
  ["a switch that is not a boolean", s => { s.updates.enabled = "yes"; }],
  ["a missing safety switch", s => { delete s.safety.suppress_all_warnings; }],
  ["an identify switch that is not a boolean", s => { s.safety.identify_on_connect = "no"; }],
  ["an empty vault folder", s => { s.vault.dir = " "; }],
  ["a token flag that is not a boolean", s => { delete s.uploads.wigle_token_set; }],
];
for (const [name, change] of UNUSABLE) {
  test("a settings reply with " + name + " leaves the form locked", async () => {
    const f = setup(block);
    f.calls[0].res(reply(change));
    await flush();
    assert.equal(f.el("set-retry").hidden, false, "the reload button is offered");
    f.el("set-save").fire("click"); await flush();
    assert.equal(f.post(), undefined, "a form that never loaded cannot save");
  });
}

test("a stored baud the lists do not offer is still a usable reply", async () => {
  const f = setup(block);
  f.calls[0].res(reply(s => { s.serial.default_baud = 250000; s.flash.flash_baud = 74880; }));
  await flush();
  assert.equal(f.el("set-serial-baud").value, "250000");
  f.el("set-save").fire("click"); await flush();
  assert.ok(f.post(), "the form is ready");
});

// ── sound behaviors it must preserve ────────────────────────────────────────────────────────────────

test("a switch cannot be toggled during an in-flight save (controls locked), and success still shows", async () => {
  const f = await loaded(block);
  f.el("set-save").fire("click");                      // writing -> controls locked
  const before = f.el("set-updates-enabled")._on;
  assert.equal(f.el("set-updates-enabled").getAttribute("aria-disabled"), "true");
  f.el("set-updates-enabled").fire("click");           // ignored while writing
  assert.equal(f.el("set-updates-enabled")._on, before);
  f.post().res(VALID); await flush();
  assert.equal(f.status(), "saved ✓");
});

// ── the retry-button label is not left stale after an unconfirmable save ─────────────────────────────

test("retry label resets to 'Retry loading' when reloading after an unconfirmable save", async () => {
  const f = await loaded(block);
  f.el("set-save").fire("click"); await flush();
  f.post().res({ ok: false });                         // unconfirmable -> "Reload saved settings"
  await flush();
  assert.equal(f.el("set-retry").textContent, "Reload saved settings");
  assert.equal(f.el("set-retry").hidden, false);
  f.el("set-retry").fire("click"); await flush();      // reload -> label reset at load start
  assert.equal(f.el("set-retry").textContent, "Retry loading");
});
