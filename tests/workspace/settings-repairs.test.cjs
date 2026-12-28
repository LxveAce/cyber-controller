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
  for (const name of ["preferences", "access"]) {
    test(name + " leaves repairs to the Safety panel at " + width, async t => {
      const {page, posts, disk, errors} = await open(t, name, width, damaged);
      const root = page.locator(name === "preferences" ? ".preferences" : ".access-page");
      await root.waitFor();
      assert.equal(await root.getByRole("switch").count(), 0);
      assert.equal(await root.getByRole("button", {name: /Save as shown|Save Settings/}).count(), 0);
      assert.deepEqual(posts, []);
      assert.deepEqual(await disk(), damaged);
      assert.deepEqual(errors, []);
    });
  }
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
