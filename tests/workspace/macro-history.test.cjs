"use strict";

// Macros played on simulated boards over the real app, and the runs under History.

const test = require("node:test");
const assert = require("node:assert/strict");
const {join} = require("node:path");
const {open} = require("./panel-page.cjs");

const MACROS = "/work/operate/macros";

async function desk(t, path = MACROS) {
  const view = await open(t, {server: "tests.workspace.macros_board_shell", path, hasTouch: true});
  const section = (page, name) =>
    page.locator("#document section", {has: page.getByRole("heading", {name, exact: true})}).last();
  const at = page => {
    const play = section(page, "Play");
    const press = name => play.getByRole("button", {name, exact: true}).tap();
    return {
      page, play, press,
      runs: section(page, "Runs"),
      dialog: page.locator("dialog[open]"),
      confirm: () => page.locator("dialog[open]").getByRole("button", {name: "Confirm", exact: true}).tap(),
      steps: play.getByRole("list", {name: "Steps on this board"}).getByRole("listitem"),
      status: words => play.getByRole("status").filter({hasText: words}).waitFor(),
      async choose(macro, board = "COM7") {
        await play.getByRole("combobox", {name: "Macro", exact: true}).selectOption({label: macro});
        await play.getByRole("combobox", {name: "Board", exact: true}).selectOption(board);
      }
    };
  };
  return {view, at, ...at(view.page), wire: () => view.tell({}),
    history: async () => at(await view.tab(MACROS + "?pane=history"))};
}

async function shoot(page, name) {
  if (process.env.CC_PICTURES) {
    for (const width of [1280, 390]) {
      await page.setViewportSize({width, height: 900});
      await page.screenshot({path: join(process.env.CC_PICTURES, `${name}-${width}.png`), fullPage: true});
    }
    await page.setViewportSize({width: 1280, height: 900});
  }
}

async function until(check) {
  for (const end = Date.now() + 8000; ;) {
    if (await check()) return;
    assert.ok(Date.now() < end, "it did not happen in time");
    await new Promise(done => setTimeout(done, 50));
  }
}

test("each step's class is read on the chosen board before the macro is played", async t => {
  const {view, page, play, runs, press, dialog, confirm, steps, status, choose, wire} = await desk(t);
  await choose("Survey");
  const start = play.getByRole("button", {name: /^Play\b/});
  assert.ok(await start.isDisabled(), "nothing plays before it was checked");
  await press("Check steps");
  await status("Checked on COM7. Nothing was sent yet.");
  assert.deepEqual(await steps.allTextContents(),
    ["scanap READ", "settings -r WRITES", "attack -t deauth TX · lab-only"]);
  assert.equal(await start.textContent(), "Play · TX · lab-only");
  await shoot(page, "play");

  // A reading speaks for one board only.
  await play.getByRole("combobox", {name: "Board", exact: true}).selectOption("COM8");
  assert.equal(await steps.count(), 0);
  assert.ok(await start.isDisabled());
  await play.getByRole("combobox", {name: "Board", exact: true}).selectOption("COM7");
  await press("Check steps");
  await status("Checked on COM7.");

  await start.tap();
  await dialog.getByText(/Plays “Survey” on COM7 at 1 times the recorded speed/).waitFor();
  assert.match(await dialog.textContent(), /2\. settings -r · WRITES.*3\. attack -t deauth · TX · lab-only/s);
  await shoot(page, "play-review");
  await dialog.getByRole("button", {name: "Cancel", exact: true}).tap();
  await status("Not played.");
  assert.deepEqual((await wire()).COM7, []);

  await start.tap();
  await confirm();
  await status("“Survey” started on COM7. History shows how it ends.");
  await until(async () => (await wire()).COM7.length === 3);
  assert.deepEqual((await wire()).COM7, ["scanap\n", "settings -r\n", "attack -t deauth\n"]);
  assert.deepEqual((await wire()).COM8, []);

  await play.getByRole("link", {name: "History"}).tap();
  const row = runs.getByRole("row", {name: /Survey/});
  await row.filter({hasText: "Played"}).waitFor();
  assert.match(await row.textContent(), /COM7.*1, 2 and 3 of 3/s);
  await shoot(page, "history");
  await page.reload();
  await row.waitFor();
  assert.deepEqual(view.errors, []);
});

test("two presses of Play start one run", async t => {
  const {view, play, press, status, choose, wire} = await desk(t);
  await choose("Quiet", "COM8");
  await press("Check steps");
  await status("Checked on COM8.");
  const box = await play.getByRole("button", {name: "Play · READ"}).boundingBox();
  const [x, y] = [box.x + box.width / 2, box.y + box.height / 2];
  const plays = () => view.invokes.filter(item => item.id === "macros.play").length;
  await view.page.touchscreen.tap(x, y);
  await view.page.touchscreen.tap(x, y);
  await status("“Quiet” started on COM8.");
  // A short macro can be over before the second press of a double press lands.
  await view.page.touchscreen.tap(x, y);
  await until(async () => (await wire()).COM8.length === 1);
  assert.equal(plays(), 1);
  // Meant to be played again, it plays again without another check.
  await press("Play · READ");
  await until(async () => (await wire()).COM8.length === 2);
  assert.equal(plays(), 2);
});

test("a value is asked for, sent, and shown nowhere", async t => {
  const {view, page, play, press, confirm, status, choose, wire, history} = await desk(t);
  await choose("Join lab");
  assert.equal(await play.getByLabel("SECRET_1").getAttribute("type"), "password");
  await play.getByLabel("NAME").fill("TESTONLY_41877");
  await press("Check steps");
  await status("Give a value for SECRET_1, then check again.");
  assert.ok(await play.getByRole("button", {name: "Play", exact: true}).isDisabled());
  await play.getByLabel("SECRET_1").fill("TESTONLY_90215");
  await press("Check steps");
  await status("Checked on COM7.");
  await play.getByRole("button", {name: /^Play\b/}).tap();
  if (await page.locator("dialog[open]").isVisible()) await confirm();
  await status("started on COM7");
  await until(async () => (await wire()).COM7.length === 2);
  assert.deepEqual((await wire()).COM7, ["ssid -a -n TESTONLY_41877\n", "select -a TESTONLY_90215\n"]);
  await page.getByRole("button", {name: "Raw", exact: true}).tap();
  assert.doesNotMatch(await page.locator("body").textContent(), /TESTONLY/);
  const past = await history();
  await past.runs.getByRole("row", {name: /Join lab/}).filter({hasText: "Played"}).waitFor();
  assert.doesNotMatch(await past.page.locator("body").textContent(), /TESTONLY/);
  for (const {reply} of view.invokes) assert.doesNotMatch(JSON.stringify(reply), /TESTONLY/);
  assert.deepEqual(view.errors, []);
});

test("a stop ends a macro that waits, and History follows it", async t => {
  const {view, page, press, status, choose, wire, history} = await desk(t);
  await choose("Long");
  await press("Check steps");
  await status("Checked on COM7.");
  await press("Play · READ");
  await status("started on COM7");
  const past = await history();
  const row = past.runs.getByRole("row", {name: /Long/});
  await row.filter({hasText: "Playing"}).waitFor();
  await shoot(past.page, "history-playing");
  await page.bringToFront();
  await press("Stop playback");
  await status("Every macro that plays was asked to stop.");
  // The list follows the run without a press.
  await past.page.bringToFront();
  await row.filter({hasText: "Ended early"}).waitFor();
  assert.match(await row.textContent(), /1 and 3 of 3/);
  await until(async () => (await wire()).COM7.includes("stopscan\n"));
  assert.ok(!(await wire()).COM7.includes("info\n"));
  assert.deepEqual(view.errors, []);
});

test("a stop is not held up by a play whose reply is still out, and the toolbar has one", async t => {
  const {view, page, press, status, choose, wire} = await desk(t);
  await choose("Long");
  await press("Check steps");
  await status("Checked on COM7.");
  const reply = view.hold(event => event.id === "macros.play" && event.status === 200);
  await press("Play · READ");
  await reply.arrived;
  await until(async () => (await wire()).COM7.length === 1);
  await page.locator("#tools").getByRole("button", {name: "Stop", exact: true}).tap();
  await until(async () => (await wire()).COM7.includes("stopscan\n"));
  reply.release();
  assert.ok(view.invokes.some(item => item.id === "macros.stop" && item.status === 200));
  assert.deepEqual(view.errors, []);
});

test("a play whose reply is lost sends the person to the runs", async t => {
  const {view, page, press, status, choose, history} = await desk(t);
  await choose("Quiet");
  await press("Check steps");
  await status("Checked on COM7.");
  await page.route("**/api/work/invoke", async route => {
    await view.tell({});
    await route.abort();
  }, {times: 1});
  await press("Play · READ");
  await status("The app cannot tell whether “Quiet” started. Open History and look at Runs");
  const past = await history();
  await past.runs.getByText("No macro was played yet.").waitFor();
});

test("a macro changed in the list ends the check", async t => {
  const {view, play, press, steps, status, choose, wire} = await desk(t);
  await choose("Quiet");
  await press("Check steps");
  await status("Checked on COM7.");
  await view.tell({put: {quiet: {name: "Quiet", commands: ["attack -t deauth"]}}});
  await press("Play · READ");
  await status("Not played. This macro was changed after you checked it.");
  assert.deepEqual((await wire()).COM7, []);
  await view.page.getByRole("button", {name: "Reload list"}).tap();
  await until(async () => await steps.count() === 0);
  await press("Check steps");
  await status("Checked on COM7.");
  assert.equal(await play.getByRole("button", {name: /^Play\b/}).textContent(), "Play · TX · lab-only");
});

test("a recording goes to the editor and is kept while the editor is busy", async t => {
  const {view, page, confirm, dialog} = await desk(t);
  const library = page.locator("#document section", {
    has: page.getByRole("heading", {name: "Saved macros", exact: true})}).last();
  const editor = page.getByRole("region", {name: "Editor", exact: true});
  await library.getByLabel(/board/i).first().selectOption({index: 1}).catch(() => {});
  await library.getByRole("button", {name: /^Record/}).tap();
  await dialog.getByText(/Every line sent to it from any page becomes a step/).waitFor();
  await confirm();
  await library.getByText(/^Recording from COM\d/).waitFor();
  await shoot(page, "recording");
  const port = (await library.getByText(/^Recording from COM\d/).textContent()).match(/COM\d/)[0];
  await view.tell({type: [[port, "scanap"], [port, "stopscan"]]});
  await editor.getByLabel("Name").fill("Mine");
  await library.getByRole("button", {name: "Stop and keep"}).tap();
  await editor.getByText(/Discard them and edit the recording\?/).waitFor();
  await editor.getByRole("button", {name: "Keep editing"}).tap();
  assert.equal(await editor.getByLabel("Name").inputValue(), "Mine");
  await library.getByRole("button", {name: "Put it in the editor again"}).tap();
  await editor.getByRole("button", {name: "Discard changes"}).tap();
  await editor.getByText("This recording is not saved yet.").waitFor();
  const steps = editor.getByRole("group", {name: /^Step \d+$/});
  assert.equal(await steps.count(), 2);
  assert.equal(await steps.nth(0).getByLabel("Command").inputValue(), "scanap");
  assert.equal(await steps.nth(1).getByLabel("Command").inputValue(), "stopscan");
  assert.deepEqual(view.errors, []);
});
