"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

test("Saved logs lists usable files beside a damaged receipt and blocks a taken name", async t => {
  const {page, tell, errors} = await open(t, {
    server: "tests.workspace.test_parity_file_care", path: "/work/capture/library"
  });
  const {broken, occupied} = await tell("held logs");
  const panel = page.getByRole("region", {name: "Saved logs"});
  const button = name => panel.getByRole("button", {name});
  const select = panel.getByRole("combobox", {name: "Operation and recording"});
  await button("List saved logs").click();
  const undo = select.getByRole("option", {name: "Undo · " + occupied});
  await undo.waitFor({state: "attached"});
  assert.ok(await select.getByRole("option", {name: /Quarantine/}).count());
  const warning = panel.getByText("A quarantine record in " + broken +
    " cannot be read. Its copy stays in quarantine. The other logs are listed.", {exact: true});
  assert.ok(await warning.isVisible());
  assert.ok((await warning.boundingBox()).y > (await select.boundingBox()).y);
  await select.selectOption({label: await undo.textContent()});
  await button("Preview file changes").click();
  await panel.getByText("The original name is occupied. Nothing will be replaced.",
    {exact: true}).waitFor();
  assert.equal(await button("Undo quarantine").count(), 0);
  assert.ok(await warning.isVisible());
  assert.deepEqual(errors, []);
});
