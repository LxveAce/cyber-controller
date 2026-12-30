"use strict";

// The Macros page over the real app: its list, the editor and the files they agree on.

const test = require("node:test");
const assert = require("node:assert/strict");
const {join} = require("node:path");
const {open} = require("./panel-page.cjs");
const {placeholders, problem} = require("../../src/ui/web/workspace/pages/operate/macros.js");

const step = (command = "scanap", delay_ms = 0, expected_response = "") =>
  ({command, delay_ms, expected_response});
const draft = change => ({name: "Scan", description: "", device_protocol: "marauder",
  steps: [step()], ...change});

test("a draft that cannot be saved names the step and the field", () => {
  const wrong = change => {
    const {words, field, index} = problem(draft(change));
    return [words, field, index];
  };
  assert.equal(problem(draft()), null);
  assert.deepEqual(wrong({name: " "}), ["Enter a name.", "name", undefined]);
  assert.deepEqual(wrong({steps: [step(), step("")]}), ["Step 2: Enter a command.", "command", 1]);
  for (const delay of [null, 1.5, -1, 3600001]) {
    assert.deepEqual(wrong({steps: [step("a", delay)]}),
      ["Step 1: Wait must be a whole number from 0 to 3,600,000 ms.", "delay_ms", 0]);
  }
  assert.equal(wrong({steps: [step("a", 0, "x".repeat(257))]})[1], "expected_response");
  // 64 emoji are 128 to a script and 64 to the app.
  assert.equal(problem(draft({name: "\u{1f4e1}".repeat(64)})), null);
  assert.match(wrong({steps: Array.from({length: 128}, () => step("é".repeat(256), 0, "é".repeat(256)))})[0],
    /too large to save from this page/);
});

test("placeholder names are listed once, in order", () => {
  assert.deepEqual(placeholders([step("join {{NET}} {{KEY}}"), step("again {{NET}} {{ no }}")]), ["NET", "KEY"]);
});

test("a saved macro opens, changes and is saved, and the list follows", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const library = page.locator("#document > section", {has: page.getByRole("heading", {name: "Saved macros", exact: true})});
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const row = name => library.getByRole("row", {name: new RegExp(name)});
  const status = editor.getByRole("status");
  const confirm = async () => {
    const dialog = page.locator("dialog[open]");
    await dialog.waitFor();
    const words = await dialog.textContent();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
    return words;
  };
  const shoot = async name => {
    if (process.env.CC_PICTURES) {
      for (const width of [1280, 390]) {
        await page.setViewportSize({width, height: 900});
        await page.screenshot({path: join(process.env.CC_PICTURES, `${name}-${width}.png`), fullPage: true});
      }
      await page.setViewportSize({width: 1280, height: 900});
    }
  };

  await row("AP scan").getByRole("button", {name: "Open"}).tap();
  await editor.getByText("Opened: AP scan", {exact: true}).waitFor();
  assert.equal(await editor.getByLabel("Name").inputValue(), "AP scan");
  assert.equal(await editor.getByLabel("Firmware").evaluate(node => node.selectedOptions[0].label), "ESP32 Marauder");
  const steps = editor.getByRole("group", {name: /^Step \d+$/});
  assert.equal(await steps.count(), 2);

  await steps.nth(0).getByRole("button", {name: "Insert below"}).tap();
  await steps.nth(1).getByLabel("Command").fill("list -a");
  await steps.nth(1).getByLabel("Wait (ms)").fill("1.5");
  await editor.getByRole("button", {name: "Save", exact: true}).tap();
  await status.filter({hasText: "Step 2: Wait must be a whole number"}).waitFor();
  assert.ok(await steps.nth(1).getByLabel("Wait (ms)").evaluate(node => node === document.activeElement));
  await steps.nth(1).getByLabel("Wait (ms)").fill("1500");
  await editor.getByText("Opened: AP scan · Unsaved changes").waitFor();
  await shoot("editor");
  await editor.getByRole("button", {name: "Save", exact: true}).tap();
  const words = await confirm();
  assert.match(words, /AP scan.*3 steps/s);
  assert.doesNotMatch(words, /list -a/);
  await status.filter({hasText: "“AP scan” is saved."}).waitFor();
  await editor.getByText("Opened: AP scan", {exact: true}).waitFor();
  await row("AP scan").getByRole("gridcell", {name: "3", exact: true}).waitFor();
  assert.deepEqual((await view.tell({})).ap_scan.steps,
    [step("scanap"), step("list -a", 1500), step("stopscan")]);

  // The next save goes over what the last one left.
  await steps.nth(2).getByRole("button", {name: "Up"}).tap();
  await editor.getByRole("button", {name: "Save", exact: true}).tap();
  await confirm();
  await status.filter({hasText: "“AP scan” is saved."}).waitFor();
  assert.deepEqual((await view.tell({})).ap_scan.steps.map(item => item.command), ["scanap", "stopscan", "list -a"]);

  // Unsaved changes are asked about before another macro takes their place.
  await editor.getByLabel("Description").fill("Mine");
  await row("Join lab").getByRole("button", {name: "Open"}).tap();
  const ask = editor.getByRole("group", {name: "Unsaved changes"});
  await ask.getByText(/Discard them and edit “Join lab”/).waitFor();
  await shoot("unsaved");
  await ask.getByRole("button", {name: "Keep editing"}).tap();
  assert.equal(await editor.getByLabel("Description").inputValue(), "Mine");
  await editor.getByRole("button", {name: "New macro"}).tap();
  await ask.getByText(/start a new macro/).waitFor();
  await row("Join lab").getByRole("button", {name: "Open"}).tap();
  await ask.getByText(/edit “Join lab”/).waitFor();
  await ask.getByRole("button", {name: "Discard changes"}).tap();
  await editor.getByText("Asks for PASSWORD when it is played.").waitFor();
  assert.equal(await editor.getByLabel("Description").inputValue(), "");

  // A macro changed by someone else is not saved over.
  await view.tell({put: {join_lab: draft({name: "Join lab", steps: [step("theirs")]})}});
  await editor.getByLabel("Description").fill("Mine");
  await editor.getByRole("button", {name: "Save", exact: true}).tap();
  await confirm();
  await status.filter({hasText: "Not saved. This macro was changed somewhere else"}).waitFor();
  assert.equal((await view.tell({})).join_lab.steps[0].command, "theirs");
  assert.deepEqual(view.errors, []);
});

test("a file fills the editor and only Save as new keeps it", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const library = page.locator("#document > section", {has: page.getByRole("heading", {name: "Saved macros", exact: true})});
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const pick = body => library.locator("input[type=file]").setInputFiles(
    {name: "shared.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(body))});
  await library.getByRole("row", {name: /AP scan/}).waitFor();
  await pick(draft({name: "Shared", steps: [step("join -a 0 -p hunter2")]}));
  await library.getByText(/Replace credentials with \{\{NAME\}\} placeholders/).waitFor();
  await pick(draft({name: "Shared", steps: [step("attack -t deauth")]}));
  await editor.getByText("This macro came from a file and is not saved yet.").waitFor();
  await editor.getByText(/can transmit or disrupt/).waitFor();
  assert.equal(await editor.getByLabel("Name").inputValue(), "Shared");
  assert.equal((await view.tell({})).shared, undefined);
  await editor.getByRole("button", {name: "Save", exact: true}).tap();
  await editor.getByRole("status").filter({hasText: "Press Save as new."}).waitFor();
  await editor.getByRole("button", {name: "Save as new"}).tap();
  await page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).tap();
  await library.getByRole("row", {name: /Shared.*Transmits/}).waitFor();
  assert.equal((await view.tell({})).shared.steps[0].command, "attack -t deauth");
  assert.ok(!(await library.textContent()).includes("deauth"), "the list's Raw holds no step");
  await library.getByRole("row", {name: /Shared/}).getByRole("button", {name: /Delete/}).tap();
  const dialog = page.locator("dialog[open]");
  await dialog.getByText(/Deletes “Shared”, 1 step/).waitFor();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  await library.getByRole("row", {name: /Shared/}).waitFor({state: "detached"});
  assert.equal((await view.tell({})).shared, undefined);
  assert.deepEqual(view.errors, []);
});

test("a save whose reply is lost is not called saved, and Raw holds no step", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const status = editor.getByRole("status");
  const dialog = page.locator("dialog[open]");
  await editor.getByLabel("Name").fill("Evening");
  await editor.getByLabel("Command").fill("join -a 0 -p hunter2");
  await editor.getByRole("button", {name: "Save as new"}).tap();
  await dialog.getByText(/Saves “Evening”, 1 step/).waitFor();
  assert.ok(!(await dialog.textContent()).includes("hunter2"));
  await dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
  await status.filter({hasText: "Not saved."}).waitFor();
  assert.equal((await view.tell({})).evening, undefined);

  await editor.getByRole("button", {name: "Save as new"}).tap();
  await dialog.waitFor();
  await page.route("**/api/work/invoke", route => route.abort(), {times: 1});
  await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  await status.filter({hasText: "It is not known whether “Evening” was saved."}).waitFor();
  await editor.getByText("Not saved yet · Unsaved changes").waitFor();

  await editor.getByRole("button", {name: "Save as new"}).tap();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  await status.filter({hasText: "“Evening” is saved."}).waitFor();
  await editor.getByLabel("Description").fill("Later");
  await page.getByRole("button", {name: "Raw", exact: true}).tap();
  assert.ok(!(await page.locator("#document").textContent()).includes("hunter2"));
  // The toolbar's Save presses the editor's.
  await page.locator("#tools").getByRole("button", {name: "Save", exact: true}).tap();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  await editor.getByText("Opened: Evening", {exact: true}).waitFor();
  assert.equal((await view.tell({})).evening.description, "Later");
  assert.deepEqual(view.errors, []);
});

test("a reply that comes late belongs to the draft it was sent for", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const status = editor.getByRole("status");
  const dialog = page.locator("dialog[open]");
  const press = name => editor.getByRole("button", {name, exact: true}).tap();
  const write = async (name, command) => {
    await editor.getByLabel("Name").fill(name);
    await editor.getByLabel("Command").fill(command);
  };
  const confirm = () => dialog.getByRole("button", {name: "Confirm", exact: true}).tap();
  const sent = () => view.hold(event => event.id === "macros.copy" && event.status === 200);

  await write("First", "one");
  await press("Save as new");
  let reply = sent();
  await confirm();
  await reply.arrived;
  await press("New macro");
  await press("Discard changes");
  await write("Second", "two");
  reply.release();
  await status.filter({hasText: "“First” is saved."}).waitFor();
  await editor.getByText("Not saved yet · Unsaved changes").waitFor();
  assert.equal(await editor.getByLabel("Name").inputValue(), "Second");
  await press("Save");
  await status.filter({hasText: "Press Save as new."}).waitFor();
  await press("Save as new");
  reply = sent();
  await confirm();
  await reply.arrived;
  // What is typed while the save is on its way stays, and is not called saved.
  await editor.getByLabel("Command").fill("two more");
  reply.release();
  await editor.getByText("Opened: Second · Unsaved changes").waitFor();
  await page.getByRole("row", {name: /Second/}).waitFor();
  assert.equal(await editor.getByLabel("Command").inputValue(), "two more");
  const files = await view.tell({});
  assert.deepEqual([files.first.steps[0].command, files.second.steps[0].command], ["one", "two"]);
  assert.deepEqual(view.errors, []);
});

test("after a save the editor holds what was stored", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const command = editor.getByLabel("Command");
  const save = async name => {
    await editor.getByRole("button", {name, exact: true}).tap();
    await page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).tap();
  };
  await editor.getByLabel("Name").fill("  Example ");
  await command.fill("join -a 0 -p TESTONLY_28102");
  await save("Save as new");
  await editor.getByText("Opened: Example", {exact: true}).waitFor();
  const stored = (await view.tell({})).example.steps[0].command;
  assert.match(stored, /\{\{SECRET_1\}\}/);
  assert.equal(await command.inputValue(), stored);
  assert.equal(await editor.getByLabel("Name").inputValue(), "Example");
  await editor.getByText("Asks for SECRET_1 when it is played.").waitFor();
  await editor.getByText(/took a password out of the steps/).waitFor();
  await editor.getByRole("status").filter({hasText: "“Example” is saved."}).waitFor();
  await page.getByRole("button", {name: "Raw", exact: true}).tap();
  for (const summary of await page.locator("#document summary").all()) await summary.tap();
  assert.ok(!(await page.locator("#document").textContent()).includes("join -a"));

  // When the stored copy cannot be read back, the draft is not called clean.
  await command.fill("scanap");
  await page.route("**/api/work/invoke", route =>
    route.request().postDataJSON().id === "macros.open" ? route.abort() : route.fallback());
  await save("Save");
  await editor.getByRole("status").filter({hasText: "“Example” is saved."}).waitFor();
  await editor.getByText("Opened: Example · Unsaved changes").waitFor();
  assert.deepEqual(view.errors, []);
});

test("a value put back while its save is out still counts as unsaved", async t => {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const description = editor.getByLabel("Description");
  const status = editor.getByRole("status");
  const dialog = page.locator("dialog[open]");
  const press = name => editor.getByRole("button", {name, exact: true}).tap();
  const ask = editor.getByRole("group", {name: "Unsaved changes"});
  const asks = async () => {
    await press("New macro");
    await ask.waitFor();
    await press("Keep editing");
  };
  const reopen = async () => {
    await page.getByRole("row", {name: /AP scan/}).getByRole("button", {name: "Open", exact: true}).tap();
    if (await ask.isVisible()) await press("Discard changes");
    await editor.getByText("Opened: AP scan", {exact: true}).waitFor();
  };
  const cancel = () => dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
  const confirm = () => dialog.getByRole("button", {name: "Confirm", exact: true}).tap();

  // A save that was not sent changed nothing, so the old value is still the saved one.
  await reopen();
  await description.fill("Committed");
  await press("Save");
  await cancel();
  await status.filter({hasText: "Not saved."}).waitFor();
  await description.fill("");
  await editor.getByText("Opened: AP scan", {exact: true}).waitFor();

  // The reply is on its way, and then the stored copy cannot be read.
  await description.fill("Committed");
  await press("Save");
  const save = view.hold(event => event.id === "macros.save" && event.status === 200);
  await confirm();
  await save.arrived;
  await description.fill("");
  await asks();
  const unread = route => route.request().postDataJSON().id === "macros.open" ? route.abort() : route.fallback();
  await page.route("**/api/work/invoke", unread);
  save.release();
  await status.filter({hasText: "“AP scan” is saved."}).waitFor();
  assert.equal((await view.tell({})).ap_scan.description, "Committed");
  await asks();
  await page.unroute("**/api/work/invoke", unread);

  // The reply never comes, so the save may have been made.
  await page.getByRole("row", {name: /AP scan/}).getByRole("button", {name: "Open", exact: true}).tap();
  await press("Discard changes");
  await editor.getByText("Opened: AP scan", {exact: true}).waitFor();
  await description.fill("Again");
  await press("Save");
  await dialog.waitFor();
  await page.route("**/api/work/invoke", route => route.abort(), {times: 1});
  await confirm();
  await status.filter({hasText: "It is not known whether"}).waitFor();
  await description.fill("Committed");
  await asks();
  assert.deepEqual(view.errors, []);
});

// AP scan is saved as "One", and the reply with that save's stored copy is still on its way.
async function saved(t) {
  const view = await open(t, {server: "tests.workspace.macros_shell", path: "/work/operate/macros", hasTouch: true});
  const {page} = view;
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  const dialog = page.locator("dialog[open]");
  const press = name => editor.getByRole("button", {name, exact: true}).tap();
  const answer = name => dialog.getByRole("button", {name, exact: true}).tap();
  const ask = editor.getByRole("group", {name: "Unsaved changes"});
  const description = editor.getByLabel("Description");
  const opened = editor.getByText(/^Opened: /);
  const status = words => editor.getByRole("status").filter({hasText: words}).waitFor();
  const disk = async () => (await view.tell({})).ap_scan.description;
  await page.getByRole("row", {name: /AP scan/}).getByRole("button", {name: "Open", exact: true}).tap();
  await editor.getByText("Opened: AP scan", {exact: true}).waitFor();
  await description.fill("One");
  const copy = view.hold(event => event.id === "macros.open" && event.status === 200);
  await press("Save");
  await answer("Confirm");
  await copy.arrived;
  await status("“AP scan” is saved.");

  // Ends once the editor has dealt with the copy, whatever it made of it.
  async function lands() {
    await page.evaluate(() => {
      window.landed = new Promise(done => document.addEventListener("macroDraft",
        event => done(event.detail.description), {once: true}));
    });
    copy.release();
    assert.equal(await page.evaluate(() => window.landed), "One");
  }
  async function asks() {
    await press("New macro");
    assert.ok(await ask.isVisible(), "New macro dropped an edit without a question");
    assert.equal(await description.inputValue(), "One");
  }
  return {view, page, editor, dialog, press, answer, ask, description, opened, status, disk, lands, asks};
}

const UNSAVED = "Opened: AP scan · Unsaved changes";

for (const [when, done] of [["is on its way", false], ["is done and its copy is not read", true]]) {
  test("an older save's copy does not speak for a later save that " + when, async t => {
    const at = await saved(t);
    await at.description.fill("Two");
    await at.press("Save");
    await at.dialog.waitFor();
    await at.lands();
    const reply = at.view.hold(event => event.id === "macros.save" && event.status === 200);
    await at.answer("Confirm");
    await reply.arrived;
    await at.description.fill("One");
    if (done) {
      await at.page.route("**/api/work/invoke", route =>
        route.request().postDataJSON().id === "macros.open" ? route.abort() : route.fallback());
      const unread = at.page.waitForEvent("requestfailed", request =>
        request.postDataJSON()?.id === "macros.open");
      reply.release();
      await unread;
      await at.status("“AP scan” is saved.");
    }
    assert.equal(await at.disk(), "Two");
    assert.equal(await at.opened.textContent(), UNSAVED);
    await at.asks();
    reply.release();
    assert.deepEqual(at.view.errors, []);
  });
}

test("an older save's copy does not speak for a later save that may have been made", async t => {
  const at = await saved(t);
  await at.description.fill("Two");
  await at.press("Save");
  await at.dialog.waitFor();
  await at.page.route("**/api/work/invoke", route => route.abort(), {times: 1});
  await at.answer("Confirm");
  await at.status("It is not known whether");
  await at.description.fill("One");
  await at.lands();
  assert.equal(await at.opened.textContent(), UNSAVED);
  await at.asks();
  assert.deepEqual(at.view.errors, []);
});

test("a later save that is cancelled leaves the older save's copy the saved one", async t => {
  const at = await saved(t);
  await at.description.fill("Two");
  await at.press("Save");
  await at.dialog.waitFor();
  await at.lands();
  await at.answer("Cancel");
  await at.status("Not saved.");
  assert.equal(await at.opened.textContent(), UNSAVED);
  await at.description.fill("One");
  assert.equal(await at.opened.textContent(), "Opened: AP scan");
  assert.equal(await at.disk(), "One");
  assert.deepEqual(at.view.errors, []);
});

test("a save's copy that comes after New macro leaves the new draft alone", async t => {
  const at = await saved(t);
  await at.press("New macro");
  await at.press("Discard changes");
  await at.editor.getByText("Not saved yet", {exact: true}).waitFor();
  await at.lands();
  assert.equal(await at.editor.getByLabel("Name").inputValue(), "");
  assert.equal(await at.ask.isVisible(), false);
  await at.editor.getByText("Not saved yet", {exact: true}).waitFor();
  assert.deepEqual(at.view.errors, []);
});

test("a copy of another revision says nothing about this one", async t => {
  const at = await saved(t);
  await at.page.evaluate(() => document.dispatchEvent(new CustomEvent("macroDraft", {cancelable: true,
    detail: {entry: "plain:ap_scan", revision: "0".repeat(64), name: "AP scan", description: "Zero",
      device_protocol: "marauder", steps: [{command: "scanap", delay_ms: 0, expected_response: ""}],
      notes: [], reading: true}})));
  assert.equal(await at.description.inputValue(), "One");
  assert.equal(await at.opened.textContent(), UNSAVED);
  assert.equal(await at.ask.isVisible(), false);
  await at.lands();
  assert.equal(await at.opened.textContent(), "Opened: AP scan");
  assert.deepEqual(at.view.errors, []);
});
