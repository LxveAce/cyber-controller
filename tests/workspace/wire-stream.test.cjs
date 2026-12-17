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
    // The app's own bracketed refusal comes as its notice and decides nothing.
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

test("Back on a board after a refused subscription, the page shows none of its lines until the retry is taken",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    if (!rig) return;
    const {page, errors} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const panel = page.locator(".wire-console");
    const head = panel.locator(".dock-line").first();
    const transcript = panel.getByRole("log", {name: "Console transcript"});
    const option = port => page.locator("#device option").filter({hasText: port}).getAttribute("value");
    const shown = text => transcript.getByText(text, {exact: true});

    // A: COM7 is followed and its lines show.
    await page.locator("#device").selectOption(await option("COM7"));
    await shown("[Subscribed to COM7]").waitFor();
    await rig.say("COM7", "FIRST FROM COM7");
    await shown("FIRST FROM COM7").waitFor();

    // B: the page lets COM7 go as it follows COM8.
    await page.locator("#device").selectOption(await option("COM8"));
    await shown("[Subscribed to COM8]").waitFor();
    await rig.say("COM7", "COM7 WHILE ON COM8");

    // Back to A with the budget spent: the app turns the subscription away.
    await rig.exhaust();
    await page.locator("#device").selectOption(await option("COM7"));
    await head.getByText(/Not following COM7\. The app is limiting requests\. Trying again in \d+ s\./)
      .waitFor();
    await shown("[Rate limited]").first().waitFor();
    assert.equal(await transcript.locator(".ws-warning").filter({hasText: "[Rate limited]"})
      .first().locator(".dock-badge").textContent(), "Notice");
    // The board goes on printing while the page waits to ask again.
    await rig.say("COM7", "COM7 WHILE REFUSED");
    await rig.say("COM7", "[Subscribed to COM7]");

    // The retry is taken once the window has passed, and only then do COM7's lines show.
    await rig.later(11);
    await head.getByText(/^COM7 · marauderConnected · Stream connected$/).waitFor({timeout: 20000});
    await rig.say("COM7", "AFTER THE RETRY");
    await shown("AFTER THE RETRY").waitFor();
    assert.equal(await shown("COM7 WHILE ON COM8").count(), 0);
    assert.equal(await shown("COM7 WHILE REFUSED").count(), 0);
    // The board's own "[Subscribed to COM7]" never showed; the app's, taken on the retry, did,
    // badged as its notice.
    const subscribed = transcript.locator(".ws-warning").filter({hasText: "[Subscribed to COM7]"});
    assert.equal(await subscribed.count(), await shown("[Subscribed to COM7]").count());
    assert.deepEqual(await rig.wire("COM7"), []);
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
