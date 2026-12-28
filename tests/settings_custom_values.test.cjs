/* A stored setting can be absent from the menu.
 * Run the settings handlers against a stub page
 * with the options from the template. */
const test = require("node:test"), assert = require("node:assert/strict");
const vm = require("node:vm");

const source = require("./reform_views.cjs").source();
const feedback = source.slice(source.indexOf("  function settingsWriteFeedback("),
  source.indexOf("  // Settings:"));
const page = require("./reform_views.cjs").template();
const serialOptions = page.match(/id="set-serial-baud"[^>]*>(.*?)<\/select>/s)[1]
  .match(/<option>\d+<\/option>/g).map(function (option) { return option.slice(8, -9); });

function between(startText, endText) {
  const start = source.indexOf(startText), end = source.indexOf(endText, start);
  assert(start >= 0 && end > start, "markers not found: " + startText);
  return source.slice(start, end);
}
const helpers = between("function chipOn(el)", "function initSettings()");
const blockStart = source.indexOf("// Every chip is a keyboard-operable switch");
const resetAnchor = source.indexOf('getElementById("set-reset")', blockStart);
const blockEnd = source.indexOf("\n    });", resetAnchor) + "\n    });".length;
assert(blockStart >= 0 && resetAnchor > blockStart && blockEnd > resetAnchor, "settings block markers not found");
const block = source.slice(blockStart, blockEnd);

function makeOption(value, text) {
  const attrs = {};
  return {
    value: value, text: text, textContent: text,
    getAttribute(k) { return (k in attrs) ? attrs[k] : null; },
    setAttribute(k, v) { attrs[k] = String(v); },
  };
}

function makeEl() {
  const classes = new Set(), attrs = {}, handlers = {};
  return {
    value: "", textContent: "", hidden: false, disabled: false, style: {},
    classList: {
      contains(c) { return classes.has(c); },
      toggle(c, on) { if (on) classes.add(c); else classes.delete(c); },
    },
    addEventListener(t, fn) { (handlers[t] = handlers[t] || []).push(fn); },
    getAttribute(k) { return (k in attrs) ? attrs[k] : null; },
    setAttribute(k, v) { attrs[k] = String(v); },
    matches() { return true; },
    fire(t) { (handlers[t] || []).forEach(function (fn) { fn({ key: "", preventDefault() {} }); }); },
  };
}

function makeSelect(options) {
  const el = makeEl();
  el.options = options.map(function (o) { return makeOption(o.value || "", o.text); });
  el.selectedIndex = 0;
  el.add = function (option) { el.options.push(option); };
  el.remove = function (index) { el.options.splice(index, 1); };
  Object.defineProperty(el, "value", {
    get() { const o = el.options[el.selectedIndex]; return o ? (o.value || o.text) : ""; },
  });
  return el;
}

function setup() {
  const calls = [], depths = [], questions = [];
  const els = {
    "set-serial-baud": makeSelect(serialOptions.map(function (t) { return { text: t }; })),
    "set-flash-baud": makeSelect([{ value: "auto", text: "Auto (firmware default)" }].concat(
      ["921600", "460800", "230400", "115200"].map(function (t) { return { text: t }; }))),
  };
  const document = {
    getElementById(id) { return els[id] || (els[id] = makeEl()); },
    createElement() { return makeOption("", ""); },
  };
  Object.defineProperty(document.getElementById("set-status"), "innerHTML", {
    set() { throw new Error("settings status must show names as text"); },
  });
  const ctx = vm.createContext({
    document,
    window: { confirm(question) { questions.push(question); return true; } },
    getJSON(url) { return new Promise(function (res, rej) { calls.push({ url, type: "get", res, rej }); }); },
    postJSON(url, body) { return new Promise(function (res, rej) { calls.push({ url, body, type: "post", res, rej }); }); },
    setDepth(mode) { depths.push(mode); },
  });
  vm.runInContext(feedback, ctx);
  vm.runInContext(helpers, ctx);
  vm.runInContext(block, ctx);
  return {
    calls, ctx, depths, questions,
    el(id) { return document.getElementById(id); },
    status() { return els["set-status"].textContent; },
    posts() { return calls.filter(function (c) { return c.type === "post"; }); },
  };
}

function settings(serialBaud, flashBaud) {
  return {
    ok: true,
    settings: {
      serial: { default_baud: serialBaud }, flash: { flash_baud: flashBaud }, interface: { mode: "simple", theme: "dark" },
      updates: { enabled: true }, safety: { confirm_dangerous: true, suppress_all_warnings: false, identify_on_connect: false },
      security: { secure_container: false }, vault: { dir: "/data/vault" }, uploads: { wigle_token_set: false },
    },
  };
}
const flush = async () => { for (let i = 0; i < 8; i++) await Promise.resolve(); };
const selected = el => el.options[el.selectedIndex];

async function loaded(response) {
  const f = setup();
  f.calls[0].res(response);
  await flush();
  return f;
}

test("reset question names what stays, what changes and the effect on new macros", async () => {
  const f = await loaded(settings(115200, null));
  f.el("set-reset").fire("click");
  assert.equal(f.questions.length, 1);
  const question = f.questions[0];
  for (const field of ["WiGLE token", "WDG Wars token", "RuView address", "RuView token",
    "Nmap path", "vault location", "receiver corrections", "settings this version does not recognise"]) {
    assert.ok(question.includes(field), field);
  }
  assert.match(question, /Keep the WiGLE token.*Wardrift key.*scanner boards/);
  assert.match(question, /Keep .*Bluetooth history storage choice/);
  assert.match(question, /Reset the GPS service address/);
  for (const choice of ["My alerts", "Silenced", "muted categories", "alert sounds",
    "drive ignore list", "drive logging", "LoRa country, networks and sending"]) {
    assert.ok(question.includes(choice), choice);
  }
  assert.match(question, /Reset turns off encryption for new macros/);
  assert.match(question, /files.*remain|files.*stay/i);
  assert.match(question, /remote recordings.*remain|remote recordings.*stay/i);
  assert.equal(f.posts().length, 1);
});

async function resetWith(reply) {
  const f = await loaded(settings(115200, null));
  f.el("set-reset").fire("click");
  assert.equal(f.posts().length, 1);
  f.posts()[0].res(reply);
  await flush();
  return f;
}

test("reset answer names removed fields as text, including markup and line breaks", async () => {
  const hostile = "future.<img src=x onerror=alert(1)>\nsecond line";
  const f = await resetWith({ ...settings(115200, null), reset: true,
    removed: ["uploads.auto_upload", "updates.enabled", hostile], removed_more: 0 });
  assert.match(f.status(), /^Settings reset/);
  for (const name of ["uploads.auto_upload", "updates.enabled", hostile]) {
    assert.ok(f.status().includes(name), name);
  }
});

test("reset answer with no changed fields does not claim lost tokens", async () => {
  const f = await resetWith({ ...settings(115200, null), reset: true,
    removed: [], removed_more: 0 });
  assert.match(f.status(), /^Settings reset/);
  assert.doesNotMatch(f.status(), /token/i);
});

test("run-only reset says the saved file was not changed", async () => {
  const f = await resetWith({ ...settings(115200, null), reset: true,
    removed: ["serial.default_baud"], removed_more: 0, run_only: true,
    problem: "The settings file could not be opened." });
  assert.match(f.status(), /Reset for this run only. Saved settings could not be read/);
  assert.match(f.status(), /serial\.default_baud/);
  assert.match(f.status(), /saved file was not changed/i);
  assert.equal(f.el("set-status").getAttribute("data-run-only"), "true");
});

test("an unconfirmed reset keeps the reload advice without claiming removal", async () => {
  const f = await resetWith({ ...settings(115200, null), reset: true });
  assert.equal(f.status(), "Reset could not be confirmed. Reload settings to check.");
  assert.doesNotMatch(f.status(), /Settings reset/);
});

test("reset requires a settings object, confirmation and valid removal counts", async () => {
  const reply = settings(115200, null);
  const reset = { ...reply, reset: true, removed: ["serial.default_port"], removed_more: 0 };
  const saved = await resetWith(reset);
  assert.match(saved.status(), /^Settings reset.*serial\.default_port/);
  for (const bad of [null, reply, { ...reset, removed_more: -1 }, { ...reset, removed: Array(65).fill("x") },
    { ...reset, settings: null }, { ...reset, settings: [] },
    { ...reset, settings: { ...reply.settings, security: {} } },
    { ...reset, settings: { ...reply.settings, safety: { ...reply.settings.safety, confirm_dangerous: 0 } } }]) {
    const f = await resetWith(bad);
    assert.equal(f.status(), "Reset could not be confirmed. Reload settings to check.");
    assert.equal(f.el("set-retry").textContent, "Reload saved settings");
  }
});

test("a stored baud the page does not list loads an enabled form and shows as a custom value", async () => {
  const f = await loaded(settings(250000, 74880));
  assert.equal(f.status(), "");
  for (const id of ["set-serial-baud", "set-flash-baud", "set-vault-dir", "set-save", "set-reset"]) {
    assert.equal(f.el(id).disabled, false, id + " must stay usable");
  }
  const serial = f.el("set-serial-baud"), flash = f.el("set-flash-baud");
  assert.equal(serial.options.length, 9);
  assert.equal(selected(serial).value, "250000");
  assert.equal(selected(serial).textContent, "250000 (custom)");
  assert.equal(selected(flash).value, "74880");
  assert.equal(f.el("set-vault-dir").value, "/data/vault");
  assert.deepEqual(f.depths, ["simple"], "the stored depth is shown with the rest of the settings");
});

test("untouched custom speeds stay out of the patch", async () => {
  const f = await loaded(settings(250000, 74880));
  f.el("set-save").fire("click");
  await flush();
  const body = f.posts()[0].body;
  assert.deepEqual(Object.keys(body), []);
});

test("the custom value can be changed, and it leaves the list once the change is saved", async () => {
  const f = await loaded(settings(250000, null));
  const serial = f.el("set-serial-baud");
  serial.selectedIndex = 4;
  f.el("set-save").fire("click");
  await flush();
  assert.equal(f.posts()[0].body.serial.default_baud, 115200);
  f.posts()[0].res(settings(115200, null));
  await flush();
  assert.equal(f.status(), "saved ✓");
  assert.deepEqual(serial.options.map(function (o) { return o.value || o.text; }),
    ["9600", "19200", "38400", "57600", "115200", "230400", "460800", "921600"]);
  assert.equal(selected(serial).text, "115200");
});

test("listed values and Auto select their own option without adding one", async () => {
  const f = await loaded(settings(921600, null));
  assert.equal(f.el("set-serial-baud").options.length, 8);
  assert.equal(selected(f.el("set-serial-baud")).text, "921600");
  assert.equal(f.el("set-flash-baud").options.length, 5);
  assert.equal(selected(f.el("set-flash-baud")).value, "auto");
  f.el("set-save").fire("click");
  await flush();
  assert.equal(f.posts()[0].body.flash, undefined);
});

for (const rate of [19200, 38400, 57600]) {
  test("serial rate " + rate + " loads and saves as a listed choice", async () => {
    const f = await loaded(settings(rate, null));
    const serial = f.el("set-serial-baud");
    assert.equal(serial.options.length, 8);
    assert.equal(selected(serial).text, String(rate));
    f.el("set-save").fire("click");
    await flush();
    assert.equal(f.posts()[0].body.serial, undefined);
    f.posts()[0].res(settings(115200, null));
    await flush();
    serial.selectedIndex = serial.options.findIndex(o => o.text === String(rate));
    f.el("set-save").fire("click");
    await flush();
    assert.equal(f.posts()[1].body.serial.default_baud, rate);
  });
}

test("a rejected save shows the reason the server gave", async () => {
  const f = await loaded(settings(115200, null));
  f.el("set-save").fire("click");
  await flush();
  f.posts()[0].rej("The firmware vault folder Q:/fw cannot be used: no such drive.");
  await flush();
  assert.equal(f.status(), "The firmware vault folder Q:/fw cannot be used: no such drive.");
  assert.equal(f.el("set-save").disabled, false);
  f.el("set-save").fire("click");
  await flush();
  f.posts()[1].rej(500);
  await flush();
  assert.match(f.status(), /^Save failed\./);
});

test("a response that is not a settings document still keeps the form closed", async () => {
  for (const response of [null, { ok: false }, { ok: true, settings: { serial: {} } }, { ok: true, settings: [] }]) {
    const f = await loaded(response);
    assert.match(f.status(), /^could not load settings/);
    assert.equal(f.el("set-save").disabled, true);
    assert.equal(f.el("set-retry").hidden, false);
  }
});

test("the identify switch loads off, and a save sends what the person set", async () => {
  const f = await loaded(settings(115200, null));
  const chip = f.el("set-identify-on-connect");
  assert.equal(chip.getAttribute("aria-checked"), "false");
  f.el("set-save").fire("click");
  await flush();
  assert.equal(f.posts()[0].body.safety, undefined);

  f.posts()[0].res(settings(115200, null));
  await flush();
  chip.fire("click");
  assert.equal(chip.getAttribute("aria-checked"), "true");
  f.el("set-save").fire("click");
  await flush();
  assert.equal(f.posts()[1].body.safety.identify_on_connect, true);
});

test("retry posts only the edited switch and keeps a speed changed elsewhere", async () => {
  const f = await loaded(settings(115200, null));
  f.el("set-identify-on-connect").fire("click");
  const other = settings(250000, null);
  for (const attempt of [0, 1]) {
    f.el("set-save").fire("click");
    await flush();
    const post = f.posts()[attempt];
    assert.deepEqual(JSON.parse(JSON.stringify(post.body)), { safety: { identify_on_connect: true } });
    if (!attempt) post.rej(500);
    else {
      Object.assign(other.settings.safety, post.body.safety);
      post.res(other);
    }
    await flush();
  }
  assert.equal(selected(f.el("set-serial-baud")).value, "250000");
  assert.equal(f.el("set-identify-on-connect").getAttribute("aria-checked"), "true");
});

test("choosing Auto and entering a token sends just those changes", async () => {
  const f = await loaded(settings(115200, 230400));
  f.el("set-flash-baud").selectedIndex = 0;
  f.el("set-wigle-token").value = "  synthetic  ";
  f.el("set-save").fire("click");
  await flush();
  assert.deepEqual(JSON.parse(JSON.stringify(f.posts()[0].body)), {
    flash: { flash_baud: null }, uploads: { wigle_token: "synthetic" },
  });
});
