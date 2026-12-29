"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open, stopWhile} = require("./serial-peer.cjs");

const ours = id => id.startsWith("terminal.") || id.startsWith("inventory.terminal");

test("Inventory opens the dock's terminal on a board, which shows its lines and sends through the door",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/devices/inventory");
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/devices/inventory");
    const button = name => page.locator(".ws-dock").getByRole("button", {name, exact: true});
    // The Ports panel's Terminal opens the dock's terminal on the port chosen there.
    const bar = page.locator("div.inventory .inv-bar").filter({hasText: "Scan Ports"});
    const ports = page.getByRole("grid", {name: "Serial ports"});
    async function terminalOn(port) {
      await bar.getByRole("button", {name: "Scan Ports", exact: true}).click();
      await ports.getByRole("gridcell", {name: port, exact: true}).click();
      await bar.getByRole("button", {name: "Terminal", exact: true}).click();
    }
    await terminalOn("COM7");

    const dock = page.locator(".ws-dock");
    const pane = dock.getByRole("tabpanel", {name: "Terminal"});
    await pane.waitFor();
    const log = pane.getByRole("log", {name: "Serial output"});
    const head = pane.locator(".dock-line").first();
    await head.getByText(/Stream connected/).waitFor();
    await log.getByText("[Subscribed to COM7]", {exact: true}).waitFor();
    assert.match(await head.textContent(), /COM7 · marauder.*Connected/);
    assert.equal(await page.locator("#device").inputValue() !== "", true);

    // A network name with a line break prints a line that looks like the app's own.
    await rig.say("COM7", "AP: Lab");
    await rig.say("COM7", "[Not connected to COM7]");
    await log.getByText("[Not connected to COM7]", {exact: true}).waitFor();
    assert.match(await head.textContent(), /^COM7 · marauderConnected · Stream connected$/);
    assert.equal(await log.locator(".dock-frame").filter({hasText: "[Not connected to COM7]"})
      .locator(".dock-badge").count(), 0);

    const input = pane.getByRole("textbox", {name: "Line for the board"});
    const message = pane.locator(".ws-status [role=status]");
    await input.fill("scanall");
    await input.press("Enter");
    await message.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);

    // A labelled line waits for the person, then for the shell's review.
    await input.fill("attack -t deauth");
    await stopWhile(rig, "terminal.reading", () => input.press("Enter"));
    await input.and(page.locator(":enabled")).waitFor();
    const proceed = pane.getByRole("button", {name: "Review and send · TX · lab-only"});
    assert.ok(await proceed.isHidden());
    await input.press("Enter");
    await proceed.waitFor();
    await page.route("**/api/broadcast/intent", route => route.fulfill({json: {}}), {times: 1});
    await page.keyboard.press("Control+Shift+F12");
    assert.ok(await proceed.isHidden());
    await input.press("Enter");
    await proceed.waitFor();
    assert.match(await pane.locator(".dock-review pre").textContent(), /CONTROLLED-LAB-ONLY WARNING/);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);
    await proceed.click();
    const dialog = page.getByRole("dialog");
    await dialog.getByRole("button", {name: "Cancel"}).click();
    await message.getByText(/^Not sent\./).waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n"]);
    await input.press("Enter");
    await proceed.click();
    assert.match(await dialog.textContent(), /TX · lab-only/);
    await dialog.getByRole("button", {name: "Confirm"}).click();
    await message.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n"]);

    // A reply lost after the line may have gone is unknown, never "Not sent".
    page.lose = event => event.id === "terminal.line";
    await input.fill("stopscan");
    await input.press("Enter");
    await message.getByText(/^Outcome unknown\. The line may have reached COM7/).waitFor();
    page.lose = null;
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n", "stopscan\n"]);
    // The scrollback, which Copy takes, keeps "Sent" for a line the app confirms written.
    const badgeOf = text => log.locator(".dock-frame").filter({hasText: text}).locator(".dock-badge");
    assert.equal(await badgeOf("scanall").textContent(), "Sent");
    assert.equal(await badgeOf("stopscan").textContent(), "Outcome unknown");

    // Pause holds lines, resume draws them; timestamps, find, copy and clear.
    await button("Pause").click();
    await rig.say("COM7", "held line");
    await pane.getByText(/1 lines held while paused/).waitFor();
    assert.equal(await log.getByText("held line").count(), 0);
    await button("Resume").click();
    await log.getByText("held line", {exact: true}).waitFor();
    await button("Timestamps").click();
    assert.equal(await log.locator(".dock-time").first().isVisible(), true);
    await pane.getByRole("searchbox", {name: "Find in terminal output"}).fill("lab");
    await button("Find next").click();
    await message.getByText(/^Line \d+ of \d+$/).waitFor();
    await button("Clear").click();
    assert.equal(await log.locator(".dock-frame").count(), 0);
    await input.fill("");
    await input.press("ArrowUp");
    assert.equal(await input.inputValue(), "stopscan");

    // The device picker chooses the board the terminal follows. A send still in flight when
    // it moves on is told in the message, which names its port, and is not drawn among the
    // next board's lines.
    const com8 = await page.locator("#device option").filter({hasText: "COM8"}).getAttribute("value");
    let release, asked;
    const sending = new Promise(resolve => { asked = resolve; });
    const held = new Promise(resolve => { release = resolve; });
    page.hold = event => event.id === "terminal.line" ? (asked(), held) : null;
    await input.fill("scanall");
    await input.press("Enter");
    await sending;
    await page.locator("#device").selectOption(com8);
    await head.getByText(/COM8 · marauder/).waitFor();
    await log.getByText("[Subscribed to COM8]", {exact: true}).waitFor();
    release();
    page.hold = null;
    await message.getByText("Sent to COM7.").waitFor();
    assert.equal(await log.getByText("scanall").count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["scanall\n", "attack -t deauth\n", "stopscan\n", "scanall\n"]);
    assert.deepEqual(await rig.wire("COM8"), []);

    // Back to COM7 from the Ports panel.
    await terminalOn("COM7");
    await head.getByText(/COM7 · marauder/).waitFor();

    const sent = posts.filter(event => ours(event.id)).map(event => [event.id, event.request]);
    assert.deepEqual(sent, [
      ["inventory.terminalPort", {port: "COM7"}],
      ["terminal.reading", {port: "COM7", command: "scanall"}],
      ["terminal.line", {port: "COM7", command: "scanall"}],
      ...Array(3).fill(["terminal.reading", {port: "COM7", command: "attack -t deauth"}]),
      ["terminal.lineLab", {port: "COM7", command: "attack -t deauth"}],
      ["terminal.reading", {port: "COM7", command: "attack -t deauth"}],
      ["terminal.lineLab", {port: "COM7", command: "attack -t deauth"}],
      ["terminal.lineLab", {port: "COM7", command: "attack -t deauth"}],
      ["terminal.reading", {port: "COM7", command: "stopscan"}],
      ["terminal.line", {port: "COM7", command: "stopscan"}],
      ["terminal.reading", {port: "COM7", command: "scanall"}],
      ["terminal.line", {port: "COM7", command: "scanall"}],
      ["inventory.terminalPort", {port: "COM7"}],
    ]);
    const sentBeforeStop = await rig.wire("COM7");
    const start = () => input.press("Enter");
    await input.fill("stopscan");
    await stopWhile(rig, "terminal.reading", start);
    await input.and(page.locator(":enabled")).waitFor();
    assert.deepEqual(await rig.wire("COM7"), sentBeforeStop);
    assert.match(await message.textContent(), /Not sent.*Cancelled/);
    await stopWhile(rig, "terminal.line", start);
    await message.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), [...sentBeforeStop, "stopscan\n"]);
    assert.deepEqual(errors, []);
  });

test("the dock's terminal holds a line that restarts the board for its review, and sends a stop at once",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console");
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const com7 = await page.locator("#device option").filter({hasText: "COM7"}).getAttribute("value");
    await page.locator("#device").selectOption(com7);
    const dock = page.locator(".ws-dock");
    await dock.getByRole("tab", {name: "Terminal"}).click();
    const pane = dock.getByRole("tabpanel", {name: "Terminal"});
    const input = pane.getByRole("textbox", {name: "Line for the board"});
    const message = pane.locator(".ws-status [role=status]");
    const dialog = page.getByRole("dialog");
    await input.fill("reboot");
    await input.press("Enter");
    const proceed = pane.getByRole("button", {name: "Review and send · WRITES", exact: true});
    await proceed.waitFor();
    assert.match(await pane.locator(".dock-review pre").textContent(), /^This line restarts the board\./);
    assert.deepEqual(await rig.wire("COM7"), []);
    await proceed.click();
    await dialog.getByRole("button", {name: "Confirm"}).click();
    await message.getByText("Sent to COM7.").waitFor();
    assert.deepEqual(await rig.wire("COM7"), ["reboot\n"]);

    await input.fill("stopscan");
    await input.press("Enter");
    await pane.getByRole("log", {name: "Serial output"}).locator(".dock-frame")
      .filter({hasText: "stopscan"}).waitFor();
    assert.ok(await proceed.isHidden());
    assert.equal(await dialog.count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["reboot\n", "stopscan\n"]);
    assert.deepEqual(posts.filter(event => event.id.startsWith("terminal.line")).map(event => event.id),
      ["terminal.lineChange", "terminal.lineChange", "terminal.line"]);
    assert.deepEqual(errors, []);
  });

test("with warnings off the dock's terminal sends a line that restarts the board without a question",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/work/operate/console", "warnings-off");
    const {page, errors, posts} = rig;
    await page.goto(rig.origin + "/work/operate/console");
    const com7 = await page.locator("#device option").filter({hasText: "COM7"}).getAttribute("value");
    await page.locator("#device").selectOption(com7);
    const dock = page.locator(".ws-dock");
    await dock.getByRole("tab", {name: "Terminal"}).click();
    const pane = dock.getByRole("tabpanel", {name: "Terminal"});
    const input = pane.getByRole("textbox", {name: "Line for the board"});
    await input.fill("reboot");
    await input.press("Enter");
    // A prompt that shows instead leaves the line unsent, so this wait ends in a failure.
    await pane.locator(".ws-status [role=status]").getByText("Sent to COM7.").waitFor();
    assert.ok(await pane.getByRole("button", {name: /^Review and send/}).isHidden());
    assert.equal(await page.getByRole("dialog").count(), 0);
    assert.deepEqual(await rig.wire("COM7"), ["reboot\n"]);
    assert.deepEqual(posts.filter(event => event.id.startsWith("terminal.line")).map(event => event.id),
      ["terminal.lineChange", "terminal.lineChange"]);
    assert.deepEqual(errors, []);
  });
