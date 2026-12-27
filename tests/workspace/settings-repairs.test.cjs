"use strict";

const {test} = require("node:test");
const assert = require("node:assert/strict");
const open = require("./settings-repairs.cjs");

const damaged = {serial: {default_baud: "broken"}, safety: {confirm_dangerous: 5},
  security: {secure_container: null}};
const repaired = {serial: {default_baud: 115200}, safety: {confirm_dangerous: true},
  security: {secure_container: true}};
const encryption = "Encrypt saved macros · On, the saved value could not be read";

for (const width of [1280, 390]) {
  const press = button => width === 390 ? button.tap() : button.click();
  test("Preferences saves the displayed repairs at " + width, async t => {
    const {page, posts, disk, read, errors} = await open(t, "preferences", width, damaged);
    const root = page.locator(".preferences");
    assert.match(await root.innerText(), /serial.default_baud/);
    assert.match(await root.innerText(), /Encrypt saved macros could not be read/);
    const save = {name: /^Save Settings/};
    await press(root.getByRole("button", save));
    const review = root.getByRole("dialog");
    assert.ok((await review.innerText()).includes(encryption));
    assert.doesNotMatch(await review.innerText(), /Default baud/);
    assert.deepEqual(posts, []);
    await press(review.getByRole("button", save));
    await root.getByText("Settings saved.", {exact: true}).waitFor();
    const switches = {safety: repaired.safety, security: repaired.security};
    assert.deepEqual(posts, [switches]);
    assert.deepEqual(await disk(), {...switches, serial: damaged.serial});
    assert.match((await read()).invalid, /serial.default_baud/);
    assert.doesNotMatch(await root.innerText(), /Encrypt saved macros could not be read/);
    assert.deepEqual(errors, []);
  });

  test("Access can save On without switching encryption off at " + width, async t => {
    const {page, posts, disk, read, errors} = await open(t, "access", width, damaged);
    const root = page.locator(".access-page");
    assert.match(await root.innerText(), /serial.default_baud/);
    assert.match(await root.innerText(), /Encrypt saved macros could not be read/);
    const save = root.getByRole("button", {name: /Save as shown · Encrypt saved macros/});
    await press(save);
    const review = root.getByRole("dialog");
    assert.ok((await review.innerText()).includes(encryption));
    assert.match(await review.innerText(), /saving a macro requires an unlocked access gate/);
    assert.deepEqual(posts, []);
    await press(review.getByRole("button", {name: "Save setting", exact: true}));
    await save.waitFor({state: "detached"});
    assert.deepEqual(posts, [{security: repaired.security}]);
    assert.deepEqual(await disk(), {...damaged, security: repaired.security});
    assert.deepEqual((await read()).rejected, ["safety.confirm_dangerous", "serial.default_baud"]);
    assert.doesNotMatch(await root.innerText(), /Encrypt saved macros could not be read/);
    assert.match(await root.innerText(), /serial.default_baud/);
    assert.deepEqual(errors, []);
  });
}

test("Settings saves the shown port, speeds and switches without replacing a valid field", async t => {
  const {page, posts, disk, read, errors} = await open(t, "legacy", 1280, {
    ...damaged, serial: {...damaged.serial, default_port: 9}, flash: {flash_baud: false},
    safety: {...damaged.safety, connect_on_arrival: "false", identify_on_connect: true}
  });
  const questions = [];
  page.on("dialog", async dialog => { questions.push(dialog.message()); await dialog.accept(); });
  await page.locator("#set-save").click();
  await page.locator("#set-status").filter({hasText: "saved ✓"}).waitFor();
  const edits = {...repaired, serial: {...repaired.serial, default_port: ""}, flash: {flash_baud: null},
    safety: {...repaired.safety, connect_on_arrival: false}};
  assert.deepEqual(posts, [edits]);
  assert.ok(questions[0].includes(encryption));
  assert.deepEqual(await disk(), {...edits, safety: {...edits.safety, identify_on_connect: true}});
  assert.equal((await read()).invalid, undefined);
  assert.deepEqual(errors, []);
});
