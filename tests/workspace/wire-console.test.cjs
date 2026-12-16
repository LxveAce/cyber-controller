"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

test("Operate / Console lists the board's commands, sends lines through the door and files replies under each",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    if (!rig) return;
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
    assert.match(await first.textContent(), /scanallREADSent to COM7\./);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);

    // A labelled command shows the route's words and goes only after the review.
    await input.fill("attack -t deauth");
    await input.press("Enter");
    const proceed = panel.getByRole("button", {name: "Review and send · TX · lab-only"});
    await proceed.waitFor();
    assert.match(await panel.locator(".dock-review pre").textContent(), /CONTROLLED-LAB-ONLY WARNING/);
    await proceed.click();
    await page.getByRole("dialog").getByRole("button", {name: "Confirm"}).click();
    await status.getByText("Sent to COM7.").waitFor();
    await rig.say("COM7", "Starting deauth");
    const second = transcript.locator(".console-entry").filter({hasText: "attack -t deauth"});
    await second.getByText("Starting deauth", {exact: true}).waitFor();
    assert.equal(await first.getByText("Starting deauth").count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n"]);

    // A reply lost after the line may have gone is unknown, never "Not sent".
    page.lose = event => event.id === "console.send";
    await input.fill("stopscan");
    await input.press("Enter");
    await status.getByText(/^Outcome unknown\. The line may have reached COM7/).waitFor();
    page.lose = null;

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

    const sent = posts.filter(event => event.id.startsWith("console."))
      .map(event => [event.id, event.request]);
    assert.deepEqual(sent, [
      ["console.commands", {port: "COM7"}],
      ["console.reading", {port: "COM7", command: "scanall"}],
      ["console.send", {port: "COM7", command: "scanall"}],
      ["console.reading", {port: "COM7", command: "attack -t deauth"}],
      ["console.sendLab", {port: "COM7", command: "attack -t deauth"}],
      ["console.sendLab", {port: "COM7", command: "attack -t deauth"}],
      ["console.reading", {port: "COM7", command: "stopscan"}],
      ["console.send", {port: "COM7", command: "stopscan"}],
      ["console.reading", {port: "COM7", command: "x".repeat(300)}],
    ]);
    assert.deepEqual(errors, []);
  });
