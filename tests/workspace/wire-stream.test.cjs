"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

test("A subscription the app turns away is asked again, and the page says it is not following until then",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    if (!rig) return;
    const {page, errors} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const panel = page.locator(".wire-console");
    const head = panel.locator(".dock-line").first();
    const transcript = panel.getByRole("log", {name: "Console transcript"});
    const option = port => page.locator("#device option").filter({hasText: port}).getAttribute("value");
    await page.locator("#device").selectOption(await option("COM7"));
    await head.getByText(/Stream connected/).waitFor();
    await transcript.getByText("[Subscribed to COM7]", {exact: true}).waitFor();

    // A burst of requests spends the budget the app also takes subscriptions from.
    await rig.exhaust();
    await page.locator("#device").selectOption(await option("COM8"));
    await head.getByText(/Not following COM8\. The app is limiting requests\. Trying again in \d+ s\./)
      .waitFor();
    assert.doesNotMatch(await head.textContent(), /Stream connected/);
    // The app's own bracketed refusal arrives as a board line and decides nothing.
    await transcript.getByText("[Rate limited]", {exact: true}).first().waitFor();

    // Once the window has passed, the next try follows the board.
    await rig.later(11);
    await transcript.getByText("[Subscribed to COM8]", {exact: true}).waitFor({timeout: 20000});
    await head.getByText(/^COM8 · marauderConnected · Stream connected$/).waitFor();
    await rig.say("COM8", "LINE FROM COM8");
    await transcript.getByText("LINE FROM COM8", {exact: true}).waitFor();
    assert.deepEqual(await rig.wire("COM8"), []);
    assert.deepEqual(errors, []);
  });

test("A page opened on one board offers only that board in the picker, whatever this tab chose before",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/devices/inventory");
    if (!rig) return;
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/devices/inventory");
    const option = port => page.locator("#device option").filter({hasText: port}).getAttribute("value");
    const com7 = await option("COM7");
    await page.locator("#device").selectOption(await option("COM8"));
    assert.equal(await page.evaluate(() => sessionStorage.getItem("workspace.device")), "COM8");

    await page.goto(rig.origin + "/work/devices/inventory?pane=terminal&device=" + com7);
    const values = await page.locator("#device option").evaluateAll(nodes =>
      nodes.map(node => node.value).filter(Boolean));
    assert.deepEqual(values, [com7]);
    assert.equal(await page.locator("#device").inputValue(), com7);
    const pane = page.locator(".ws-dock").getByRole("tabpanel", {name: "Terminal"});
    const head = pane.locator(".dock-line").first();
    await head.getByText(/^COM7 · marauderConnected/).waitFor();

    const input = pane.getByRole("textbox", {name: "Line for the board"});
    await input.fill("scanap");
    await input.press("Enter");
    await pane.locator(".ws-status [role=status]").getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["scanap\n"]);
    assert.deepEqual(await rig.wire("COM8"), []);
    assert.deepEqual(posts.filter(event => event.id.startsWith("terminal.")).map(event => event.request),
      [{port: "COM7", command: "scanap"}, {port: "COM7", command: "scanap"}]);
    assert.deepEqual(errors, []);
  });
