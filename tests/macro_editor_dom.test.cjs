// The Macros card runs on a fake page with scripted server replies.
// A saved macro can change between listing it and playing it.
const test = require("node:test");
const assert = require("node:assert/strict");
const macros = require("../src/ui/web/static/macro_editor.js");
const { fakeDocument, all, byId, tagged, button } = require("./fake_dom.cjs");

const REV = "a".repeat(64), REV2 = "b".repeat(64);
const step = (command, delay_ms = 0, expected_response = "") => ({ command, delay_ms, expected_response });
const body = (over = {}) => ({ name: "AP scan", description: "", device_protocol: "marauder",
  steps: [step("scanall"), step("stopscan", 500)], ...over });
const entry = (over = {}) => ({ id: "plain:ap_scan", store: "plain", revision: REV, name: "AP scan",
  description: "", device_protocol: "marauder", steps: 2, variables: [], dangerous: false,
  starter: false, ...over });
const DEAUTH = entry({ id: "plain:deauth", name: "Targeted deauth", variables: ["TARGET_INDEX"],
  dangerous: true });
const FIRMWARES = [{ name: "marauder", label: "ESP32 Marauder" }, { name: "ghost-esp", label: "Ghost ESP" },
  { name: "flipper", label: "Flipper Zero" }];
const at = id => "/api/macros/" + encodeURIComponent(id);

/* The fake server looks up routes by method and path. */
function rig({ list = [entry()], skipped = [], store = { encrypting: false, unlocked: false },
  recording = null, devices = [{ port: "COM7", firmware: "marauder", connected: true }],
  consent = false } = {}) {
  const doc = fakeDocument();
  const form = doc.createElement("div");
  const parts = { body: doc.createElement("tbody"), count: doc.createElement("span"),
    device: doc.createElement("select"), consent: doc.createElement("input"),
    stop: doc.createElement("button"), tools: doc.createElement("div"),
    status: doc.createElement("div") };
  // The card as the template lays it out: the tools above the list, the form below it.
  const root = doc.createElement("div");
  root.append(parts.tools, parts.status, parts.body, form);
  parts.consent.checked = consent;
  const calls = [], gated = [], notices = [], handlers = {};
  const server = { list, skipped, store, recording, routes: {} };
  server.routes["GET /api/macros"] = () => [200, { macros: server.list, skipped: server.skipped,
    store: server.store, recording: server.recording, firmwares: FIRMWARES }];
  server.routes["GET /api/quick-commands"] = () => [200, { groups: [
    { category: "Scanning", commands: [{ command: "scanall", label: "Scan all", danger: "" },
      { command: "stopscan", label: "stopscan", danger: "" }] }] }];
  const fetch = (path, options = {}) => {
    const call = { method: options.method, path, headers: options.headers,
      body: options.body ? JSON.parse(options.body) : undefined };
    calls.push(call);
    const route = server.routes[call.method + " " + path.split("?")[0]];
    if (route === "offline") return Promise.reject(new Error("offline"));
    if (route === "pending") return new Promise(() => {});
    const [status, data] = route ? route(call) : [404, { error: "not_found", message: "That macro no longer exists." }];
    return Promise.resolve({ ok: status >= 200 && status < 300, status,
      json: () => data === undefined ? Promise.reject(new Error("no body")) : Promise.resolve(data) });
  };
  const card = macros.mount(doc, form, { fetch, csrf: () => "tok", parts,
    socket: { on: (event, handler) => { handlers[event] = handler; } },
    onGated: () => gated.push(true), notify: (title, text) => notices.push([title, text]) });
  card.setDevices(devices);
  const settle = () => new Promise(resolve => setImmediate(resolve));
  const r = {
    doc, root, parts, calls, server, card, handlers, gated, notices, settle,
    async load() { card.load(); await settle(); },
    async press(label, within) { button(within || root, label).click(); await settle(); },
    async type(id, value) { const input = byId(root, id); input.value = value; input.fire("input"); await settle(); },
    rows: () => parts.body.children,
    row: name => parts.body.children.filter(tr => tr.children[0].children[0] &&
      tr.children[0].children[0].textContent === name)[0],
    sent: (method, path) => calls.filter(call => call.method === method && call.path.split("?")[0] === path),
    status: () => parts.status.textContent,
    failed: () => parts.status.className.includes("macro-status-error"),
    dialog: () => tagged(root, "dialog")[0],
    form: () => all(root, node => node.className === "macro-form")[0],
    commands: () => all(root, node => /^macro-step-\d+-command$/.test(node.id)).map(node => node.value),
  };
  return r;
}
/* A rig with the list loaded and one macro open in the editor. */
async function editing(options, opened = entry(), content = body()) {
  const r = rig(options);
  r.server.routes["GET " + at(opened.id)] = () => [200, { entry: opened, macro: content, created_at: "then" }];
  await r.load();
  await r.press("Edit", r.row(opened.name));
  return r;
}

// Saved macros

test("the list shows each macro with what it is, and how many there are", async () => {
  const r = rig({ list: [entry(), DEAUTH,
    entry({ id: "secure:night", store: "secure", name: "Night sweep", device_protocol: "ghostesp", steps: 7 }),
    entry({ id: "plain:cc_bruce", name: "Bruce info", device_protocol: "", starter: true, steps: 1 })] });
  assert.equal(r.rows()[0].textContent, "Loading macros…");
  assert.equal(r.calls.length, 0, "nothing is read before the card is told to load");

  await r.load();

  assert.equal(r.parts.count.textContent, "4 macros");
  const cells = tr => [tr.children[0].children.slice(0, -1).map(node => node.textContent),
    tr.children[1].textContent, tr.children[2].textContent];
  assert.deepEqual(r.rows().map(cells), [
    [["AP scan"], "ESP32 Marauder", "2"], [["Bruce info", "starter"], "Any", "1"],
    [["Night sweep", "encrypted"], "Ghost ESP", "7"], [["Targeted deauth", "transmits"], "ESP32 Marauder", "2"]]);
  // Narrow screens hide the firmware column, so the name cell also needs the firmware.
  assert.deepEqual(r.rows().map(tr => tr.children[0].children.at(-1).textContent),
    ["ESP32 Marauder", "Any", "Ghost ESP", "ESP32 Marauder"]);
  const play = button(r.row("Night sweep"), "Play"), edit = button(r.row("Night sweep"), "Edit");
  assert.equal(play.getAttribute("aria-label"), "Play “Night sweep”");
  assert.equal(edit.getAttribute("aria-label"), "Edit “Night sweep”");
  assert.ok(r.calls.every(call => call.headers["X-CSRF-Token"] === "tok"));
});

test("a macro's text reaches the page as text", async () => {
  const hostile = "<img src=x onerror=alert(1)>";
  const r = rig({ list: [entry({ name: hostile, device_protocol: hostile })] });
  await r.load();
  assert.equal(r.rows()[0].children[0].children[0].textContent, hostile);
  assert.equal(tagged(r.parts.body, "img").length, 0);
});

test("an empty folder says how to make the first macro", async () => {
  const r = rig({ list: [] });
  await r.load();
  assert.equal(r.parts.count.textContent, "0 macros");
  assert.match(r.rows()[0].textContent, /^No macros yet\. Press “New macro” to write one/);
});

test("files that were left out are listed with the reason", async () => {
  const r = rig({ skipped: [{ file: "broken.json", reason: "The file is not valid JSON." }] });
  await r.load();
  const box = all(r.root, node => node.tagName === "DETAILS")[0];
  assert.equal(box.shown, true);
  assert.equal(box.children[0].textContent, "1 file in the macros folder was left out");
  assert.equal(box.children[1].children[0].textContent, "broken.json: The file is not valid JSON.");
});

test("a list that cannot be read says so, and Reload list tries again", async () => {
  const r = rig();
  r.server.routes["GET /api/macros"] = "offline";
  await r.load();
  assert.equal(r.rows()[0].textContent, "The macros could not be loaded. " + macros.NO_ANSWER);
  assert.equal(r.failed(), true);
  assert.equal(r.parts.count.textContent, "");

  r.server.routes["GET /api/macros"] = () => [200, { macros: "not a list" }];
  await r.press("Reload list");
  assert.equal(r.rows()[0].textContent, "The macros could not be loaded. " + macros.UNREADABLE);

  r.server.routes["GET /api/macros"] = () => [200, { macros: [entry()], skipped: [],
    store: { encrypting: false, unlocked: false }, recording: null, firmwares: FIRMWARES }];
  await r.press("Reload list");
  assert.equal(r.parts.count.textContent, "1 macro");
});

test("the device list follows the connected devices and keeps the selection", () => {
  const r = rig({ devices: [] });
  assert.deepEqual(r.parts.device.children.map(o => [o.value, o.textContent]), [["", "no connected device"]]);
  r.card.setDevices([{ port: "COM7", firmware: "marauder", connected: true },
    { port: "COM8", name: "Flipper", connected: true }, { port: "COM9", firmware: "x", connected: false }]);
  assert.deepEqual(r.parts.device.children.map(o => [o.value, o.textContent]),
    [["COM7", "COM7 · marauder"], ["COM8", "COM8 · Flipper"]]);
  assert.equal(r.parts.device.value, "COM7");
  r.parts.device.value = "COM8";
  const before = r.parts.device.children.slice();
  r.card.setDevices([{ port: "COM7", firmware: "marauder", connected: true },
    { port: "COM8", name: "Flipper", connected: true }]);
  assert.equal(r.parts.device.value, "COM8");
  assert.deepEqual(r.parts.device.children, before, "an unchanged list is left alone");
  r.card.setDevices([{ port: "COM7", firmware: "marauder", connected: true }]);
  assert.equal(r.parts.device.value, "COM7");
});

// Playback

const STARTED = [202, { status: "started" }];
const QUESTION = [403, { needs_confirm: true, error: "Confirm the changes to the board.",
  danger: "", changes: [{ n: 2, change: "join" }, { n: 3, change: "restart" }],
  label: "Step 2. This line joins the board to a network.\nStep 3. This line restarts the board." }];

test("the question shows only the consequences and confirms the original request once", async () => {
  const name = "<b>Setup</b>";
  const r = rig({ list: [entry({ name, variables: ["VALUE"], steps: 3 })], consent: true });
  const replies = [QUESTION, STARTED];
  r.server.routes["POST /api/macros/run"] = () => replies.shift();
  await r.load();
  byId(r.root, "macro-playback-speed").value = "2";
  await r.press("Play", r.row(name));
  byId(r.dialog(), "macro-value-0").value = "private input";
  await r.press("Run", r.dialog());
  const box = r.dialog();
  assert.equal(r.doc.activeElement, button(box, "Cancel"));
  assert.match(box.textContent, /<b>Setup<\/b>/);
  assert.equal(tagged(box, "b").length, 0);
  assert.match(box.textContent, /COM7.*2x/);
  assert.doesNotMatch(box.textContent, /private input/);
  assert.deepEqual(byId(box, "macro-dialog-text").children.slice(-2).map(row => row.textContent),
    QUESTION[1].label.split("\n"));
  r.parts.device.value = "COM8";
  r.parts.consent.checked = false;
  byId(r.root, "macro-playback-speed").value = "4";
  const yes = button(box, "Run macro");
  yes.click();
  yes.click();
  await r.settle();
  const original = { id: "plain:ap_scan", port: "COM7", variables: { VALUE: "private input" },
    speed: 2, consent: true };
  assert.deepEqual(r.sent("POST", "/api/macros/run").map(call => call.body),
    [original, { ...original, confirm: true, changes: QUESTION[1].changes }]);
  assert.match(r.status(), /^Started .*COM7.*2x/);
});

test("Cancel and Escape send no confirmation and restore focus to Play", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/run"] = () => QUESTION;
  await r.load();
  const play = button(r.row("AP scan"), "Play");
  for (const escape of [false, true]) {
    play.focus();
    play.click();
    play.click();
    await r.settle();
    if (escape) r.dialog().fire("cancel");
    else await r.press("Cancel", r.dialog());
    assert.equal(r.dialog(), undefined);
    assert.equal(r.doc.activeElement, play);
    assert.match(r.status(), /Nothing was sent/);
  }
  assert.deepEqual(r.sent("POST", "/api/macros/run").map(call => call.body.confirm),
    [undefined, undefined]);
});

test("a second refusal or an uncertain answer ends the attempt", async () => {
  for (const next of [QUESTION, [400, { missing: ["MORE"] }], [409, { gated: true }],
    "offline", [202, null], [500, { error: "internal error starting playback" }],
    [502, {}], [503, { error: " " }]]) {
    const r = rig();
    r.server.routes["POST /api/macros/run"] = () => QUESTION;
    await r.load();
    await r.press("Play", r.row("AP scan"));
    r.server.routes["POST /api/macros/run"] = next === "offline" ? next : () => next;
    await r.press("Run macro", r.dialog());
    assert.equal(r.sent("POST", "/api/macros/run").length, 2);
    assert.equal(r.dialog(), undefined);
    assert.equal(r.failed(), true);
    if (next === QUESTION) assert.equal(r.status(),
      "The macro or the board changed since it was reviewed. Nothing was sent. Play it again.");
    else if (next[0] === 409) assert.equal(r.gated.length, 1);
    else if (next[0] !== 400) assert.match(r.status(), /may have started/);
  }
});

test("Play shows the server's refusal when the app is closing", async () => {
  const r = rig();
  const error = "Cyber Controller is closing, so this was not started.";
  r.server.routes["POST /api/macros/run"] = () => [503, { error }];
  await r.load();
  await r.press("Play", r.row("AP scan"));
  assert.equal(r.status(), error);
  assert.equal(r.failed(), true);
  assert.equal(r.sent("POST", "/api/macros/run").length, 1);
});

test("a second Play on the same board explains the wait without sending again", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/run"] = "pending";
  await r.load();
  await r.press("Play", r.row("AP scan"));
  await r.press("Play", r.row("AP scan"));
  assert.equal(r.sent("POST", "/api/macros/run").length, 1);
  assert.equal(r.status(), "Still waiting for the answer to the last Play on COM7. Nothing more was sent.");
  assert.equal(r.failed(), false);
});

test("a macro without placeholders starts on the first request, by its id", async () => {
  const r = rig({ consent: true });
  r.server.routes["POST /api/macros/run"] = () => STARTED;
  await r.load();
  await r.press("Play", r.row("AP scan"));
  assert.deepEqual(r.sent("POST", "/api/macros/run").map(call => call.body),
    [{ id: "plain:ap_scan", port: "COM7", variables: {}, consent: true }]);
  assert.equal(r.status(), "Started “AP scan” on COM7.");
  assert.equal(r.failed(), false);
  assert.equal(r.dialog(), undefined);
});

test("placeholder values are asked for in the page, and nothing is sent before they are given", async () => {
  const r = rig({ list: [DEAUTH] });
  r.server.routes["POST /api/macros/run"] = () => STARTED;
  await r.load();
  const play = button(r.row("Targeted deauth"), "Play");
  play.focus();
  play.click();
  await r.settle();

  const dialog = r.dialog();
  assert.equal(dialog.open, true);
  assert.equal(byId(dialog, "macro-dialog-title").textContent, "Values for “Targeted deauth”");
  const input = byId(dialog, "macro-value-0");
  assert.equal(all(dialog, node => node.tagName === "LABEL")[0].textContent, "TARGET_INDEX");
  assert.equal(all(dialog, node => node.tagName === "LABEL")[0].getAttribute("for"), "macro-value-0");
  assert.equal(r.doc.activeElement, input);
  assert.equal(r.sent("POST", "/api/macros/run").length, 0);

  input.value = " 3 ";
  await r.press("Run", dialog);
  assert.equal(r.dialog(), undefined);
  assert.equal(r.doc.activeElement, play, "the focus goes back to where it was");
  assert.deepEqual(r.sent("POST", "/api/macros/run")[0].body.variables, { TARGET_INDEX: "3" });
  assert.equal(r.status(), "Started “Targeted deauth” on COM7.");
});

test("Enter in a value field runs, and a blank value keeps the question open", async () => {
  const r = rig({ list: [entry({ ...DEAUTH, variables: ["CHANNEL", "TARGET_INDEX"] })] });
  r.server.routes["POST /api/macros/run"] = () => STARTED;
  await r.load();
  await r.press("Play", r.row("Targeted deauth"));
  const dialog = r.dialog(), first = byId(dialog, "macro-value-0"), second = byId(dialog, "macro-value-1");
  first.value = "6";
  second.value = "   ";
  dialog.fire("keydown", { key: "Enter", target: second });
  await r.settle();

  assert.equal(r.dialog(), dialog);
  assert.equal(second.getAttribute("aria-invalid"), "true");
  assert.equal(first.getAttribute("aria-invalid"), null);
  assert.equal(byId(dialog, "macro-dialog-error").textContent, "Every value is needed. Nothing was sent.");
  assert.equal(r.doc.activeElement, second);
  assert.equal(r.sent("POST", "/api/macros/run").length, 0);

  second.value = "2";
  dialog.fire("keydown", { key: "Enter", target: second });
  await r.settle();
  assert.deepEqual(r.sent("POST", "/api/macros/run")[0].body.variables, { CHANNEL: "6", TARGET_INDEX: "2" });
});

test("cancelling the values, by the button or by Escape, runs nothing", async () => {
  for (const cancel of [r => r.press("Cancel", r.dialog()), async r => { r.dialog().fire("cancel"); await r.settle(); }]) {
    const r = rig({ list: [DEAUTH] });
    await r.load();
    await r.press("Play", r.row("Targeted deauth"));
    await cancel(r);
    assert.equal(r.dialog(), undefined);
    assert.equal(r.sent("POST", "/api/macros/run").length, 0);
    assert.equal(r.status(), "Not run: “Targeted deauth” needs a value for TARGET_INDEX.");
    assert.equal(r.failed(), true);
  }
});

test("values the server still misses are asked for and the macro runs again with them", async () => {
  // The list was read before someone else added a placeholder to the macro.
  const r = rig();
  const replies = [[400, { error: "This macro needs a value for CHANNEL before it can run.", missing: ["CHANNEL"] }], STARTED];
  r.server.routes["POST /api/macros/run"] = () => replies.shift();
  await r.load();
  await r.press("Play", r.row("AP scan"));
  byId(r.dialog(), "macro-value-0").value = "11";
  await r.press("Run", r.dialog());
  assert.deepEqual(r.sent("POST", "/api/macros/run").map(call => call.body.variables), [{}, { CHANNEL: "11" }]);
  assert.equal(r.status(), "Started “AP scan” on COM7.");
});

test("a refusal is shown in the server's words and is never reported as started", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/run"] = () => [403, { needs_confirm: true, danger: "lab-only",
    error: "This macro transmits. Check “authorized use” to run it." }];
  await r.load();
  await r.press("Play", r.row("AP scan"));
  assert.equal(r.status(), "This macro transmits. Check “authorized use” to run it.");
  assert.equal(r.failed(), true);
  assert.deepEqual(r.sent("POST", "/api/macros/run")[0].body.consent, false);
  assert.equal(r.gated.length, 0);
});

test("a board at its gate prompt refreshes the unlock panel", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/run"] = () => [409, { gated: true,
    error: "COM7 is waiting at its Dead Man's Switch prompt. Nothing was sent. Unlock the board first." }];
  await r.load();
  await r.press("Play", r.row("AP scan"));
  assert.equal(r.gated.length, 1);
  assert.equal(r.failed(), true);
  assert.match(r.status(), /Dead Man's Switch/);
});

test("with no device selected nothing is sent", async () => {
  const r = rig({ devices: [], list: [DEAUTH] });
  await r.load();
  await r.press("Play", r.row("Targeted deauth"));
  assert.equal(r.status(), "Select a connected device first.");
  assert.equal(r.failed(), true);
  assert.equal(r.dialog(), undefined);
  assert.equal(r.sent("POST", "/api/macros/run").length, 0);
});

test("a run request that does not complete is reported", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/run"] = "offline";
  await r.load();
  await r.press("Play", r.row("AP scan"));
  assert.match(r.status(), /may have started/);
  assert.equal(r.sent("POST", "/api/macros/run").length, 1);
  assert.equal(r.failed(), true);
});

test("playback reports its steps and its end, and Stop playback asks the server to stop", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/stop"] = () => [200, { status: "stopping" }];
  r.handlers.macro_progress({ macro: "AP scan", step: 1, total: 2, message: "Sending: stopscan" });
  assert.equal(r.status(), "Step 1 of 2: Sending: stopscan");
  r.handlers.macro_done({ macro: "AP scan", success: true, message: "Playback complete" });
  assert.equal(r.status(), "Finished: Playback complete");
  assert.equal(r.failed(), false);
  r.handlers.macro_done({ macro: "AP scan", success: false, message: "step 1/2: response did not match 'ok'" });
  assert.equal(r.status(), "Stopped: step 1/2: response did not match 'ok'");
  assert.equal(r.failed(), true);
  assert.deepEqual(r.notices, [["Macro finished", "AP scan: Playback complete"],
    ["Macro stopped", "AP scan: step 1/2: response did not match 'ok'"]]);

  r.parts.stop.click();
  await r.settle();
  assert.equal(r.sent("POST", "/api/macros/stop").length, 1);
  assert.equal(r.status(), "Stopping…");
});

// New macros

test("a new macro is written, saved, and listed without a reload", async () => {
  const r = rig({ list: [] });
  const saved = entry({ id: "plain:night_sweep", name: "Night sweep", steps: 3 });
  r.server.routes["POST /api/macros"] = () => [201, { entry: saved }];
  await r.load();
  await r.press("New macro");

  assert.equal(r.form().shown, true);
  assert.equal(byId(r.root, "macro-form-title").textContent, "New macro");
  assert.equal(r.doc.activeElement, byId(r.root, "macro-name"));
  assert.equal(byId(r.root, "macro-firmware").value, "marauder", "it starts on the selected device's firmware");
  assert.deepEqual(r.commands(), [""]);
  assert.equal(button(r.root, "Save as new"), undefined);
  assert.equal(button(r.root, "Delete"), undefined);

  await r.type("macro-name", "  Night sweep ");
  await r.type("macro-step-0-command", "scanall");
  await r.press("Add step");
  await r.type("macro-step-1-command", "select -a {{TARGET_INDEX}}");
  await r.type("macro-step-1-delay", "1500");
  await r.press("Add step");
  await r.type("macro-step-2-command", "stopscan");
  await r.type("macro-step-2-expected", "Stopping");
  assert.equal(byId(r.root, "macro-variables").textContent, "Asked for each time it runs: TARGET_INDEX.");
  await r.press("Save");

  const posts = r.sent("POST", "/api/macros");
  assert.deepEqual(posts.map(call => call.body), [{ macro: { name: "Night sweep", description: "",
    device_protocol: "marauder", steps: [step("scanall"), step("select -a {{TARGET_INDEX}}", 1500),
      step("stopscan", 0, "Stopping")] } }]);
  assert.equal(posts[0].headers["X-CSRF-Token"], "tok");
  assert.equal(r.status(), "Saved “Night sweep” as a new macro.");
  assert.equal(r.failed(), false);
  assert.equal(r.parts.count.textContent, "1 macro");
  assert.equal(r.row("Night sweep").className, "on");
  assert.equal(r.sent("GET", "/api/macros").length, 1, "the list was not read again");
  assert.equal(byId(r.root, "macro-form-title").textContent, "Editing “Night sweep”");
  assert.equal(button(r.root, "Save").disabled, true);
  assert.equal(r.card.isDirty(), false);
});

test("a macro that breaks a rule is not sent, and each field says what is wrong with it", async () => {
  const r = rig();
  await r.load();
  await r.press("New macro");
  await r.press("Add step");
  await r.type("macro-step-1-delay", "-5");
  await r.type("macro-step-1-command", "stopscan");
  await r.press("Save");

  assert.equal(r.sent("POST", "/api/macros").length, 0);
  const name = byId(r.root, "macro-name"), first = byId(r.root, "macro-step-0-command");
  const delay = byId(r.root, "macro-step-1-delay");
  assert.equal(name.getAttribute("aria-invalid"), "true");
  assert.equal(name.getAttribute("aria-describedby"), "macro-name-error");
  assert.equal(byId(r.root, "macro-name-error").textContent, "Give the macro a name.");
  assert.equal(first.getAttribute("aria-invalid"), "true");
  assert.equal(first.getAttribute("aria-describedby"), "macro-step-0-error");
  assert.equal(byId(r.root, "macro-step-0-error").textContent, "Step 1 needs a command.");
  assert.equal(delay.getAttribute("aria-invalid"), "true");
  assert.equal(byId(r.root, "macro-step-1-command").getAttribute("aria-invalid"), null);
  assert.match(byId(r.root, "macro-step-1-error").textContent, /^The wait is a whole number/);
  assert.equal(r.doc.activeElement, name, "the focus is on the first field to fix");
  assert.equal(r.status(), "Nothing was saved. 3 fields need fixing.");
  assert.equal(r.failed(), true);

  await r.type("macro-name", "Sweep");
  assert.equal(name.getAttribute("aria-invalid"), null, "typing in a field clears its mark");
  assert.equal(byId(r.root, "macro-name-error").textContent, "");
  assert.equal(first.getAttribute("aria-invalid"), "true");
});

test("what the server refuses is shown on the field it names", async () => {
  const r = rig();
  const refusals = [
    [409, { error: "name_taken", field: "name", message: "Another macro already uses this name. Choose a different one." }],
    [400, { error: "invalid", field: "steps[0].expected_response", message: "This is not a valid pattern." }],
    [423, { error: "locked", message: "The access gate is locked." }],
    [500, { error: "storage", message: "The macro file could not be written or removed." }],
  ];
  r.server.routes["POST /api/macros"] = () => refusals.shift();
  await r.load();
  await r.press("New macro");
  await r.type("macro-name", "AP scan");
  await r.type("macro-step-0-command", "scanall");
  await r.type("macro-step-0-expected", "(unclosed");

  await r.press("Save");
  assert.equal(byId(r.root, "macro-name").getAttribute("aria-invalid"), "true");
  assert.match(byId(r.root, "macro-name-error").textContent, /^Another macro already uses this name/);
  assert.match(r.status(), /^Another macro already uses this name/);
  assert.equal(r.doc.activeElement, byId(r.root, "macro-name"));

  await r.type("macro-name", "AP scan 2");
  await r.press("Save");
  const expected = byId(r.root, "macro-step-0-expected");
  assert.equal(expected.getAttribute("aria-invalid"), "true");
  assert.equal(byId(r.root, "macro-step-0-command").getAttribute("aria-invalid"), null);
  assert.equal(byId(r.root, "macro-step-0-error").textContent, "This is not a valid pattern.");
  assert.equal(r.doc.activeElement, expected);

  await r.press("Save");
  assert.equal(r.status(), "The access gate is locked.");
  await r.press("Save");
  assert.equal(r.status(), "The macro file could not be written or removed.");
  assert.equal(r.failed(), true);
  assert.deepEqual(r.commands(), ["scanall"], "the form keeps what was typed");
  assert.equal(r.parts.count.textContent, "1 macro");
});

test("what happened is said in the status line and repeated beside the form's buttons", async () => {
  const r = rig();
  r.server.routes["POST /api/macros"] = () => [409, { error: "name_taken", field: "name", message: "Taken." }];
  await r.load();
  r.parts.status.textContent = "left over";
  await r.press("New macro");
  assert.equal(r.status(), "", "a form that opens starts with a clean line");
  await r.type("macro-name", "AP scan");
  await r.type("macro-step-0-command", "scanall");
  await r.press("Save");
  const lines = all(r.root, node => node.className === "footnote macro-status macro-status-error");
  assert.deepEqual(lines.map(node => node.textContent), ["Taken.", "Taken."]);
  assert.equal(lines[0], r.parts.status);
  assert.equal(lines[1].getAttribute("aria-hidden"), "true", "only the status line is announced");
  assert.equal(lines[1].parentNode, r.form());
});

test("a save that gets no answer keeps the form and says so", async () => {
  const r = rig();
  r.server.routes["POST /api/macros"] = "offline";
  await r.load();
  await r.press("New macro");
  await r.type("macro-name", "Sweep");
  await r.type("macro-step-0-command", "scanall");
  await r.press("Save");
  assert.equal(r.status(), macros.NO_ANSWER);
  assert.equal(r.failed(), true);
  assert.equal(button(r.root, "Save").disabled, false);
  assert.equal(byId(r.root, "macro-name").value, "Sweep");
});

// Edits to saved macros

test("a saved macro opens in the form, and a change is saved against the revision that was read", async () => {
  const r = await editing();
  assert.equal(r.sent("GET", at("plain:ap_scan")).length, 1);
  assert.equal(byId(r.root, "macro-form-title").textContent, "Editing “AP scan”");
  assert.equal(byId(r.root, "macro-name").value, "AP scan");
  assert.deepEqual(r.commands(), ["scanall", "stopscan"]);
  assert.equal(byId(r.root, "macro-step-1-delay").value, "500");
  assert.equal(r.row("AP scan").className, "on");
  assert.equal(button(r.root, "Save").disabled, true);
  assert.equal(button(r.root, "Revert").disabled, true);
  const mark = all(r.root, node => node.textContent === "unsaved changes")[0];
  assert.equal(mark.shown, false);

  await r.type("macro-step-1-command", "stopscan -f");
  assert.equal(mark.shown, true);
  assert.equal(button(r.root, "Save").disabled, false);
  assert.equal(r.card.isDirty(), true);
  await r.type("macro-step-1-command", "stopscan");
  assert.equal(mark.shown, false, "back to what was saved is not a change");

  await r.type("macro-step-1-command", "stopscan -f");
  r.server.routes["PUT " + at("plain:ap_scan")] = () => [200, { entry: entry({ revision: REV2 }) }];
  await r.press("Save");
  assert.deepEqual(r.sent("PUT", at("plain:ap_scan")).map(call => call.body), [{ revision: REV,
    macro: body({ steps: [step("scanall"), step("stopscan -f", 500)] }) }]);
  assert.equal(r.status(), "Saved “AP scan”.");

  await r.type("macro-description", "Twice.");
  await r.press("Save");
  assert.equal(r.sent("PUT", at("plain:ap_scan"))[1].body.revision, REV2, "the next save uses the new revision");
});

test("a new name replaces the row under the old one", async () => {
  const r = await editing({ list: [entry(), entry({ id: "plain:other", name: "Other" })] });
  r.server.routes["PUT " + at("plain:ap_scan")] = () => [200, { entry: entry({ id: "plain:quick_sweep",
    name: "Quick sweep", revision: REV2 }) }];
  await r.type("macro-name", "Quick sweep");
  await r.press("Save");
  assert.deepEqual(r.rows().map(tr => tr.children[0].children[0].textContent), ["Other", "Quick sweep"]);
  assert.equal(r.row("Quick sweep").className, "on");
  assert.equal(byId(r.root, "macro-form-title").textContent, "Editing “Quick sweep”");
});

test("Save as new sends the form as another macro and leaves the first one alone", async () => {
  const r = await editing();
  const copy = entry({ id: "plain:ap_scan_slow", name: "AP scan slow", revision: REV2 });
  r.server.routes["POST /api/macros"] = () => [201, { entry: copy }];
  await r.type("macro-name", "AP scan slow");
  await r.press("Save as new");
  assert.equal(r.sent("PUT", at("plain:ap_scan")).length, 0);
  assert.equal(r.sent("POST", "/api/macros")[0].body.macro.name, "AP scan slow");
  assert.deepEqual(r.rows().map(tr => tr.children[0].children[0].textContent), ["AP scan", "AP scan slow"]);
  assert.equal(r.status(), "Saved “AP scan slow” as a new macro.");
  assert.equal(byId(r.root, "macro-form-title").textContent, "Editing “AP scan slow”");
});

test("a macro that changed somewhere else is not overwritten, and the page says what to do", async () => {
  const r = await editing();
  r.server.routes["PUT " + at("plain:ap_scan")] = () => [409, { error: "changed_elsewhere", message: "Changed." }];
  await r.type("macro-description", "Mine.");
  await r.press("Save");
  assert.match(r.status(), /changed somewhere else after you opened it, so nothing was saved\. “Revert” loads that version/);
  assert.equal(r.failed(), true);
  assert.equal(byId(r.root, "macro-description").value, "Mine.");
  assert.equal(r.card.isDirty(), true);
});

test("Revert asks, then reads the saved macro again", async () => {
  const r = await editing();
  await r.type("macro-name", "Changed");
  await r.press("Revert");
  assert.equal(byId(r.dialog(), "macro-dialog-title").textContent, "Discard your changes?");
  assert.equal(r.doc.activeElement.textContent, "Keep editing", "the safe answer has the focus");
  await r.press("Keep editing", r.dialog());
  assert.equal(byId(r.root, "macro-name").value, "Changed");

  r.server.routes["GET " + at("plain:ap_scan")] = () => [200, { entry: entry({ revision: REV2 }),
    macro: body({ description: "Changed elsewhere." }), created_at: "then" }];
  await r.press("Revert");
  await r.press("Discard changes", r.dialog());
  assert.equal(byId(r.root, "macro-name").value, "AP scan");
  assert.equal(byId(r.root, "macro-description").value, "Changed elsewhere.");
  assert.equal(r.card.isDirty(), false);
});

test("a firmware written another way is shown as the one it is, without counting as a change", async () => {
  const r = await editing({ list: [entry({ device_protocol: "ghostesp" })] },
    entry({ device_protocol: "ghostesp" }), body({ device_protocol: "ghostesp" }));
  const select = byId(r.root, "macro-firmware");
  assert.equal(select.value, "ghost-esp");
  assert.deepEqual(select.children.map(o => o.textContent), ["Any firmware", "ESP32 Marauder", "Ghost ESP", "Flipper Zero"]);
  assert.equal(r.card.isDirty(), false);
  assert.match(r.calls.at(-1).path, /^\/api\/quick-commands\?firmware=ghostesp$/);

  select.value = "flipper";
  select.fire("change");
  await r.settle();
  assert.equal(r.card.isDirty(), true);
  assert.match(r.calls.at(-1).path, /firmware=flipper$/);
});

test("a firmware the app has no name for keeps its own entry in the list", async () => {
  const r = await editing({ list: [entry({ device_protocol: "marauder-attack" })] },
    entry({ device_protocol: "marauder-attack" }), body({ device_protocol: "marauder-attack" }));
  const select = byId(r.root, "macro-firmware");
  assert.equal(select.value, "marauder-attack");
  assert.equal(select.children.at(-1).textContent, "marauder-attack");
});

// Step controls

test("steps are added, inserted, moved and removed, and the focus follows the work", async () => {
  const r = await editing(undefined, entry({ steps: 3 }), body({ steps: [step("a"), step("b"), step("c")] }));
  const labelled = label => all(r.root, node => node.getAttribute("aria-label") === label)[0];

  labelled("Move step 3 up").click();
  assert.deepEqual(r.commands(), ["a", "c", "b"]);
  assert.equal(r.doc.activeElement.getAttribute("aria-label"), "Move step 2 up");
  r.doc.activeElement.click();
  assert.deepEqual(r.commands(), ["c", "a", "b"]);
  assert.equal(r.doc.activeElement.getAttribute("aria-label"), "Move step 1 down",
    "at the top the Up button is off, so Down takes the focus");
  assert.equal(labelled("Move step 1 up").disabled, true);
  assert.equal(labelled("Move step 3 down").disabled, true);

  labelled("Insert below step 1").click();
  assert.deepEqual(r.commands(), ["c", "", "a", "b"]);
  assert.equal(r.doc.activeElement, byId(r.root, "macro-step-1-command"));
  assert.equal(r.doc.activeElement.getAttribute("aria-label"), "Step 2 command");

  labelled("Remove step 2").click();
  assert.deepEqual(r.commands(), ["c", "a", "b"]);
  assert.equal(r.doc.activeElement, byId(r.root, "macro-step-1-command"));
  labelled("Remove step 3").click();
  assert.equal(r.doc.activeElement, byId(r.root, "macro-step-1-command"), "after the last step, the one before it");
  labelled("Remove step 1").click();
  assert.deepEqual(r.commands(), ["a"]);
  assert.equal(labelled("Remove step 1").disabled, true, "a macro keeps at least one step");

  await r.press("Add step");
  assert.deepEqual(r.commands(), ["a", ""]);
  assert.equal(r.doc.activeElement, byId(r.root, "macro-step-1-command"));
  assert.equal(byId(r.root, "macro-step-1-delay").getAttribute("aria-label"), "Step 2 wait before sending, in milliseconds");
  assert.equal(byId(r.root, "macro-step-1-expected").getAttribute("aria-label"), "Step 2 expected reply");
  assert.equal(r.card.isDirty(), true);
});

test("every step input has a label that names it", async () => {
  const r = await editing();
  for (const id of ["macro-name", "macro-firmware", "macro-description", "macro-step-0-command",
    "macro-step-0-delay", "macro-step-0-expected", "macro-step-1-command"]) {
    const label = all(r.root, node => node.tagName === "LABEL" && node.getAttribute("for") === id)[0];
    assert.ok(label && label.textContent, id + " has no label");
  }
  assert.equal(r.form().getAttribute("role"), "group");
  assert.equal(r.form().getAttribute("aria-labelledby"), "macro-form-title");
});

test("a command picked from the firmware's list fills the empty last step, or becomes a new one", async () => {
  const r = rig({ list: [] });
  await r.load();
  await r.press("New macro");
  const picker = byId(r.root, "macro-picker");
  assert.deepEqual(r.sent("GET", "/api/quick-commands").map(call => call.path), ["/api/quick-commands?firmware=marauder"]);
  assert.equal(picker.disabled, false);
  assert.equal(picker.children[1].getAttribute("label"), "Scanning");
  assert.deepEqual(picker.children[1].children.map(o => [o.value, o.textContent]),
    [["scanall", "Scan all  (scanall)"], ["stopscan", "stopscan"]]);
  assert.equal(button(r.root, "Add command").disabled, true);

  picker.value = "scanall";
  picker.fire("change");
  await r.press("Add command");
  assert.deepEqual(r.commands(), ["scanall"]);
  picker.value = "stopscan";
  picker.fire("change");
  await r.press("Add command");
  assert.deepEqual(r.commands(), ["scanall", "stopscan"]);
  assert.equal(r.doc.activeElement, byId(r.root, "macro-step-1-command"));

  const select = byId(r.root, "macro-firmware");
  select.value = "";
  select.fire("change");
  await r.settle();
  assert.equal(picker.disabled, true);
  assert.equal(picker.children[0].textContent, "Choose a firmware to pick from its commands");
  assert.equal(r.sent("GET", "/api/quick-commands").length, 1, "no firmware, no request");
});

// Leaving the editor or deleting a macro

test("leaving a form with unsaved changes asks first, in the page", async () => {
  const other = entry({ id: "plain:other", name: "Other" });
  const r = await editing({ list: [entry(), other] });
  r.server.routes["GET " + at("plain:other")] = () => [200, { entry: other, macro: body({ name: "Other" }), created_at: "" }];
  await r.type("macro-name", "AP scan changed");

  await r.press("Edit", r.row("Other"));
  const dialog = r.dialog();
  assert.equal(byId(dialog, "macro-dialog-title").textContent, "Discard unsaved changes?");
  assert.match(byId(dialog, "macro-dialog-text").textContent, /^“AP scan” has changes that are not saved\.$/);
  assert.equal(r.sent("GET", at("plain:other")).length, 0);
  dialog.fire("cancel");                                  // Escape
  await r.settle();
  assert.equal(r.dialog(), undefined);
  assert.equal(byId(r.root, "macro-name").value, "AP scan changed");

  for (const leave of ["New macro", "Close"]) {
    await r.press(leave);
    await r.press("Keep editing", r.dialog());
    assert.equal(byId(r.root, "macro-name").value, "AP scan changed", leave);
  }

  await r.press("Edit", r.row("Other"));
  await r.press("Discard changes", r.dialog());
  assert.equal(byId(r.root, "macro-name").value, "Other");
  assert.equal(r.card.isDirty(), false);
});

test("a macro that finishes opening late does not replace the form opened after it", async () => {
  const r = rig();
  r.server.routes["GET " + at("plain:ap_scan")] = () => [200, { entry: entry(), macro: body(), created_at: "" }];
  await r.load();
  button(r.row("AP scan"), "Edit").click();              // its answer has not arrived yet
  button(r.root, "New macro").click();
  await r.settle();
  assert.equal(byId(r.root, "macro-form-title").textContent, "New macro");
  assert.deepEqual(r.commands(), [""]);

  button(r.row("AP scan"), "Edit").click();
  button(r.root, "Close").click();
  await r.settle();
  assert.equal(r.form().shown, false, "nor does it reopen a form that was closed");
});

test("a form with nothing unsaved is left without a question", async () => {
  const r = await editing();
  await r.press("Close");
  assert.equal(r.dialog(), undefined);
  assert.equal(r.form().shown, false);
  assert.equal(r.row("AP scan").className, "");
  assert.equal(r.doc.activeElement, button(r.root, "New macro"));
});

test("Delete asks, then removes the macro with the revision that was read", async () => {
  const r = await editing();
  r.server.routes["DELETE " + at("plain:ap_scan")] = () => [204, undefined];
  await r.press("Delete");
  const dialog = r.dialog();
  assert.equal(byId(dialog, "macro-dialog-title").textContent, "Delete this macro?");
  assert.match(byId(dialog, "macro-dialog-text").textContent, /“AP scan”.*removed from this computer/);
  assert.equal(r.doc.activeElement.textContent, "Cancel");
  await r.press("Cancel", dialog);
  assert.equal(r.sent("DELETE", at("plain:ap_scan")).length, 0);

  await r.press("Delete");
  await r.press("Delete macro", r.dialog());
  assert.deepEqual(r.sent("DELETE", at("plain:ap_scan")).map(call => call.body), [{ revision: REV }]);
  assert.equal(r.parts.count.textContent, "0 macros");
  assert.equal(r.form().shown, false);
  assert.equal(r.status(), "Deleted “AP scan”.");
  assert.equal(r.doc.activeElement, button(r.root, "New macro"));
});

test("a delete the server refuses leaves the macro and the form", async () => {
  const r = await editing();
  r.server.routes["DELETE " + at("plain:ap_scan")] = () => [409, { error: "changed_elsewhere",
    message: "This macro was changed somewhere else after you opened it. Nothing was saved." }];
  await r.press("Delete");
  await r.press("Delete macro", r.dialog());
  assert.equal(r.parts.count.textContent, "1 macro");
  assert.equal(r.form().shown, true);
  assert.match(r.status(), /changed somewhere else/);
  assert.equal(r.failed(), true);
});

test("a macro that is gone when it is opened says so and the list is read again", async () => {
  const r = rig();
  await r.load();
  r.server.list = [];
  await r.press("Edit", r.row("AP scan"));
  assert.equal(r.status(), "That macro no longer exists.");
  assert.equal(r.form().shown, false);
  assert.equal(r.parts.count.textContent, "0 macros");
});

// Recording

test("a recording is started on the selected device, counted as it grows, and opened as a new macro", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/record/start"] = () => [200, { recording: { port: "COM7", steps: 0, dropped: 0 } }];
  r.server.routes["POST /api/macros/record/stop"] = () => [200, { dropped: 0, macro: body({ name: "",
    steps: [step("scanall"), step("stopscan", 1200)] }) }];
  await r.load();
  const bar = all(r.root, node => node.className === "notebar macro-recording")[0];
  assert.equal(bar.shown, false);

  await r.press("Record");
  assert.deepEqual(r.sent("POST", "/api/macros/record/start").map(call => call.body), [{ port: "COM7" }]);
  assert.equal(bar.shown, true);
  assert.equal(bar.children[0].textContent, "Recording what you send to COM7: 0 steps so far.");
  assert.match(r.status(), /^Recording\. Send commands to COM7 from the Console or the Terminal/);
  assert.equal(button(r.root, "Record").disabled, true);
  assert.equal(r.doc.activeElement, button(r.root, "Stop and keep"));

  r.handlers.macro_recording({ port: "COM7", steps: 2, dropped: 0 });
  assert.equal(bar.children[0].textContent, "Recording what you send to COM7: 2 steps so far.");
  r.handlers.macro_recording({ junk: true });
  assert.equal(bar.children[0].textContent, "Recording what you send to COM7: 2 steps so far.");

  await r.press("Stop and keep");
  assert.equal(bar.shown, false);
  assert.equal(byId(r.root, "macro-form-title").textContent, "New macro from a recording");
  assert.deepEqual(r.commands(), ["scanall", "stopscan"]);
  assert.equal(byId(r.root, "macro-step-1-delay").value, "1200");
  assert.equal(r.status(), "Recorded 2 steps. Name the macro and save it.");
  assert.equal(r.doc.activeElement, byId(r.root, "macro-name"));
  assert.equal(r.card.isDirty(), true, "a recording is unsaved work");
  assert.equal(button(r.root, "Record").disabled, false);
});

test("a recording can be discarded, and one with nothing in it opens nothing", async () => {
  const r = rig();
  r.server.routes["POST /api/macros/record/start"] = () => [200, { recording: { port: "COM7", steps: 0, dropped: 0 } }];
  r.server.routes["POST /api/macros/record/stop"] = () => [200, { dropped: 0, macro: body({ name: "", steps: [step("scanall")] }) }];
  await r.load();
  await r.press("Record");
  await r.press("Discard");
  assert.equal(r.status(), "The recording was discarded.");
  assert.equal(r.form().shown, false);

  r.server.routes["POST /api/macros/record/stop"] = () => [200, { dropped: 0, macro: body({ name: "", steps: [] }) }];
  await r.press("Record");
  await r.press("Stop and keep");
  assert.equal(r.status(), "Nothing was sent to COM7 while recording, so there is nothing to keep.");
  assert.equal(r.form().shown, false);
  assert.equal(r.doc.activeElement, button(r.root, "New macro"));
});

test("a recording that is already running is shown, whoever started it", async () => {
  const r = rig({ recording: { port: "COM7", steps: 4, dropped: 0 } });
  await r.load();
  const bar = all(r.root, node => node.className === "notebar macro-recording")[0];
  assert.equal(bar.shown, true);
  assert.equal(bar.children[0].textContent, "Recording what you send to COM7: 4 steps so far.");
  assert.equal(button(r.root, "Record").disabled, true);

  r.handlers.macro_recording(undefined);                 // it was stopped in another tab
  assert.equal(bar.shown, false);
  assert.equal(button(r.root, "Record").disabled, false);

  const fresh = rig();
  fresh.server.routes["POST /api/macros/record/start"] = () => [409, { error: "recording",
    message: "A recording is already running. Stop it first.", recording: { port: "COM8", steps: 1, dropped: 0 } }];
  await fresh.load();
  await fresh.press("Record");
  assert.equal(fresh.status(), "A recording is already running. Stop it first.");
  assert.equal(fresh.failed(), true);
  assert.match(all(fresh.root, node => node.className === "notebar macro-recording")[0].children[0].textContent, /COM8: 1 step so far/);
});

test("recording needs a device, and says so without asking the server", async () => {
  const r = rig({ devices: [] });
  await r.load();
  await r.press("Record");
  assert.equal(r.status(), "Select a connected device to record from.");
  assert.equal(r.sent("POST", "/api/macros/record/start").length, 0);
});

test("starting or keeping a recording over unsaved changes asks first", async () => {
  const r = await editing();
  r.server.routes["POST /api/macros/record/start"] = () => [200, { recording: { port: "COM7", steps: 0, dropped: 0 } }];
  r.server.routes["POST /api/macros/record/stop"] = () => [200, { dropped: 2, macro: body({ name: "", steps: [step("scanall")] }) }];
  await r.type("macro-name", "Changed");
  await r.press("Record");
  await r.press("Keep editing", r.dialog());
  assert.equal(r.sent("POST", "/api/macros/record/start").length, 0);
  await r.press("Record");
  await r.press("Discard changes", r.dialog());
  assert.equal(r.sent("POST", "/api/macros/record/start").length, 1);
  assert.equal(r.form().shown, false);

  await r.press("New macro");
  await r.type("macro-name", "Half written");
  await r.press("Stop and keep");
  await r.press("Keep editing", r.dialog());
  assert.equal(r.sent("POST", "/api/macros/record/stop").length, 0, "the recording goes on");
  await r.press("Stop and keep");
  await r.press("Discard changes", r.dialog());
  assert.match(r.status(), /^Recorded 1 step\. Name the macro and save it\. The recording was full at 128 steps, so the last 2 commands were left out\.$/);
});

// Storage location

test("with encryption on, the page says where a new macro goes and what a plain one is", async () => {
  const locked = rig({ store: { encrypting: true, unlocked: false } });
  await locked.load();
  const note = r => all(r.root, node => node.className === "footnote macro-store" && node.shown).map(node => node.textContent);
  assert.match(note(locked)[0], /access gate is locked/);

  const r = await editing({ store: { encrypting: true, unlocked: true } });
  assert.deepEqual(note(r), ["New macros are saved encrypted.",
    "This macro is a plain file. “Save as new” makes an encrypted copy."]);

  const off = await editing();
  assert.deepEqual(note(off), []);
});
