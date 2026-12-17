"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

async function landing(t, clock = false) {
  const rig = await open(t, "/reform");
  if (!rig) return null;
  const {page} = rig;
  if (clock) await page.clock.install();
  await page.goto(rig.origin + "/reform");
  assert.deepEqual(rig.errors, []);
  const terminals = ["#dash-term", "#op-term"].map(id => page.locator(id));
  const shown = (text, n = 0) => Promise.all(terminals.map(log =>
    log.getByText(text, {exact: true}).nth(n).waitFor({state: "attached"})));
  await shown("[Subscribed to COM7]");
  // The link can drop and return entirely between two inventory responses.
  await page.route("**/api/devices", route => route.abort());
  return {...rig, terminals, shown};
}

test("Dashboard and Operate resume a wanted link after the socket reconnects", async t => {
  const rig = await landing(t);
  if (!rig) return;
  const {page, terminals, shown} = rig;
  for (const [i, when] of ["after refusal", "before acknowledgement", "after another link"].entries()) {
    await rig.link("COM7", false);
    page.beforeAck = async (name, ack) => {
      if (ack?.reason === "not-connected" && when === "before acknowledgement") {
        await rig.link("COM7", true);
      }
    };
    rig.closeTransport();
    await shown("[Not connected to COM7]", i);
    if (when === "after another link") await rig.link("COM8", true);
    if (when !== "before acknowledgement") await rig.link("COM7", true);
    await shown("[Subscribed to COM7]", i + 1);
    await rig.say("COM7", when);
    await shown(when);
    for (const log of terminals) {
      assert.equal(await log.getByText(when, {exact: true}).count(), 1);
      assert.equal(await log.getByText("[Subscribed to COM7]", {exact: true}).count(), i + 2);
    }
  }
  assert.deepEqual(rig.errors, []);
});

test("A lost acknowledgement does not silence a reopened link", async t => {
  const rig = await landing(t, true);
  if (!rig) return;
  const {page, shown} = rig;
  page.loseAck = (name, ack) => name === "subscribe_serial" && ack?.reason === "not-connected";
  for (const [i, when] of ["with refusal", "before timeout", "after timeout"].entries()) {
    await rig.link("COM7", false);
    page.beforeAck = async (name, ack) => {
      if (when === "with refusal" && page.loseAck(name, ack)) await rig.link("COM7", true);
    };
    rig.closeTransport();
    await shown("[Not connected to COM7]", i);
    if (when === "before timeout") await rig.link("COM7", true);
    await page.clock.fastForward(6000);
    if (when === "after timeout") await rig.link("COM7", true);
    await shown("[Subscribed to COM7]", i + 1);
    await rig.say("COM7", when);
    await shown(when);
  }
  assert.deepEqual(rig.errors, []);
});

test("Dashboard and Operate distinguish notices from matching board text", async t => {
  const rig = await landing(t);
  if (!rig) return;
  const {page, terminals, shown} = rig;
  const subscribed = "[Subscribed to COM7]";
  const refused = "[rule 'log' did not fire: busy]";
  const ignored = "[Empty command ignored]";
  await rig.say("COM7", subscribed);
  await shown(subscribed, 1);
  page.beforeAck = async (name, ack) => {
    if (name === "subscribe_serial" && ack.port === "COM7" && ack.following) {
      await rig.refused("COM7");
      await rig.say("COM7", refused);
    }
  };
  rig.closeTransport();
  await shown(refused, 1);
  await rig.emptyCommand("COM7");
  await rig.say("COM7", ignored);
  await shown(ignored, 1);
  for (const terminal of terminals) {
    assert.deepEqual(await terminal.locator(".rx").allTextContents(), [subscribed, refused, ignored]);
    assert.deepEqual(await terminal.locator(".wa").allTextContents(),
      [subscribed, subscribed, refused, ignored]);
  }
  assert.deepEqual(rig.errors, []);
});
