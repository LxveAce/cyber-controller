"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const {open} = require("./panel-page.cjs");

const inventory = "/work/devices/inventory";
const marker = "20characters-marker-";
const NOTE = "A name you give lasts until you take it back, unplug the board or close the app. " +
  "While a board has no name, a new press of STOP ALL sends it nothing.";
const button = (scope, name) => scope.getByRole("button", {name: new RegExp("^" + name + "(?: ·|$)")});
const region = page => page.locator('[data-result="boardGate.read"]');
const section = page => page.locator(':has(> [data-result="boardGate.read"])');
const field = (page, name) => page.locator(`[data-family="boardGate.${name[0]}"] [data-field="${name[1]}"]`);
const row = (page, port) => region(page).locator("tbody tr[data-path]").filter({hasText: port});

async function boards(t, path = inventory) {
  const view = await open(t, {path, server: "tests.workspace.board_gate_shell", hasTouch: true});
  await row(view.page, "COM7").first().waitFor();
  return view;
}

async function review(page, answer) {
  const dialog = page.locator("dialog[open]");
  await dialog.waitFor();
  const text = await dialog.innerText();
  await button(dialog, answer).tap();
  await dialog.waitFor({state: "hidden"});
  return text;
}

async function picture(page, name) {
  for (const width of process.env.BOARD_GATE_PROOF ? [1280, 390] : []) {
    await page.setViewportSize({width, height: 900});
    await page.locator("div[data-family='boardGate.read']").scrollIntoViewIfNeeded();
    await page.waitForTimeout(200);
    await page.screenshot({path: `${process.env.BOARD_GATE_PROOF}/${name}-${width}.png`, fullPage: true});
  }
  await page.setViewportSize({width: 1280, height: 900});
}

// Everything a page keeps or shows, by the place it is in.
async function surfaces(view) {
  const {page} = view;
  const kept = await page.evaluate(() => ({
    drawn: document.documentElement.outerHTML,
    fields: [...document.querySelectorAll("input, textarea, select")].map(el => el.value).join("\n"),
    storage: JSON.stringify([{...localStorage}, {...sessionStorage}]),
    address: location.href + JSON.stringify(history.state),
  }));
  await page.locator(".palette-trigger").click();
  await page.locator(".ws-palette input").fill("unlock");
  kept.palette = await page.locator(".ws-palette").innerHTML();
  await page.keyboard.press("Escape");
  kept.replies = JSON.stringify(view.invokes.map(entry => entry.reply));
  kept.console = view.consoled.concat(view.errors).join("\n");
  return kept;
}

const holding = (kept, word) => Object.keys(kept).filter(name => kept[name].includes(word));

test("A wrong password costs one try, leaves no trace, and the right one starts the board", {timeout: 120000}, async t => {
  const view = await boards(t);
  const {page} = view;
  await picture(page, "waiting");
  assert.equal(await field(page, ["name", "firmware"]).isVisible(), true);
  await field(page, ["unlock", "password"]).fill(marker);
  await button(row(page, "COM7"), "Unlock COM7").tap();
  await page.locator("dialog[open]").waitFor();
  assert.deepEqual(holding(await page.locator("dialog[open]").evaluate(el => ({review: el.outerHTML})), marker), []);
  await picture(page, "review");
  await page.setViewportSize({width: 390, height: 900});
  const last = await page.locator("dialog[open]").getByText(/It may be the last/).evaluate(pre => {
    const text = pre.firstChild;
    const from = text.data.indexOf("It may be the last");
    const range = document.createRange();
    range.setStart(text, from);
    range.setEnd(text, text.data.indexOf("after the last", from) + "after the last".length);
    return Math.max(...[...range.getClientRects()].map(rect => rect.right));
  });
  assert.ok(last <= 390, `the warning ends at ${last}`);
  await page.setViewportSize({width: 1280, height: 900});
  const cancelled = await review(page, "Cancel");
  assert.match(cancelled, /Send this password once to COM7/);
  assert.match(cancelled, /It may be the last/);
  assert.deepEqual((await view.tell({})).COM7, []);

  await field(page, ["unlock", "password"]).fill(marker);
  await button(row(page, "COM7"), "Unlock COM7").tap();
  await review(page, "Confirm");
  await page.getByText("COM7 refused the password. 2 tries are left.", {exact: false}).first().waitFor();
  assert.deepEqual((await view.tell({})).COM7, ["unlock " + marker + "\n"]);
  await picture(page, "refused");
  const kept = await surfaces(view);
  assert.deepEqual(holding(kept, marker), []);
  for (const place of ["drawn", "replies"]) assert.match(kept[place], /COM7/);
  assert.match(kept.palette, /Unlock|command/i);
  await page.evaluate(word => localStorage.setItem("planted", word), marker);
  assert.deepEqual(holding(await surfaces(view), marker), ["storage"]);
  await page.evaluate(() => localStorage.removeItem("planted"));

  await view.tell({reset: true});
  await field(page, ["unlock", "password"]).fill("right one");
  await button(row(page, "COM7"), "Unlock COM7").tap();
  assert.match(await review(page, "Confirm"), /2 tries are left/);
  await page.getByText("COM7 took the password and starts its firmware.", {exact: false}).first().waitFor();
  await page.getByText("No board waits", {exact: false}).first().waitFor();
  assert.equal(await field(page, ["unlock", "password"]).isVisible(), false);
  assert.deepEqual(view.errors, []);
});

test("A name given by hand changes what STOP ALL sends, and can be taken back", {timeout: 120000}, async t => {
  const view = await boards(t);
  const {page} = view;
  await section(page).getByText(NOTE, {exact: true}).waitFor();
  assert.match(await row(page, "COM8").innerText(), /Nobody/);
  assert.doesNotMatch(await section(page).innerText(), /STOP ALL plan/i);
  await field(page, ["name", "firmware"]).selectOption({label: "Ghost ESP"});
  await button(row(page, "COM8"), "Name by hand").tap();
  assert.match(await review(page, "Confirm"), /While COM8 has this name, STOP ALL sends it only the stop line of Ghost ESP\./);
  await row(page, "COM8").filter({hasText: "You, not proven"}).waitFor();
  await picture(page, "named");
  await button(row(page, "COM8"), "Take back my choice").tap();
  // A name changes the page's list of boards, so the page reads it again before the next review.
  await region(page).getByText("The page changed.", {exact: false}).first().waitFor();
  await button(row(page, "COM8"), "Take back my choice").tap();
  await review(page, "Confirm");
  await row(page, "COM8").filter({hasText: "Nobody"}).waitFor();
  assert.deepEqual((await view.tell({})).COM8, []);
  assert.deepEqual(view.errors, []);
});

test("The older pane keeps its address and opens at the boards that wait", async t => {
  const view = await boards(t, inventory + "?pane=identity");
  const {page} = view;
  const unlock = button(row(page, "COM7"), "Unlock COM7");
  assert.equal(await unlock.count(), 1);
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    await page.reload();
    await unlock.waitFor();
    await page.waitForFunction(el => {
      const {top, bottom} = el.getBoundingClientRect();
      return top >= 0 && bottom <= innerHeight;
    }, await unlock.elementHandle(), {timeout: 5000}).catch(async () => assert.fail(
      `At ${width} Unlock lies at ${await unlock.evaluate(el => el.getBoundingClientRect().top)}`));
    await page.waitForFunction(() => document.activeElement.textContent.startsWith("Locked and unnamed boards"));
    if (process.env.BOARD_GATE_PROOF) {
      await page.screenshot({path: `${process.env.BOARD_GATE_PROOF}/landed-${width}.png`});
    }
  }
  assert.deepEqual(view.errors, []);
});
