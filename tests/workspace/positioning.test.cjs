"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const server = "tests.workspace.positioning_shell";
const inventory = "/work/devices/inventory";
const read = "inventory.position";
const button = (page, name) => page.getByRole("button", {name: new RegExp("^" + name + "(?: ·|$)")});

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
  assert.equal(await grid.locator("tbody tr[data-path]").count(), 3);
  assert.ok(await button(page, "Off and release").isDisabled());
  held.release();
  await warning.waitFor({state: "hidden"});
  await page.goto(view.origin + inventory);
  const count = view.invokes.filter(row => row.id === read).length;
  await page.waitForTimeout(2300);
  assert.equal(view.invokes.filter(row => row.id === read).length, count);
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});

const change = "inventory.choosePosition";
const result = page => page.locator('[data-result="inventory.position"]');
const findRow = (page, port) => result(page).locator("tbody tr[data-path]").filter({hasText: port});

async function decision(page, name = "Confirm") {
  const dialog = page.locator("dialog[open]");
  await button(dialog, name).tap();
  await dialog.waitFor({state: "hidden"});
}

async function picture(page, name) {
  if (process.env.POSITION_PROOF) {
    await page.screenshot({path: process.env.POSITION_PROOF + "/" + name + ".png"});
  }
}

test("Review a fallback by keyboard, pin, lose a fix, recover, then stop", {timeout: 90000}, async t => {
  const view = await positioning(t, inventory);
  const {page} = view;
  const grid = result(page).getByRole("grid", {name: "Sources"});
  const name = button(grid, "Use as handheld fallback");
  await findRow(page, "USB-D").locator("td").first().click();
  assert.equal(view.invokes.filter(row => row.id === change).length, 0);
  await picture(page, "before-choice");
  await name.press("Enter");
  await page.locator("dialog[open]").getByText(/Uses every position this port prints/).waitFor();
  await decision(page, "Cancel");
  await name.press("Enter");
  await decision(page);
  await button(grid, "Forget fallback").waitFor();
  await button(findRow(page, "USB-C"), "Pin").tap();
  await decision(page);
  await result(page).getByText("Pinned USB-C", {exact: true}).waitFor();
  await view.tell({lost: true});
  await result(page).getByText(/No usable fix/).waitFor();
  await button(page, "Automatic").tap();
  await decision(page);
  await view.tell({recover: true});
  await result(page).getByText(/Using USB-C/).waitFor();
  await view.tell({reserve: true});
  await result(page).getByText(/Reserved.*Using handheld on USB-D/).waitFor();
  await page.reload();
  await page.getByRole("tab", {name: "Positioning"}).click();
  await button(page, "Read GPS sources").tap();
  await result(page).getByText(/Reserved.*Using handheld on USB-D/).waitFor();
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: width === 390 ? 844 : 900});
    for (const size of ["normal", "largest"]) {
      await page.locator("#workspace").evaluate((el, value) => el.dataset.textSize = value, size);
      await page.waitForTimeout(350);
      await result(page).getByText(/Report UTC/).scrollIntoViewIfNeeded();
      if (width === 1280) {
        const fix = grid.getByRole("columnheader", {name: "Fix", exact: true});
        assert.ok(await fix.evaluate(el => el.getBoundingClientRect().left >
          el.parentElement.firstElementChild.getBoundingClientRect().left));
      }
      await picture(page, "positioning-" + width + "-" + size);
      if (width === 390) {
        await grid.scrollIntoViewIfNeeded();
        await picture(page, "sources-" + width + "-" + size);
      }
    }
  }
  await button(page, "Off and release").tap();
  await decision(page);
  await result(page).getByText(/Detached/).waitFor();
  await view.tell({release: true});
  await page.goto(view.origin + inventory + "?pane=health");
  await page.getByRole("tab", {name: "Positioning"}).click();
  await button(page, "Read GPS sources").tap();
  await result(page).getByText(/Receiver power not controlled here/).waitFor();
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});

test("Viewer sees facts and no changes", async t => {
  const view = await positioning(t, inventory);
  const {page} = view;
  await view.tell({viewer: true});
  await page.reload();
  await page.getByRole("tab", {name: "Positioning"}).click();
  await button(page, "Read GPS sources").tap();
  await result(page).getByText(/No GPS consumer/).waitFor();
  assert.equal(await button(page, "Off and release").count(), 0);
  assert.equal(await button(page, "Pin").count(), 0);
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});

test("Recover a rate refusal and read back a lost confirmation without replay", {timeout: 60000}, async t => {
  const view = await positioning(t, inventory);
  const {page} = view;
  await view.tell({rate: true});
  await page.getByText(/Asked again in/).first().waitFor();
  const recovered = view.hold(row => row.id === read && row.status === 200);
  await recovered.arrived;
  await result(page).getByText("Old report. Read again before relying on it.").waitFor();
  recovered.release();
  await result(page).getByText("Old report. Read again before relying on it.")
    .waitFor({state: "hidden", timeout: 24000});
  await view.tell({lose_reply: true});
  await button(page, "Off and release").tap();
  await decision(page);
  await page.getByText(/State unknown/).first().waitFor();
  await result(page).getByText(/No reader/).waitFor();
  assert.equal(view.invokes.filter(row => row.id === change && row.decision).length, 1);
  assert.deepEqual(view.errors, []);
  assert.equal(await view.tell({}), 0);
});
