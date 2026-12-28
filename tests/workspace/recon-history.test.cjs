"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {readFile} = require("node:fs/promises");
const path = require("node:path");
const {open} = require("./panel-page.cjs");

const FULL = "recon_20261225-140211_full.jsonl";
const config = {server: "tests.workspace.test_route_history", path: "/work/analyze/evidence", hasTouch: true,
  init: () => {
    const make = URL.createObjectURL.bind(URL), drop = URL.revokeObjectURL.bind(URL);
    window.made = [];
    window.dropped = [];
    URL.createObjectURL = blob => { const address = make(blob); window.made.push(address); return address; };
    URL.revokeObjectURL = address => { window.dropped.push(address); drop(address); };
  }};

function parts(page) {
  const panel = page.locator("#document section").filter({
    has: page.getByRole("heading", {name: "Recon history", exact: true})}).last();
  const entries = panel.locator('[data-path="reconHistory.open.entries"]');
  return {panel, entries,
    logs: panel.locator('[data-path="reconHistory.refresh.logs"]'),
    button: name => panel.getByRole("button", {name, exact: true}).first(),
    save: panel.getByRole("button", {name: /^Export log/}).first(),
    tick: name => panel.getByRole("checkbox", {name}),
    says: text => panel.getByText(text).first().waitFor(),
    dialog: page.locator("dialog[open]"),
    confirm: page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true})};
}

async function shot(page, name) {
  if (process.env.HISTORY_SHOTS) await page.screenshot({path: path.join(process.env.HISTORY_SHOTS, name + ".png")});
}

async function saved(page, press) {
  const [download] = await Promise.all([page.waitForEvent("download"), press()]);
  return {name: download.suggestedFilename(), text: await readFile(await download.path(), "utf8")};
}

test("a log is opened, read back and saved", {timeout: 120000}, async t => {
  const view = await open(t, config);
  const {page} = view;
  const {panel, entries, logs, button, save, tick, says, dialog, confirm} = parts(page);
  const row = logs.locator("tbody tr").filter({hasText: FULL});
  await row.waitFor();
  assert.match(await row.innerText(), /14:31:07 UTC, stopped by a person/);
  assert.equal(await panel.getByRole("button", {name: /Export log|Open log/}).count(), 0, "no dead button");
  await shot(page, "history");
  await row.getByRole("button", {name: "Open"}).tap();
  await says(/entries 600 to 101 of 600, newest first\./);
  assert.match(await entries.innerText(), /Name 599/);
  await shot(page, "opened");
  await button("Older").tap();
  await says(/entries 100 to 1 of 600, newest first\./);
  assert.match(await entries.innerText(), /Name 99\b/);
  await view.tell("grow 2");
  await button("Newest").tap();
  await says(/entries 602 to 103 of 602, newest first\./);
  assert.match(await entries.innerText(), /Name 5001/);

  await save.tap();
  await confirm.waitFor();
  assert.match(await dialog.innerText(), /Addresses, names, makers, places and evidence are left out\./);
  await shot(page, "export-review");
  const cut = await saved(page, () => confirm.tap());
  assert.equal(cut.name, FULL.replace("_full", ""));
  assert.equal(cut.text.trimEnd().split("\n").length, 602);
  assert.doesNotMatch(cut.text, /Name \d|02:00:00/);
  await says(/602 entries saved\./);

  await tick(/Include addresses/).tap();
  await tick(/CSV instead/).tap();
  await save.tap();
  await confirm.waitFor();
  assert.match(await dialog.innerText(), /evidence go into the file\./);
  const whole = await saved(page, () => confirm.tap());
  assert.equal(whole.name, FULL.replace("jsonl", "csv"));
  assert.match(whole.text, /^time_utc,.*\n.*,Name 0,/);
  assert.equal(await tick(/Include addresses/).isChecked(), true);
  const [made, dropped] = await page.evaluate(() => [window.made, window.dropped]);
  assert.equal(made.length, 2, "each file is saved once");
  assert.deepEqual(dropped, made.slice(0, 1));
  await shot(page, "saved");
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  assert.deepEqual(await page.evaluate(() => window.dropped), made, "the last one goes with the page");
  assert.deepEqual(view.errors, []);
});

async function tabTo(page, target) {
  await target.waitFor();
  for (let n = 0; n < 200; n++) {
    if (await target.evaluate(node => node === document.activeElement)) {
      assert.ok(await target.evaluate(node => {
        const box = node.getBoundingClientRect();
        return box.top < innerHeight && box.bottom > 0 && box.left < innerWidth && box.right > 0;
      }), "the focus is in sight");
      return;
    }
    await page.keyboard.press("Tab");
  }
  assert.fail("Cannot tab to " + target);
}

test("keys alone on a narrow screen", {timeout: 120000}, async t => {
  const view = await open(t, config);
  const {page} = view;
  await page.setViewportSize({width: 360, height: 800});
  const {logs, button, save, says, confirm} = parts(page);
  const row = logs.locator("tbody tr").filter({hasText: FULL});
  await row.waitFor();
  await tabTo(page, logs.locator("tbody tr[data-path]").first());
  assert.ok(await row.evaluate(node => node === document.activeElement), "the newest log stands first");
  await page.keyboard.press("Enter");
  await says(/entries 600 to 101 of 600/);
  await shot(page, "narrow-open");
  await tabTo(page, button("Older"));
  await page.keyboard.press("Enter");
  await says(/entries 100 to 1 of 600/);
  await page.keyboard.press("Shift+Tab");
  for (let n = 0; n < 200 && !await save.evaluate(node => node === document.activeElement); n++) {
    await page.keyboard.press("Shift+Tab");
  }
  await tabTo(page, save);
  await page.keyboard.press("Enter");
  await tabTo(page, confirm);
  const file = await saved(page, () => page.keyboard.press("Enter"));
  assert.equal(file.text.trimEnd().split("\n").length, 600);
  assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
  await shot(page, "narrow-saved");
  assert.deepEqual(view.errors, []);
});
