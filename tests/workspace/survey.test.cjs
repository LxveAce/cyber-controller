"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const {open} = require("./panel-page.cjs");

const config = {server: "tests.workspace.survey_shell", path: "/work/operate/survey", hasTouch: true};

function parts(page) {
  const panel = page.locator("section").filter({has: page.getByRole("heading", {name: "Survey plan"})}).last();
  const button = (name, exact = true) => panel.getByRole("button", {name, exact});
  return {panel, button, country: panel.getByRole("combobox", {name: /^Country/}),
    box: name => panel.getByRole("checkbox", {name, exact: true}),
    start: button("Start run · TX"), stop: button("Stop run"), preview: button("Preview"),
    table: name => panel.getByRole("grid", {name, exact: true}),
    says: words => panel.getByText(words, {exact: true}),
    dialog: page.locator("dialog[open]"),
    confirm: page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true})};
}

async function shot(page, name) {
  if (!process.env.SURVEY_SHOTS) return;
  for (const width of [1280, 390]) {
    await page.setViewportSize({width, height: 900});
    await page.screenshot({path: path.join(process.env.SURVEY_SHOTS, name + "-" + width + ".png")});
  }
  await page.setViewportSize({width: 1280, height: 900});
}

async function ready(t, at = config.path) {
  const view = await open(t, config);
  await view.tell("ready");
  await view.page.goto(view.origin + at);
  await view.page.waitForURL("**" + config.path);
  await view.page.waitForFunction(() => typeof window.workspace?.attempt === "function");
  return {view, page: view.page, at: parts(view.page)};
}

const lines = async view => (await view.tell("lines")).map(line => line.slice(1).split(/[,*]/)[0]);

test("a person plans, reviews, starts and stops a survey", async t => {
  const {view, page, at} = await ready(t, "/#subtab-scanners-plan");
  await at.says("Idle.").waitFor();
  assert.equal(await at.start.count(), 0);
  assert.ok(await at.preview.isDisabled());
  assert.equal(await at.country.inputValue(), "\u0000");
  await shot(page, "empty");

  await at.country.selectOption("US");
  await at.says("Refused. Tick a band or Bluetooth LE. A plan with neither scans nothing.").waitFor();
  assert.equal(await at.start.count(), 0);
  await at.box("2.4 GHz").tap();
  await at.says("1 board planned.").waitFor();
  assert.match(await at.table("Planned boards").innerText(), /North\s+Cable on COM7\s+1, 2, 3, .*11\s+No/);
  assert.deepEqual(await lines(view), []);

  await at.start.tap();
  await at.confirm.waitFor();
  const review = await at.dialog.innerText();
  for (const words of [/TX/, /Country US\. 2\.4 GHz\./, /North \(a1b2c3d4e5f6\)\. Cable on COM7\. Channels 1, 2/,
    /An active scan sends probe requests\./, /becomes ready later is planned and started too/]) {
    assert.match(review, words);
  }
  await shot(page, "review");
  await page.keyboard.press("Escape");
  await at.dialog.waitFor({state: "detached"});
  assert.deepEqual(await lines(view), []);

  await at.start.tap();
  await at.confirm.tap();
  await at.says("Survey started. Sweeping: 1.").waitFor();
  await at.says("Running. 1 of 1 boards sweeping.").waitFor();
  assert.match(await at.table("Boards").innerText(), /North.*Plan 1 accepted\s+Sweeping/);
  assert.deepEqual(await lines(view), ["PLAN", "START"]);
  await page.waitForFunction(button => button.disabled, await at.start.elementHandle());
  assert.equal(await at.start.getAttribute("title"), "A survey is running. Stop it before starting another.");
  await shot(page, "running");

  await at.stop.tap();
  await at.says("Survey stopped. 1 board confirmed.").waitFor();
  await at.says("Idle.").waitFor();
  assert.deepEqual(await lines(view), ["PLAN", "START", "STOP"]);
  const stops = view.invokes.filter(sent => sent.id === "survey.stop");
  assert.deepEqual(stops.map(sent => [sent.status, sent.decision]), [[200, null]]);

  await page.waitForFunction(button => !button.disabled, await at.start.elementHandle());
  await at.start.tap();
  await at.confirm.tap();
  await at.says("Running. 1 of 1 boards sweeping.").waitFor();
  assert.deepEqual(await lines(view), ["PLAN", "START", "STOP", "PLAN", "START"]);
  assert.deepEqual(view.errors, []);
});

test("the keys start a survey, and a reload finds it running", async t => {
  const {view, page, at} = await ready(t);
  await at.country.selectOption("US");
  await at.box("2.4 GHz").press("Space");
  await at.says("1 board planned.").waitFor();
  await at.start.press("Enter");
  await at.confirm.press("Enter");
  await at.says("Running. 1 of 1 boards sweeping.").waitFor();
  await page.reload();
  await at.says("Running. 1 of 1 boards sweeping.").waitFor();
  await at.stop.press("Enter");
  await at.says("Idle.").waitFor();
  assert.deepEqual(await lines(view), ["PLAN", "START", "STOP"]);
  assert.deepEqual(view.errors, []);
});

test("an edited form offers no start for the plan it replaced", async t => {
  const {view, page, at} = await ready(t);
  await at.country.selectOption("GB");
  await at.box("2.4 GHz").check();
  await at.says("1 board planned.").waitFor();
  assert.ok(await at.start.isEnabled());
  await at.box("2.4 GHz").uncheck();
  assert.ok(await at.start.isDisabled());
  await at.says("Refused. Tick a band or Bluetooth LE. A plan with neither scans nothing.").waitFor();
  assert.ok(await at.start.isDisabled());
  await at.box("5 GHz").check();
  await page.waitForFunction(button => !button.disabled, await at.start.elementHandle());
  await at.start.click();
  await at.confirm.waitFor();
  assert.match(await at.dialog.innerText(), /Country GB\. 5 GHz\./);
  await page.keyboard.press("Escape");
  assert.deepEqual(await lines(view), []);
  assert.deepEqual(view.errors, []);
});

test("a board that stays silent after Stop is named", async t => {
  const {view, page, at} = await ready(t);
  await at.country.selectOption("US");
  await at.box("Bluetooth LE").check();
  await at.start.click();
  await at.confirm.click();
  await at.says("Running. 1 of 1 boards sweeping.").waitFor();
  await view.tell("silent");
  await at.stop.click();
  await at.says("No answer from North. It may still be scanning. Stop it by USB on Scanner nodes.").waitFor();
  await at.says("Survey stopped. No board confirmed.").waitFor();
  await page.waitForFunction(() => /Plan 1 accepted\s+No answer/.test(document.body.innerText));
  await shot(page, "silent");
  assert.deepEqual(view.errors, []);
});

test("a board behind a hub says what Stop cannot reach", async t => {
  const view = await open(t, config);
  const {page} = view;
  await view.tell("hub");
  await page.goto(view.origin + config.path);
  const at = parts(page);
  await at.country.selectOption("US");
  await at.box("2.4 GHz").check();
  await at.says("1 board planned.").waitFor();
  assert.match(await at.table("Planned boards").innerText(),
    /Radio through hub a1b2c3d4e5f6\. It takes the plan by radio\. Start and Stop go by cable only\./);
  await at.start.click();
  await at.confirm.waitFor();
  assert.match(await at.dialog.innerText(), /Stop cannot reach West from here\./);
  await shot(page, "hub-review");
  await page.keyboard.press("Escape");
  assert.deepEqual(view.errors, []);
});

test("a run another page owns says where to stop it", async t => {
  const {view, page, at} = await ready(t);
  await view.tell("owned");
  await page.reload();
  const words = "A Drive recording or an Evidence survey runs these boards. Stop it there.";
  await at.says(words).waitFor();
  await at.stop.click();
  await at.says("Refused. " + words).waitFor();
  assert.deepEqual(await lines(view), ["PLAN", "START"]);
  await shot(page, "owned");
  assert.deepEqual(view.errors, []);
});

test("a viewer reads the run and the plan and has no Start or Stop", async t => {
  const {view, page, at} = await ready(t);
  await view.tell("viewer");
  await page.goto(view.origin + config.path);
  await at.says("Idle.").waitFor();
  await at.country.selectOption("US");
  await at.box("5 GHz").check();
  await at.says("1 board planned.").waitFor();
  assert.equal(await at.panel.getByRole("button", {name: /Start run|Stop run/}).count(), 0);
  await shot(page, "viewer");
  assert.deepEqual(view.errors, []);
});
