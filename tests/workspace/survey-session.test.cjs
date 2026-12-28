"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const {open} = require("./panel-page.cjs");
const config = {server: "tests.workspace.test_survey_session", path: "/work/analyze/evidence", hasTouch: true};

function parts(page) {
  const panel = page.locator("#document section").filter({
    has: page.getByRole("heading", {name: "Recon", exact: true})}).last();
  const table = key => panel.locator('[data-path="surveySession.state.' + key + '"]');
  const row = name => table("inputs").locator("tbody tr").filter({hasText: name}).first();
  return {panel, table, row,
    button: name => panel.getByRole("button", {name}).first(),
    tick: name => panel.getByRole("checkbox", {name}),
    says: text => panel.getByText(text).first().waitFor(),
    reads: (name, word) => row(name).filter({hasText: word}).waitFor(),
    dialog: page.locator("dialog[open]"),
    confirm: page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true})};
}

async function shot(page, name) {
  if (process.env.SURVEY_SHOTS) await page.screenshot({path: path.join(process.env.SURVEY_SHOTS, name + ".png")});
}

async function cells(row) {
  return row.locator("th, td").allTextContents();
}

test("a person starts, follows and stops a survey", {timeout: 180000}, async t => {
  const view = await open(t, config);
  const {page} = view;
  let {panel, table, row, button, tick, says, reads, dialog, confirm} = parts(page);
  await says(/No survey since the app started\./);
  await reads("USB-A", "Ready");
  assert.equal(await page.evaluate(() => document.activeElement === document.body
    || !document.activeElement.closest("#document")), true, "opening moves no focus");
  for (const box of await panel.getByRole("checkbox").all()) assert.equal(await box.isChecked(), false);
  await reads("Wi-Fi", "Not checked");
  await button("Check radios").tap();
  await reads("Wi-Fi", "Ready");
  await shot(page, "ready");

  await button(/^Start survey/).tap();
  await says(/Choose at least one input\./);
  await tick(/^Wi-Fi, this computer/).tap();
  await tick(/USB-A/).tap();
  await view.tell("wifi 3");
  await button(/^Start survey/).tap();
  await confirm.waitFor();
  const words = await dialog.innerText();
  assert.match(words, /Wi-Fi, this computer: sends scan requests\./);
  assert.match(words, /USB-A, demo: listens only\./);
  await shot(page, "review");
  await confirm.tap();
  await says(/Running since/);
  await view.tell("hear 1");
  await reads("Wi-Fi", "Running");
  await reads("USB-A", "Running");
  await page.waitForFunction(() => Array.from(
    document.querySelectorAll('[data-path="surveySession.state.inputs"] tbody tr'))
    .filter(line => /Wi-Fi|USB-A/.test(line.textContent))
    .every(line => Number(line.children[2].textContent.replace(/\D/g, "")) > 0));
  await shot(page, "running");

  // The table goes on while a tick is changed in the form.
  await tick(/^Bluetooth, this computer/).tap();
  await view.tell("hear 2");
  await view.tell("hear 3");
  await page.waitForFunction(() => Array.from(
    document.querySelectorAll('[data-path="surveySession.state.inputs"] tbody tr'))
    .some(line => /USB-A/.test(line.textContent) && line.children[2].textContent === "3"));
  assert.equal(await tick(/^Bluetooth, this computer/).isChecked(), true);

  await view.tell("pull USB-A");
  await reads("USB-A", "Lost");
  await shot(page, "lost");
  await view.tell("back USB-A");
  await reads("USB-A", "Running");
  assert.match((await cells(row("USB-A"))).join(" "), /Lost at .* UTC\. Back at .* UTC\./);
  const log = async () => (await panel.innerText()).match(/recon_[\d-]+\.jsonl/)[0];
  const first = await log();
  await page.goto(view.origin + "/work/devices/health");
  await page.goto(view.origin + config.path);
  ({panel, table, row, button, tick, says, reads, dialog, confirm} = parts(page));
  await says(/Running since/);
  assert.equal(await log(), first, "the same run");
  await button("Stop survey").tap();
  await says(/Survey stopped\./);
  await says(/No survey runs\. The last one, recon_/);
  await reads("USB-A", "Released");
  await shot(page, "stopped");
  assert.equal(await view.tell("drive"), true, "a drive starts at once");
  assert.deepEqual(view.errors, []);
});

async function inSight(page, target) {
  assert.ok(await target.evaluate(node => {
    const box = node.getBoundingClientRect();
    return box.top < innerHeight && box.bottom > 0 && box.left < innerWidth && box.right > 0;
  }), "the focus is in sight");
}

async function tabTo(page, target) {
  await target.waitFor();
  for (let n = 0; n < 150; n++) {
    if (await target.evaluate(node => node === document.activeElement)) return inSight(page, target);
    await page.keyboard.press("Tab");
  }
  assert.fail("Cannot tab to " + target);
}

test("keys alone on a narrow screen", {timeout: 180000}, async t => {
  const view = await open(t, config);
  const {page} = view;
  await page.setViewportSize({width: 360, height: 800});
  const {panel, table, button, tick, says, confirm} = parts(page);
  await says(/No survey since the app started\./);
  await tabTo(page, tick(/USB-A/));
  await page.keyboard.press("Space");
  assert.equal(await tick(/USB-A/).isChecked(), true);
  await tabTo(page, button(/^Start survey/));
  await page.keyboard.press("Enter");
  await confirm.waitFor();
  await tabTo(page, confirm);
  await page.keyboard.press("Enter");
  await says(/Running since/);

  const inputs = table("inputs");
  const head = name => inputs.locator("th button").filter({hasText: name});
  await tabTo(page, head("Input").first());
  await page.keyboard.press("Enter");
  assert.match(await inputs.locator("th").first().getAttribute("aria-sort"), /ascending|descending/);
  const ends = () => inputs.locator("tbody tr").filter({hasText: "Deep scan"}).evaluate(line => {
    const note = line.lastElementChild;
    const range = document.createRange();
    range.selectNodeContents(note);
    const text = range.getBoundingClientRect(), port = note.closest(".ct-scroll");
    return note.scrollWidth <= note.clientWidth && text.right > line.cells[0].getBoundingClientRect().right
      && text.right <= port.getBoundingClientRect().left + port.clientWidth + 1;
  });
  for (let n = 0; n < 40 && !await ends(); n++) await page.keyboard.press("ArrowRight");
  assert.ok(await ends(), "the last word of a note is in sight");
  assert.ok(await head("Note").evaluate(node => node === document.activeElement));
  await shot(page, "narrow-note");
  const reads = view.invokes.filter(sent => sent.id === "surveySession.state").length;
  const kept = head("Note").first();
  while (view.invokes.filter(sent => sent.id === "surveySession.state").length < reads + 3) {
    await page.waitForTimeout(200);
    assert.ok(await kept.evaluate(node => node === document.activeElement), "the focus stays");
    await inSight(page, kept);
  }
  await page.keyboard.press("Shift+Tab");
  const stop = button("Stop survey");
  for (let n = 0; n < 150 && !await stop.evaluate(node => node === document.activeElement); n++) {
    await page.keyboard.press("Shift+Tab");
  }
  await inSight(page, stop);
  await page.keyboard.press("Enter");
  await says(/Survey stopped\./);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await shot(page, "narrow-stopped");
  assert.deepEqual(view.errors, []);
});
