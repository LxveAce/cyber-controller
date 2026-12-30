// The editor checks steps and placeholders locally.
// Only the server can validate an expected reply pattern.
const test = require("node:test");
const assert = require("node:assert/strict");
const editor = require("../src/ui/web/static/macro_editor.js");

const REV = "a".repeat(64);
const step = (command, delay_ms = 0, expected_response = "") => ({ command, delay_ms, expected_response });
const macro = (over = {}) => ({ name: "AP scan", description: "", device_protocol: "marauder",
  steps: [step("scanall"), step("stopscan", 500)], ...over });
const entry = (over = {}) => ({ id: "plain:ap_scan", store: "plain", revision: REV, name: "AP scan",
  description: "", device_protocol: "marauder", steps: 2, variables: [], dangerous: false,
  starter: false, ...over });
const fields = found => found.map(item => item.field);

// Macro validation

test("a macro inside every limit has no problem", () => {
  assert.deepEqual(editor.problems(macro()), []);
  assert.deepEqual(editor.problems(macro({
    name: "x".repeat(64), description: "line one\nline two\t" + "d".repeat(494), device_protocol: "",
    steps: Array.from({ length: 128 }, () => step("c".repeat(256), 3600000, "e".repeat(256))) })), []);
});

test("each rule is reported with the field path the server uses", () => {
  const cases = [
    [{ name: "" }, "name"], [{ name: "   " }, "name"], [{ name: "x".repeat(65) }, "name"],
    [{ name: "two\nlines" }, "name"],
    [{ description: "d".repeat(513) }, "description"], [{ description: "bell\u0007" }, "description"],
    [{ steps: [] }, "steps"],
    [{ steps: Array.from({ length: 129 }, () => step("scanall")) }, "steps"],
    [{ steps: [step("scanall"), step("")] }, "steps[1].command"],
    [{ steps: [step("scanall"), step("   ")] }, "steps[1].command"],
    [{ steps: [step("scanall"), step("c".repeat(257))] }, "steps[1].command"],
    [{ steps: [step("scanall"), step("scan\rreboot")] }, "steps[1].command"],
    [{ steps: [step("scanall", -1)] }, "steps[0].delay_ms"],
    [{ steps: [step("scanall", 3600001)] }, "steps[0].delay_ms"],
    [{ steps: [step("scanall", 1.5)] }, "steps[0].delay_ms"],
    [{ steps: [step("scanall", NaN)] }, "steps[0].delay_ms"],
    [{ steps: [step("scanall", 0, "e".repeat(257))] }, "steps[0].expected_response"],
    [{ steps: [step("scanall", 0, "two\nlines")] }, "steps[0].expected_response"],
  ];
  for (const [change, field] of cases) {
    const found = editor.problems(macro(change));
    assert.deepEqual(fields(found), [field], JSON.stringify(change).slice(0, 60));
    assert.ok(found[0].message.length > 10);
  }
});

test("every problem is reported, not only the first", () => {
  const found = editor.problems(macro({ name: "", steps: [step(""), step("ok", -5), step("")] }));
  assert.deepEqual(fields(found), ["name", "steps[0].command", "steps[1].delay_ms", "steps[2].command"]);
  assert.match(found[1].message, /^Step 1 /);
  assert.match(found[3].message, /^Step 3 /);
});

test("whether an expected reply is a valid pattern is left to the server", () => {
  // The server's regex engine accepts named groups like "(?P<n>ok)". JavaScript rejects them.
  assert.deepEqual(editor.problems(macro({ steps: [step("scanall", 0, "(?P<n>ok)")] })), []);
  assert.deepEqual(editor.problems(macro({ steps: [step("scanall", 0, "(unclosed")] })), []);
});

// Step edits

test("a step is inserted where asked, and a position past the end means the end", () => {
  const steps = [step("a"), step("b")];
  assert.deepEqual(editor.insertStep(steps, 1).map(s => s.command), ["a", "", "b"]);
  assert.deepEqual(editor.insertStep(steps, 0, step("z")).map(s => s.command), ["z", "a", "b"]);
  assert.deepEqual(editor.insertStep(steps, 99, step("z")).map(s => s.command), ["a", "b", "z"]);
  assert.deepEqual(editor.insertStep(steps, -3, step("z")).map(s => s.command), ["z", "a", "b"]);
  assert.deepEqual(editor.insertStep(steps, 1)[1], { command: "", delay_ms: 0, expected_response: "" });
  assert.deepEqual(steps.map(s => s.command), ["a", "b"]);
});

test("a step is removed, and moved up or down by one", () => {
  const steps = [step("a"), step("b"), step("c")];
  assert.deepEqual(editor.removeStep(steps, 1).map(s => s.command), ["a", "c"]);
  assert.deepEqual(editor.moveStep(steps, 2, -1).map(s => s.command), ["a", "c", "b"]);
  assert.deepEqual(editor.moveStep(steps, 0, 1).map(s => s.command), ["b", "a", "c"]);
  assert.deepEqual(steps.map(s => s.command), ["a", "b", "c"]);
});

test("a move past either end changes nothing and says so by returning the same list", () => {
  const steps = [step("a"), step("b")];
  assert.equal(editor.moveStep(steps, 0, -1), steps);
  assert.equal(editor.moveStep(steps, 1, 1), steps);
  assert.equal(editor.moveStep(steps, 5, -1), steps);
});

// Placeholder names

test("placeholders are found in the order they first appear, each once", () => {
  assert.deepEqual(editor.variablesOf([step("select -a {{TARGET_INDEX}}"),
    step("attack -t deauth -c {{CHANNEL}} {{TARGET_INDEX}}"), step("reboot")]), ["TARGET_INDEX", "CHANNEL"]);
  assert.deepEqual(editor.variablesOf([step("scanall")]), []);
});

test("a placeholder name is letters, digits and the underscore, in any script", () => {
  assert.deepEqual(editor.variablesOf([step("set {{ЦЕЛЬ}} {{target_2}} {{名前}}")]), ["ЦЕЛЬ", "target_2", "名前"]);
  assert.deepEqual(editor.variablesOf([step("{{}} {NAME} {{A B}} {{A-B}} {{ A }}")]), []);
});

// Unsaved changes

test("a form opened on a saved macro is clean until something differs from it", () => {
  const form = editor.openForm(editor.parseEntry(entry()), macro());
  assert.equal(editor.isDirty(form), false);
  form.draft.steps[1].delay_ms = 750;
  assert.equal(editor.isDirty(form), true);
  form.draft.steps[1].delay_ms = 500;
  assert.equal(editor.isDirty(form), false);
  for (const change of [d => { d.name = "AP sweep"; }, d => { d.description = "x"; },
    d => { d.device_protocol = "flipper"; }, d => { d.steps[0].command = "scanap"; },
    d => { d.steps[0].expected_response = "ok"; }, d => { d.steps = d.steps.slice(0, 1); },
    d => { d.steps = editor.moveStep(d.steps, 0, 1); }]) {
    const changed = editor.openForm(null, macro());
    change(changed.draft);
    assert.equal(editor.isDirty(changed), true, String(change));
  }
});

test("spaces around the name are not a change, because the server drops them", () => {
  const form = editor.openForm(null, macro());
  form.draft.name = "  AP scan ";
  assert.equal(editor.isDirty(form), false);
  assert.equal(editor.payload(form.draft).name, "AP scan");
});

test("editing the form never changes what it was opened from", () => {
  const original = macro();
  const form = editor.openForm(null, original);
  form.draft.steps[0].command = "changed";
  form.draft.steps.push(step("more"));
  assert.equal(original.steps[0].command, "scanall");
  assert.equal(form.base.steps[0].command, "scanall");
  assert.equal(form.base.steps.length, 2);
});

test("a recording has never been saved, so it always counts as unsaved", () => {
  assert.equal(editor.isDirty(editor.openForm(null, macro(), true)), true);
  assert.equal(editor.isDirty(editor.openForm(null, editor.blank())), false);
  assert.deepEqual(editor.blank("marauder"), { name: "", description: "", device_protocol: "marauder",
    steps: [{ command: "", delay_ms: 0, expected_response: "" }] });
});

// Macro list

test("the list is in name order whatever the case, and a save takes the place of what it replaced", () => {
  const a = editor.parseEntry(entry({ id: "plain:zulu", name: "zulu" }));
  const b = editor.parseEntry(entry({ id: "plain:alpha", name: "Alpha" }));
  const twin = editor.parseEntry(entry({ id: "secure:alpha", store: "secure", name: "alpha" }));
  assert.deepEqual(editor.sortMacros([a, twin, b]).map(e => e.id), ["plain:alpha", "secure:alpha", "plain:zulu"]);

  const saved = editor.parseEntry(entry({ id: "plain:alpha", name: "Alpha", steps: 9 }));
  assert.deepEqual(editor.withEntry([a, b], saved, "plain:alpha").map(e => [e.id, e.steps]),
    [["plain:alpha", 9], ["plain:zulu", 2]]);
  const renamed = editor.parseEntry(entry({ id: "plain:mike", name: "Mike" }));
  assert.deepEqual(editor.withEntry([a, b], renamed, "plain:alpha").map(e => e.id), ["plain:mike", "plain:zulu"]);
  assert.deepEqual(editor.withEntry([a, b], renamed, null).map(e => e.id), ["plain:alpha", "plain:mike", "plain:zulu"]);
});

test("one firmware written three ways is one firmware", () => {
  assert.equal(editor.sameFirmware("ghost-esp", "ghostesp"), true);
  assert.equal(editor.sameFirmware("Ghost ESP", "ghost_esp"), true);
  assert.equal(editor.sameFirmware("marauder", "marauder-attack"), false);
});

// Server replies

test("a catalog entry in the documented shape is accepted", () => {
  const parsed = editor.parseEntry(entry({ variables: ["CHANNEL"], dangerous: true, extra: "ignored" }));
  assert.deepEqual(JSON.parse(JSON.stringify(parsed)), entry({ variables: ["CHANNEL"], dangerous: true }));
  assert.equal(Object.isFrozen(parsed), true);
  assert.equal(editor.parseEntry(entry({ id: "secure:скан_точек", store: "secure" })).id, "secure:скан_точек");
});

test("a broken entry is refused", () => {
  const broken = [null, [], "entry", entry({ id: 5 }), entry({ id: "ap_scan" }), entry({ id: "plain:" }),
    entry({ id: "plain:../ap_scan" }), entry({ id: "plain:a.b" }), entry({ id: "plain:a:b" }),
    entry({ store: "secure" }), entry({ store: "elsewhere", id: "elsewhere:x" }), entry({ revision: "abc" }),
    entry({ revision: "A".repeat(64) }), entry({ name: null }), entry({ steps: "2" }), entry({ steps: -1 }),
    entry({ variables: "CHANNEL" }), entry({ variables: [5] }), entry({ dangerous: "no" }),
    entry({ starter: undefined })];
  for (const data of broken) assert.throws(() => editor.parseEntry(data), /unexpected reply/, JSON.stringify(data));
});

test("the list reply is read whole or not at all", () => {
  const body = { macros: [entry({ id: "plain:zulu", name: "zulu" }), entry()],
    skipped: [{ file: "broken.json", reason: "The file is not valid JSON." }],
    store: { encrypting: true, unlocked: false }, recording: { port: "COM7", steps: 3, dropped: 0 },
    firmwares: [{ name: "marauder", label: "ESP32 Marauder" }] };
  const parsed = editor.parseList(body);
  assert.deepEqual(parsed.macros.map(e => e.name), ["AP scan", "zulu"]);
  assert.deepEqual(parsed.skipped, body.skipped);
  assert.deepEqual(parsed.store, body.store);
  assert.deepEqual(parsed.recording, body.recording);
  assert.deepEqual(parsed.firmwares, body.firmwares);
  assert.equal(editor.parseList({ ...body, recording: null }).recording, null);
  for (const bad of [[], { ...body, macros: [entry({ id: 5 })] }, { ...body, skipped: [{ file: 1 }] },
    { ...body, store: { encrypting: "yes", unlocked: false } }, { ...body, store: null },
    { ...body, recording: { port: "COM7" } }, { ...body, firmwares: [{ name: "x" }] },
    { ...body, macros: undefined }]) {
    assert.throws(() => editor.parseList(bad), /unexpected reply/);
  }
});

test("a macro is read with its steps, and a recording may hold none", () => {
  assert.deepEqual(editor.parseMacro({ ...macro(), created_at: "ignored" }), macro());
  assert.deepEqual(editor.parseMacro(macro({ steps: [] })).steps, []);
  for (const bad of [null, macro({ steps: "x" }), macro({ steps: [{ command: "a" }] }),
    macro({ steps: [step("a", "0")] }), macro({ name: 5 }), macro({ steps: [step("a", 1.5)] })]) {
    assert.throws(() => editor.parseMacro(bad), /unexpected reply/);
  }
});

test("the firmware's commands are read, and anything malformed in them is left out", () => {
  assert.deepEqual(editor.parseCommands({ groups: [
    { category: "Scanning", commands: [{ command: "scanall", label: "Scan all", danger: "" },
      { command: "", label: "empty" }, { label: "no command" }, null, { command: "stopscan" }] },
    { category: "Empty", commands: [] }, "junk", { commands: [{ command: "reboot", danger: "lab-only" }] }] }),
  [{ category: "Scanning", commands: [{ command: "scanall", label: "Scan all", danger: "" },
    { command: "stopscan", label: "stopscan", danger: "" }] },
  { category: "", commands: [{ command: "reboot", label: "reboot", danger: "lab-only" }] }]);
  assert.deepEqual(editor.parseCommands(null), []);
  assert.deepEqual(editor.parseCommands({ groups: "x" }), []);
});

test("a refusal gives its word, its field and its sentence, whatever else arrives", () => {
  assert.deepEqual(editor.parseRefusal({ error: "name_taken", field: "name", message: "Taken." }),
    { error: "name_taken", field: "name", message: "Taken." });
  for (const junk of [null, "x", [], { error: 5, field: {}, message: [] }]) {
    assert.deepEqual(editor.parseRefusal(junk), { error: "", field: "", message: "" });
  }
  assert.deepEqual(editor.parseRunRefusal({ error: "This macro needs a value for CHANNEL before it can run.",
    missing: ["CHANNEL"] }), { message: "This macro needs a value for CHANNEL before it can run.",
    missing: ["CHANNEL"], gated: false });
  assert.deepEqual(editor.parseRunRefusal({ error: "COM7 is waiting.", gated: true }),
    { message: "COM7 is waiting.", missing: null, gated: true });
  for (const junk of [{ missing: [] }, { missing: [""] }, { missing: [5] }, { missing: "CHANNEL" }, null]) {
    assert.equal(editor.parseRunRefusal(junk).missing, null);
  }
});

test("only a 403 with a complete board change question can ask for confirmation", () => {
  const changes = ["update", "reset", "join", "restart"].map((change, i) => ({ n: i + 1, change }));
  const body = { needs_confirm: true, label: "Consequences", changes, error: "Check first." };
  const plain = { message: body.error, missing: null, gated: false };
  assert.deepEqual(editor.parseRunRefusal(body, 403), { ...plain, label: body.label, changes });
  for (const status of [400, 409, 500, undefined]) {
    assert.deepEqual(editor.parseRunRefusal(body, status), plain);
  }
  for (const wrong of [
    { needs_confirm: 1 }, { needs_confirm: "true" }, { label: "" }, { label: "  " }, { label: 1 },
    { changes: null }, { changes: [] }, { changes: {} }, { changes: [null] },
    { changes: [changes[0], { n: 2, change: "unknown" }] },
    ...[0, -1, 1.5, "2", true].map(n => ({ changes: [{ n, change: "reset" }] })),
  ]) {
    assert.deepEqual(editor.parseRunRefusal({ ...body, ...wrong }, 403), plain);
  }
});

// Messages

test("the form says what it is editing", () => {
  assert.equal(editor.formTitle(editor.openForm(editor.parseEntry(entry()), macro())), "Editing “AP scan”");
  assert.equal(editor.formTitle(editor.openForm(null, editor.blank())), "New macro");
  assert.equal(editor.formTitle(editor.openForm(null, macro(), true)), "New macro from a recording");
});

test("the page says where a macro is kept only when encryption is on", () => {
  const plain = editor.openForm(editor.parseEntry(entry()), macro());
  const secure = editor.openForm(editor.parseEntry(entry({ id: "secure:ap_scan", store: "secure" })), macro());
  const off = { encrypting: false, unlocked: false }, on = { encrypting: true, unlocked: true };
  const locked = { encrypting: true, unlocked: false };
  assert.equal(editor.storeNote(off, null), "");
  assert.equal(editor.storeNote(off, plain), "");
  assert.equal(editor.storeNote(on, null), "New macros are saved encrypted.");
  assert.match(editor.storeNote(locked, null), /access gate is locked/);
  assert.match(editor.storeNote(on, plain), /plain file.*Save as new/);
  assert.equal(editor.storeNote(on, secure), "This macro is saved encrypted.");
});

test("a recording that was full says how much it left out", () => {
  assert.equal(editor.recordedText(3, 0), "Recorded 3 steps. Name the macro and save it.");
  assert.equal(editor.recordedText(1, 0), "Recorded 1 step. Name the macro and save it.");
  assert.match(editor.recordedText(128, 1), /full at 128 steps, so the last 1 command was left out\.$/);
  assert.match(editor.recordedText(128, 4), /the last 4 commands were left out\.$/);
});

test("a field path names the part of the form that shows its error", () => {
  assert.equal(editor.fieldKey("name"), "name");
  assert.equal(editor.fieldKey("description"), "description");
  assert.equal(editor.fieldKey("device_protocol"), "firmware");
  assert.equal(editor.fieldKey("steps"), "steps");
  assert.equal(editor.fieldKey("steps[2].command"), "step-2");
  assert.equal(editor.fieldKey("steps[11].delay_ms"), "step-11");
  assert.equal(editor.fieldKey("steps[0]"), "step-0");
  assert.equal(editor.fieldKey("macro"), "");
  assert.equal(editor.fieldKey("created_at"), "");
});
