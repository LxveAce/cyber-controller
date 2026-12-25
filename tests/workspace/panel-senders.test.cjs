"use strict";

// A described command is reached from its control, its menu row, the palette and its
// shortcut, and each sends the same request. Its acts are acknowledged as every act is.
const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./panel-page.cjs");

const PANEL = "section:has(> h2:text-is('Specimen'))";

async function until(check, what) {
  for (let tries = 0; !await check(); tries++) {
    assert.ok(tries < 200, what);
    await new Promise(resolve => setTimeout(resolve, 50));
  }
}

async function menuRow(page) {
  await page.locator("#menus").getByRole("menuitem", {name: "Tools", exact: true}).click();
  for (const label of ["Operate", "Broadcast", "Specimen"]) {
    await page.getByRole("menu").getByText(label, {exact: true}).click();
  }
  return page.getByRole("menu").getByRole("menuitem", {name: /^Note\b/});
}

async function paletteRow(page) {
  await page.locator("body").press("Control+K");
  const input = page.getByRole("combobox", {name: "Find a page or command"});
  await input.fill("Note");
  return input;
}

test("the control, the menu, the palette and the shortcut send the same request", {timeout: 90000}, async t => {
  const view = await open(t);
  if (!view) return;
  const {page, invokes} = view;
  const panel = page.locator(PANEL);
  const note = panel.locator("[data-family='specimen.note'] [data-field=note]");
  const control = panel.locator("button[data-command='specimen.note']");
  const dialog = page.locator("dialog[open]");
  const confirmed = () => invokes.filter(entry => entry.id === "specimen.note" && entry.decision);
  const confirm = async count => {
    await dialog.waitFor();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    await until(() => confirmed().length === count, "send " + count + " did not arrive");
    await panel.locator("[data-result='specimen.note'] [data-path='specimen.note.count'] output")
      .getByText(String(count), {exact: true}).waitFor();
  };

  await note.fill("four ways");
  await control.click();
  await confirm(1);

  await (await menuRow(page)).click();
  await confirm(2);

  const palette = await paletteRow(page);
  await palette.press("Enter");
  await confirm(3);

  await page.locator("body").press("Control+G");
  await confirm(4);

  assert.deepEqual(confirmed().map(entry => entry.request), Array(4).fill({note: "four ways"}));
  assert.equal(new Set(confirmed().map(entry => entry.requestId)).size, 4);

  // With the field open, the menu and the palette say why and the shortcut shows the field.
  await note.fill("");
  const before = invokes.length;
  const row = await menuRow(page);
  assert.equal(await row.getAttribute("aria-disabled"), "true");
  assert.match(await row.textContent(), /Specimen: Enter note\./);
  await row.click({force: true});
  await page.keyboard.press("Escape");
  const input = await paletteRow(page);
  const option = page.getByRole("option", {name: /^Note\b/});
  assert.match(await option.textContent(), /Specimen: Enter note\./);
  await input.press("Enter");
  await page.keyboard.press("Escape");
  await page.locator("dialog[open]").waitFor({state: "detached"});
  await page.evaluate(() => document.activeElement?.blur());
  await page.locator("body").press("Control+G");
  await until(() => note.evaluate(node => node === document.activeElement), "the note field has no focus");
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.deepEqual(invokes.slice(before).filter(entry => entry.id === "specimen.note"), []);
  assert.deepEqual(view.errors, []);
});

test("an act on screen is acknowledged, and one whose reply never came stays listed", {timeout: 90000}, async t => {
  const view = await open(t);
  if (!view) return;
  const {page, invokes, origin} = view;
  const panel = page.locator(PANEL);
  const note = panel.locator("[data-family='specimen.note'] [data-field=note]");
  const control = panel.locator("button[data-command='specimen.note']");
  const dialog = page.locator("dialog[open]");
  const listed = () => page.evaluate(async () => (await (await fetch("/api/work/outcomes")).json()).unseen);

  await note.fill("shown");
  await control.click();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  await panel.locator("[data-result='specimen.note'] [data-path='specimen.note.count']").waitFor();
  const shown = invokes.find(entry => entry.id === "specimen.note" && entry.decision);
  await until(async () => !(await listed()).some(entry => entry.requestId === shown.requestId),
    "the act on screen is still listed");

  const held = view.hold(entry => entry.id === "specimen.note" && entry.decision);
  await note.fill("never shown");
  await control.click();
  await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
  const lost = await held.arrived;
  assert.equal(lost.status, 200);
  await page.goto(origin + "/work/operate/calculator");
  await page.waitForFunction(() => !!window.workspace);
  held.release();
  const entries = await listed();
  const entry = entries.find(item => item.requestId === lost.requestId);
  assert.ok(entry, "the act whose reply was held back is not listed");
  assert.equal(entry.id, "specimen.note");
  assert.equal(entry.state, "done");
  assert.ok(!entries.some(item => item.requestId === shown.requestId));
  assert.deepEqual(view.errors, []);
});
