"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open, stopWhile} = require("./serial-peer.cjs");

test("Operate / Console lists the board's commands, sends lines through the door and files replies under each",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const panel = page.locator(".wire-console");
    await panel.getByText("No board chosen").waitFor();
    const input = panel.getByRole("textbox", {name: "Command for the board"});
    assert.equal(await input.isDisabled(), true);
    assert.equal(await panel.getByRole("button", {name: "Send"}).getAttribute("title"),
      "Choose a board in the device picker.");
    assert.doesNotMatch(await page.locator("#document").textContent(), /Simulation/);

    const com7 = await page.locator("#device option").filter({hasText: "COM7"}).getAttribute("value");
    await page.locator("#device").selectOption(com7);
    await panel.getByText(/Stream connected/).waitFor();
    const transcript = panel.getByRole("log", {name: "Console transcript"});
    await transcript.getByText("[Subscribed to COM7]", {exact: true}).waitFor();
    // Lines before any command are filed under no command, and nothing claims a send. The
    // app's word that it follows the board is badged as its notice.
    const before = transcript.locator(".console-entry").first();
    assert.equal(await before.textContent(), "Before the first commandNotice[Subscribed to COM7]");
    assert.deepEqual(await before.locator(".dock-badge").allTextContents(), ["Notice"]);
    const badge = entry => entry.locator(".dock-line .dock-badge").first();

    // The catalog shows how the app reads each command before it is sent.
    await panel.getByRole("button", {name: "Load the board's commands"}).click();
    const table = panel.getByRole("table", {name: "Commands of the board"});
    await table.waitFor();
    const row = name => table.getByRole("row").filter({has: page.getByRole("rowheader", {name, exact: true})});
    assert.match(await row("scanall").textContent(), /^scanallREAD/);
    assert.match(await table.textContent(), /TX · lab-only/);
    await panel.getByRole("searchbox", {name: "Filter commands"}).fill("scanall");
    await row("scanall").getByRole("button", {name: "Use scanall"}).click();
    assert.equal(await input.inputValue(), "scanall");

    const status = panel.locator(".console-status");
    await input.press("Enter");
    await status.getByText("Sent to COM7.").waitFor();
    await rig.say("COM7", "AP: Lab ch 6");
    const first = transcript.locator(".console-entry").filter({hasText: "scanall"}).last();
    await first.getByText("AP: Lab ch 6", {exact: true}).waitFor();
    assert.match(await first.textContent(), /^SentscanallREADSent to COM7\./);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);

    // A labelled command shows the route's words and goes only after the review. Until it
    // is sent its entry says so, and a cancelled one is "Not sent".
    await input.fill("attack -t deauth");
    await stopWhile(rig, "console.reading", () => input.press("Enter"));
    await input.and(page.locator(":enabled")).waitFor();
    const proceed = panel.getByRole("button", {name: "Review and send · TX · lab-only"});
    assert.ok(await proceed.isHidden());
    await input.press("Enter");
    await proceed.waitFor();
    await page.route("**/api/broadcast/intent", route => route.fulfill({json: {}}), {times: 1});
    await page.keyboard.press("Control+Shift+F12");
    assert.ok(await proceed.isHidden());
    await input.press("Enter");
    await proceed.waitFor();
    const lab = () => transcript.locator(".console-entry").filter({hasText: "attack -t deauth"}).last();
    assert.equal(await badge(lab()).textContent(), "Typed");
    assert.match(await lab().textContent(), /Waiting for your review\.$/);
    await panel.locator(".dock-review").getByRole("button", {name: "Cancel"}).click();
    await lab().getByText("Not sent. Cancelled.").waitFor();
    assert.equal(await badge(lab()).textContent(), "Not sent");
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);
    await input.press("Enter");
    await proceed.waitFor();
    assert.match(await panel.locator(".dock-review pre").textContent(), /CONTROLLED-LAB-ONLY WARNING/);
    await proceed.click();
    await page.getByRole("dialog").getByRole("button", {name: "Confirm"}).click();
    await status.getByText("Sent to COM7.").waitFor();
    assert.equal(await badge(lab()).textContent(), "Sent");
    await rig.say("COM7", "Starting deauth");
    const second = lab();
    await second.getByText("Starting deauth", {exact: true}).waitFor();
    assert.equal(await first.getByText("Starting deauth").count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n"]);

    // A reply lost after the line may have gone is unknown, never "Not sent".
    page.lose = event => event.id === "console.send";
    await input.fill("stopscan");
    await input.press("Enter");
    await status.getByText(/^Outcome unknown\. The line may have reached COM7/).waitFor();
    page.lose = null;
    const lostEntry = transcript.locator(".console-entry").filter({hasText: "stopscan"});
    assert.equal(await badge(lostEntry).textContent(), "Outcome unknown");

    // A refusal is "Not sent" with the reason, and nothing is written.
    await input.fill("x".repeat(300));
    await input.press("Enter");
    await status.getByText(/^Not read\./).waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n", "stopscan\n"]);

    // History recalls earlier commands.
    await input.fill("");
    await input.press("ArrowUp");
    assert.equal(await input.inputValue(), "stopscan");
    await input.press("ArrowUp");
    assert.equal(await input.inputValue(), "attack -t deauth");

    // A send still in flight when the picker moves on is filed under its own board, and the
    // next board's lines are not filed under it.
    const com8 = await page.locator("#device option").filter({hasText: "COM8"}).getAttribute("value");
    let release, asked;
    const sending = new Promise(resolve => { asked = resolve; });
    const held = new Promise(resolve => { release = resolve; });
    page.hold = event => event.id === "console.send" ? (asked(), held) : null;
    await input.fill("scanall");
    await input.press("Enter");
    await sending;
    await page.locator("#device").selectOption(com8);
    await transcript.getByText("[Subscribed to COM8]", {exact: true}).waitFor();
    release();
    page.hold = null;
    await status.getByText("Sent to COM7.").waitFor();
    const late = transcript.locator(".console-entry").filter({hasText: "scanall"}).last();
    assert.match(await late.textContent(), /^SentscanallREADSent to COM7\.$/);
    await rig.say("COM8", "LINE FROM COM8");
    await transcript.getByText("LINE FROM COM8", {exact: true}).waitFor();
    assert.equal(await late.getByText("LINE FROM COM8").count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n", "stopscan\n", "scanall\n"]);
    assert.deepEqual(await rig.wire("COM8"), []);

    // A review held for one board is never sent once the picker moves to another.
    await input.fill("attack -t deauth");
    await input.press("Enter");
    await proceed.waitFor();
    await page.locator("#device").selectOption(com7);
    await lab().getByText("Not sent. The board changed.").waitFor();
    assert.equal(await badge(lab()).textContent(), "Not sent");
    assert.equal(await proceed.isHidden(), true);
    assert.deepEqual(await rig.wire("COM8"), []);

    const sent = posts.filter(event => event.id.startsWith("console."))
      .map(event => [event.id, event.request]);
    assert.deepEqual(sent, [
      ["console.commands", {port: "COM7"}],
      ["console.reading", {port: "COM7", command: "scanall"}],
      ["console.send", {port: "COM7", command: "scanall"}],
      ...Array(3).fill(["console.reading", {port: "COM7", command: "attack -t deauth"}]),
      ["console.reading", {port: "COM7", command: "attack -t deauth"}],
      ["console.sendLab", {port: "COM7", command: "attack -t deauth"}],
      ["console.sendLab", {port: "COM7", command: "attack -t deauth"}],
      ["console.reading", {port: "COM7", command: "stopscan"}],
      ["console.send", {port: "COM7", command: "stopscan"}],
      ["console.reading", {port: "COM7", command: "x".repeat(300)}],
      ["console.reading", {port: "COM7", command: "scanall"}],
      ["console.send", {port: "COM7", command: "scanall"}],
      ["console.reading", {port: "COM8", command: "attack -t deauth"}],
    ]);
    const sentBeforeStop = await rig.wire("COM7");
    const start = () => input.press("Enter");
    await input.fill("stopscan");
    await stopWhile(rig, "console.reading", start);
    await input.and(page.locator(":enabled")).waitFor();
    assert.deepEqual(await rig.wire("COM7"), sentBeforeStop);
    assert.match(await status.textContent(), /Not sent.*Cancelled/);
    await stopWhile(rig, "console.send", start);
    await status.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), [...sentBeforeStop, "stopscan\n"]);
    assert.deepEqual(errors, []);
  });

test("Console holds a line that restarts the board for its review, and sends a stop at once",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const panel = page.locator(".wire-console");
    const input = panel.getByRole("textbox", {name: "Command for the board"});
    const status = panel.locator(".console-status");
    const dialog = page.getByRole("dialog");
    const com7 = await page.locator("#device option").filter({hasText: "COM7"}).getAttribute("value");
    await page.locator("#device").selectOption(com7);
    await panel.getByRole("button", {name: "Load the board's commands"}).click();
    const row = panel.getByRole("table", {name: "Commands of the board"}).getByRole("row")
      .filter({has: page.getByRole("rowheader", {name: "reboot", exact: true})});
    assert.match(await row.textContent(), /^rebootWRITES/);

    await input.fill("reboot");
    await input.press("Enter");
    const proceed = panel.getByRole("button", {name: "Review and send · WRITES", exact: true});
    await proceed.waitFor();
    assert.equal(await panel.locator(".dock-review pre").textContent(),
      "This line restarts the board. What it was doing ends.\n\nCommand:  reboot");
    assert.equal(await status.textContent(), "Labelled WRITES. Nothing is sent until you review it.");
    assert.deepEqual(await rig.wire("COM7"), []);
    await proceed.click();
    await dialog.getByText("Write or change stored data or device state.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), []);
    await dialog.getByRole("button", {name: "Confirm"}).click();
    await status.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["reboot\n"]);

    await input.fill("stopscan");
    await input.press("Enter");
    await panel.getByRole("log", {name: "Console transcript"}).locator(".console-entry")
      .filter({hasText: "stopscan"}).getByText("Sent to COM7.").waitFor();
    assert.ok(await proceed.isHidden());
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["reboot\n", "stopscan\n"]);
    assert.deepEqual(posts.filter(event => event.id.startsWith("console.send")).map(event => event.id),
      ["console.sendChange", "console.sendChange", "console.send"]);
    assert.deepEqual(errors, []);
  });

test("with warnings off Console asks nothing, and asks again once the Safety panel stops suppressing",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console", "warnings-off");
    const {page, errors, posts} = rig;
    const panel = page.locator(".wire-console");
    const input = panel.getByRole("textbox", {name: "Command for the board"});
    const proceed = panel.getByRole("button", {name: /^Review and send/});
    const dialog = page.locator("dialog[open]");
    const said = line => panel.getByRole("log", {name: "Console transcript"})
      .locator(".console-entry").filter({hasText: line}).last();
    async function choose() {
      await page.goto(rig.origin + "/work/operate/console");
      const com7 = await page.locator("#device option").filter({hasText: "COM7"}).getAttribute("value");
      await page.locator("#device").selectOption(com7);
      await panel.getByText(/Stream connected/).waitFor();
    }

    await choose();
    await page.evaluate(() => {
      window.shown = 0;
      new MutationObserver(() => { if (document.querySelector("dialog[open]")) window.shown++; })
        .observe(document.body, {subtree: true, childList: true, attributes: true});
    });
    for (const line of ["attack -t deauth", "reboot"]) {
      await input.fill(line);
      await input.press("Enter");
      await said(line).getByText("Sent to COM7.").waitFor();
      assert.ok(await proceed.isHidden());
    }
    assert.equal(await page.evaluate(() => window.shown), 0);
    assert.deepEqual(await rig.wire("COM7"), ["attack -t deauth\n", "reboot\n"]);
    assert.deepEqual(posts.filter(event => event.id.startsWith("console.send")).map(event => event.id),
      ["console.sendLab", "console.sendLab", "console.sendChange", "console.sendChange"]);

    await page.goto(rig.origin + "/work/settings/preferences");
    await page.getByRole("button", {name: /^Stop suppressing/}).click();
    await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
    await page.getByText("Ask first.", {exact: true}).waitFor();

    await choose();
    for (const line of ["attack -t deauth", "reboot"]) {
      await input.fill(line);
      await input.press("Enter");
      await proceed.waitFor();
      await proceed.click();
      await dialog.waitFor();
      assert.equal((await rig.wire("COM7")).filter(sent => sent === line + "\n").length, 1);
      await dialog.getByRole("button", {name: "Confirm", exact: true}).click();
      await said(line).getByText("Sent to COM7.").waitFor();
    }
    assert.deepEqual(await rig.wire("COM7"),
      ["attack -t deauth\n", "reboot\n", "attack -t deauth\n", "reboot\n"]);
    assert.deepEqual(errors, []);
  });
