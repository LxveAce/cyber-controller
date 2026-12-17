"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

const consolePath = "/work/operate/console";

async function choose(page, port) {
  const option = page.locator("#device option").filter({hasText: port});
  await page.locator("#device").selectOption(await option.getAttribute("value"));
}

for (const path of ["/terminal/COM7", consolePath]) {
  test(path + " follows a reopened link even when the socket came back first", async t => {
    const rig = await open(t, path);
    if (!rig) return;
    const {page, errors} = rig;
    const older = path !== consolePath;
    await page.goto(rig.origin + path);
    const log = older ? page.locator("#terminal-output")
      : page.getByRole("log", {name: "Console transcript"});
    const shown = text => log.getByText(text, {exact: true});
    const subscribed = shown("[Subscribed to COM7]");
    if (!older) await choose(page, "COM7");
    await subscribed.first().waitFor();

    for (const when of ["after refusal", "before acknowledgement", "after another link"]) {
      const count = await subscribed.count();
      if (!older) {
        await choose(page, "COM8");
        await shown("[Subscribed to COM8]").last().waitFor();
      }
      await rig.link("COM7", false);
      const refused = shown("[Not connected to COM7]");
      const before = await refused.count();
      page.beforeAck = async (name, ack) => {
        if (ack?.reason === "not-connected" && when === "before acknowledgement") {
          await rig.link("COM7", true);
        }
      };
      if (older) {
        // The old transport can finish closing after the next one has connected.
        const connected = Promise.withResolvers();
        page.beforeClose = () => connected.promise;
        page.onConnected = connected.resolve;
        await page.evaluate(() => new Promise(resolve => {
          socket.disconnect();
          socket.once("connect", () => resolve());
          socket.connect();
        }));
      } else await choose(page, "COM7");
      t.diagnostic(when);
      await refused.nth(before).waitFor();
      if (when === "after another link") await rig.link("COM8", true);
      if (when !== "before acknowledgement") await rig.link("COM7", true);
      await subscribed.nth(count).waitFor();
      await rig.say("COM7", when);
      await shown(when).waitFor();
      assert.equal(await shown(when).count(), 1);
      assert.equal(await subscribed.count(), count + 1);
    }
    assert.deepEqual(errors, []);
  });
}

test("Console shows the newest 200 waiting lines and the loss for that subscription", async t => {
  const rig = await open(t, consolePath);
  if (!rig) return;
  const {page} = rig;
  await page.goto(rig.origin + consolePath);
  const log = page.getByRole("log", {name: "Console transcript"});
  for (const count of [200, 205, 206]) {
    const port = count === 205 ? "COM8" : "COM7";
    const lines = Array.from({length: count}, (_, i) => count + " waiting " + (i + 1));
    page.beforeAck = async (name, ack) => {
      if (name === "subscribe_serial" && ack.port === port) await rig.say(port, lines);
    };
    await choose(page, port);
    await page.locator(".wire-console .dock-line").first()
      .getByText(new RegExp("^" + port + ".*Stream connected")).waitFor();
    const after = count + " after";
    await rig.say(port, after);
    await log.getByText(after, {exact: true}).waitFor();
    const group = log.locator(".console-entry").last();
    const seen = await group.locator(".console-line .ws-data").allTextContents();
    assert.equal(seen[0], lines[count - 200]);
    assert.deepEqual(seen, [...lines.slice(-200), after]);
    const loss = group.locator(".ws-warning").filter({hasText: "while joining"});
    assert.deepEqual(await loss.locator(".ws-data").allTextContents(), count === 200 ? [] :
      [(count - 200) + " earlier lines lost while joining " + port + "."]);
  }
  assert.deepEqual(rig.errors, []);
});

test("Console discards waiting lines and their loss count on refusal", async t => {
  const rig = await open(t, consolePath);
  if (!rig) return;
  const {page} = rig;
  await page.goto(rig.origin + consolePath);
  const log = page.getByRole("log", {name: "Console transcript"});
  await choose(page, "COM7");
  await log.getByText("[Subscribed to COM7]", {exact: true}).waitFor();
  const release = await rig.delayLines("COM7", Array(205).fill("Late board line"));
  await choose(page, "COM8");
  await log.getByText("[Subscribed to COM8]", {exact: true}).waitFor();
  await rig.link("COM7", false);
  page.beforeAck = (name, ack) => {
    if (ack?.reason === "not-connected") release();
  };
  await choose(page, "COM7");
  await page.getByText(/Not following COM7\. It is not connected/).waitFor();
  await rig.link("COM7", true);
  await log.getByText("[Subscribed to COM7]", {exact: true}).nth(1).waitFor();
  await rig.say("COM7", "Fresh board line");
  await log.getByText("Fresh board line").waitFor();
  assert.doesNotMatch(await log.textContent(), /Late board line|lost while joining/);
  assert.deepEqual(rig.errors, []);
});

test("The terminal distinguishes app feedback from identical board text", async t => {
  const rig = await open(t, "/terminal/COM7");
  if (!rig) return;
  const {page} = rig;
  await page.goto(rig.origin + "/terminal/COM7");
  const log = page.locator("#terminal-output");
  await log.getByText("[Subscribed to COM7]", {exact: true}).waitFor();
  await rig.say("COM7", ["> help", "[Empty command ignored]"]);
  await page.evaluate(() => socket.emit("send_command", {port: "COM7", command: ""}));
  await page.locator("#cmd-input").fill("help");
  await page.locator("#btn-send").click();
  await log.getByText("> help", {exact: true}).nth(1).waitFor();
  assert.deepEqual(await log.locator(".cmd").allTextContents(), ["> help"]);
  assert.deepEqual(await log.locator(".system").allTextContents(),
    ["[Subscribed to COM7]", "[Empty command ignored]"]);
  assert.deepEqual(rig.errors, []);
});

test("A rule notice reaches Console while a matching board line waits for the answer", async t => {
  const rig = await open(t, consolePath);
  if (!rig) return;
  const {page} = rig;
  await page.goto(rig.origin + consolePath);
  const log = page.getByRole("log", {name: "Console transcript"});
  const words = "[rule 'log' did not fire: busy]";
  const board = log.locator(".console-line").filter({hasText: words});
  const notice = log.locator(".ws-warning").filter({hasText: words});
  const {promise, resolve} = Promise.withResolvers();
  page.beforeAck = async (name, ack) => {
    if (name === "subscribe_serial" && ack.following) {
      await rig.say("COM7", words);
      await rig.refused("COM7");
      await promise;
    }
  };
  await choose(page, "COM7");
  try {
    await notice.waitFor();
    assert.equal(await board.count(), 0);
  } finally {
    resolve();
  }
  await board.waitFor();
  assert.equal(await notice.count(), 1);
  assert.deepEqual(rig.errors, []);
});
