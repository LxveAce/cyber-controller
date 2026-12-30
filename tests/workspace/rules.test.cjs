"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const {open} = require("./panel-page.cjs");

const config = {server: "tests.workspace.rules_shell", path: "/work/operate/rules", hasTouch: true};

function parts(page) {
  const panel = page.locator("section").filter({has: page.getByRole("heading", {name: "Rules", exact: true})}).last();
  const button = (name, exact = true) => panel.getByRole("button", {name, exact});
  return {panel, button, table: panel.getByRole("grid", {name: "Rules", exact: true}),
    row: name => panel.getByRole("row").filter({has: page.getByRole("gridcell", {name, exact: true})}),
    box: name => panel.getByLabel(name),
    says: words => panel.getByText(words, {exact: true}),
    add: button("Add rule · WRITES + TX"),
    dialog: page.locator("dialog[open]"),
    confirm: page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true})};
}

async function shot(page, name) {
  for (const width of process.env.RULES_SHOTS ? [390, 1280] : []) {
    await page.setViewportSize({width, height: 900});
    await page.screenshot({path: path.join(process.env.RULES_SHOTS, name + "-" + width + ".png"), fullPage: true});
  }
}

async function ready(t, at = config.path) {
  const view = await open(t, config);
  await view.page.goto(view.origin + at);
  await view.page.waitForURL("**" + config.path);
  await view.page.waitForFunction(() => typeof window.workspace?.attempt === "function");
  return {view, page: view.page, at: parts(view.page)};
}

async function fill(at, name, line) {
  await at.box("Name", {exact: true}).first().fill(name);
  await at.box(/^Send to/).selectOption("COM7");
  await at.box(/^Line to send/).fill(line);
}

test("a person adds, arms, turns off and removes a rule", async t => {
  const {view, page, at} = await ready(t, "/#subtab-xcomm-rules");
  await at.says("No rule yet.").waitFor();
  assert.ok(await at.add.isDisabled());
  await at.panel.getByText(/^A rule that is on sends its line by itself/).waitFor();
  await shot(page, "empty");

  await fill(at, "names", "scanap");
  await at.add.tap();
  await at.confirm.waitFor();
  const safe = await at.dialog.innerText();
  for (const words of [/scanap/, /Sends to COM7 \(marauder\)\./, /Any target\. It waits 30 s/,
    /It is on as soon as it is added\./]) assert.match(safe, words);
  await shot(page, "review");
  await page.keyboard.press("Escape");
  await at.dialog.waitFor({state: "detached"});
  assert.equal(await at.row("names").count(), 0);
  await at.add.tap();
  await at.confirm.tap();
  await at.says("Rule added. It is on.").waitFor();
  await at.row("names").waitFor();
  assert.match(await at.row("names").innerText(), /On\s+scanap\s+COM7/);

  await fill(at, "deauth", "attack -t deauth");
  await at.add.tap();
  await at.confirm.waitFor();
  assert.match(await at.dialog.innerText(), /This line reads as: Lab only\.\s+It is added off\. Enable arms it\./);
  await at.confirm.tap();
  await at.says("Rule added. It is off. Enable arms it.").waitFor();
  const enable = at.row("deauth").getByRole("button", {name: "Enable · WRITES + TX · lab only", exact: true});
  await enable.waitFor();
  assert.match(await at.row("deauth").innerText(), /Off\s+attack -t deauth/);
  assert.deepEqual(await view.tell("see"), ["scanap"]);

  await enable.tap();
  await at.confirm.waitFor();
  assert.match(await at.dialog.innerText(), /“deauth” sends: attack -t deauth/);
  await shot(page, "arm");
  await at.confirm.tap();
  await at.says("“deauth” is armed.").waitFor();
  await at.row("deauth").getByRole("gridcell", {name: "Armed", exact: true}).waitFor();
  assert.match(await at.row("names").innerText(), /Sent\. 20\d\d/);
  await shot(page, "armed");

  await at.button("Turn all off").tap();
  await at.says("2 rules turned off.").waitFor();
  await at.row("deauth").getByRole("gridcell", {name: "Off", exact: true}).waitFor();
  const stops = view.invokes.filter(sent => sent.id === "rules.allOff");
  assert.deepEqual(stops.map(sent => [sent.status, sent.decision]), [[200, null]]);

  await at.row("names").getByRole("button", {name: /^Remove/}).tap();
  await at.confirm.waitFor();
  assert.match(await at.dialog.innerText(), /Removes “names”\. Its state is: Off\./);
  await at.confirm.tap();
  await at.says("“names” is removed.").waitFor();
  await page.waitForFunction(() => !/names/.test(document.querySelector("[data-result='rules.list']")?.innerText || ""));
  assert.equal(await at.row("names").count(), 0);
  await at.row("deauth").waitFor();
  assert.deepEqual(view.errors, []);
});

test("one rule is turned off with the keys, without a question", async t => {
  const {view, page, at} = await ready(t);
  await fill(at, "names", "scanap");
  await at.add.press("Enter");
  await at.confirm.press("Enter");
  const off = at.row("names").getByRole("button", {name: "Disable", exact: true});
  await off.press("Enter");
  await at.says("“names” is off.").waitFor();
  await at.row("names").getByRole("button", {name: /^Enable/}).waitFor();
  assert.equal(await at.dialog.count(), 0);
  assert.deepEqual(await view.tell("see"), []);
  assert.deepEqual(view.errors, []);
});

test("a name that is there is marked and nothing is asked", async t => {
  const {view, page, at} = await ready(t);
  await fill(at, "names", "scanap");
  await at.add.click();
  await at.confirm.click();
  await at.row("names").waitFor();
  await fill(at, "names", "scanall");
  await at.add.click();
  await at.says("Refused. A rule has this name. Remove it first, or choose another name.").first().waitFor();
  assert.equal(await at.dialog.count(), 0);
  assert.equal(await at.row("names").count(), 1);
  assert.deepEqual(view.errors, []);
});

test("a viewer can turn off one rule or all of them, and nothing else", async t => {
  const {view, page, at} = await ready(t);
  for (const name of ["names", "others"]) {
    await fill(at, name, "scanap");
    await at.add.click();
    await at.confirm.click();
    await at.row(name).waitFor();
  }
  await view.tell("viewer");
  await page.goto(view.origin + config.path);
  await at.row("names").waitFor();
  assert.equal(await at.table.getByRole("button", {name: /Enable|Remove/}).count(), 0);
  assert.equal(await at.table.getByRole("button", {name: "Disable", exact: true}).count(), 2);
  assert.equal(await at.add.count(), 0);
  await shot(page, "viewer");
  await at.row("names").getByRole("button", {name: "Disable", exact: true}).tap();
  await at.says("“names” is off.").waitFor();
  await at.row("names").getByRole("gridcell", {name: "Off", exact: true}).waitFor();
  assert.equal(await at.table.getByRole("button", {name: "Disable", exact: true}).count(), 1);
  assert.equal(await at.dialog.count(), 0);
  await at.button("Turn all off").tap();
  await at.says("1 rule turned off.").waitFor();
  assert.deepEqual(await view.tell("see"), []);
  assert.deepEqual(view.errors, []);
});
