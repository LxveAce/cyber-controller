"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const server = "tests.workspace.positioning_shell";
const inventory = "/work/devices/inventory";
const read = "inventory.position";
const button = (page, name) => page.getByRole("button", {name, exact: true});

async function positioning(t, path) {
  const view = await open(t, {path, server, hasTouch: true});
  const tab = view.page.getByRole("tab", {name: "Positioning"});
  await tab.waitFor();
  await tab.click();
  assert.equal(view.invokes.filter(row => row.id === read).length, 0);
  await button(view.page, "Read GPS sources").tap();
  await view.page.getByText("No GPS consumer yet.", {exact: false}).first().waitFor();
  return view;
}

test("Inventory shows Positioning on request", async t => {
  const view = await positioning(t, inventory);
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});

test("The Health pane keeps dated rows until the held read arrives", async t => {
  const view = await positioning(t, inventory + "?pane=health");
  const {page} = view;
  const held = view.hold(entry => entry.id === read);
  await held.arrived;
  const warning = page.getByText("Old report. Read again before relying on it.");
  await warning.waitFor();
  const grid = page.getByRole("grid", {name: "Sources"});
  assert.equal(await grid.locator("tbody tr[data-path]").count(), 1);
  held.release();
  await warning.waitFor({state: "hidden"});
  await page.goto(view.origin + inventory);
  const count = view.invokes.filter(row => row.id === read).length;
  await page.waitForTimeout(2300);
  assert.equal(view.invokes.filter(row => row.id === read).length, count);
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});
