"use strict";

// The older standalone terminal page, /terminal/<port>, on the real app with simulated boards.
// A socket that reconnects is a new one, in no port's room: the page has to ask again.

const assert = require("node:assert/strict");
const test = require("node:test");
const {open} = require("./serial-peer.cjs");

test("A cold page can take longer to arrive than a locator waits", async t => {
  const rig = await open(t, "/terminal/COM7");
  if (!rig) return;
  const {page} = rig;
  const url = rig.origin + "/terminal/COM7";
  const output = page.locator("#terminal-output");
  // Hold the first document for one ordinary locator wait, then serve it through Flask.
  const held = Promise.withResolvers();
  await page.route(url, async route => {
    await held.promise;
    await route.fallback();
  });
  const requested = page.waitForRequest(url);
  await Promise.all([
    page.goto(url),
    requested.then(async () => {
      try {
        await assert.rejects(output.waitFor(), {name: "TimeoutError", message: /8000ms/});
      } finally {
        held.resolve();
      }
    }),
  ]);
  await output.getByText("[Subscribed to COM7]", {exact: true}).waitFor();
  assert.deepEqual(rig.errors, []);
});

async function opened(t) {
  const rig = await open(t, "/terminal/COM7");
  if (!rig) return null;
  await rig.page.goto(rig.origin + "/terminal/COM7");
  const output = rig.page.locator("#terminal-output");
  const shown = text => output.getByText(text, {exact: true});
  await shown("[Subscribed to COM7]").waitFor();
  await rig.say("COM7", "BEFORE RECONNECT");
  await shown("BEFORE RECONNECT").waitFor();
  return {...rig, output, shown};
}

test("After the socket reconnects, the older terminal page shows its board's lines again",
  {timeout: 90000}, async t => {
    const rig = await opened(t);
    if (!rig) return;
    const {page, errors, shown} = rig;
    await page.evaluate(() => socket.io.engine.close());
    await shown("[Not following COM7: the connection to the app was lost. " +
      "Following again once it is back.]").waitFor();
    await shown("[Subscribed to COM7]").nth(1).waitFor({timeout: 20000});
    await rig.say("COM7", "AFTER RECONNECT");
    await shown("AFTER RECONNECT").waitFor();
    assert.deepEqual(await rig.wire("COM7"), []);
    assert.deepEqual(errors, []);
  });

test("A reconnect the request limit turns away is asked again, and the page says it is not following until then",
  {timeout: 90000}, async t => {
    const rig = await opened(t);
    if (!rig) return;
    const {page, errors, shown, output} = rig;
    await rig.exhaust();
    await page.evaluate(() => socket.io.engine.close());
    await shown("[Rate limited]").first().waitFor({timeout: 20000});
    await shown("[Not following COM7: the app is limiting requests. Trying again in 2 s.]")
      .first().waitFor();
    // Lines printed while the page is turned away do not reach it.
    await rig.say("COM7", "WHILE REFUSED");
    // Once the window has passed, the next try follows the board.
    await rig.later(11);
    await shown("[Subscribed to COM7]").nth(1).waitFor({timeout: 20000});
    await rig.say("COM7", "AFTER THE RETRY");
    await shown("AFTER THE RETRY").waitFor();
    assert.equal(await shown("WHILE REFUSED").count(), 0);
    assert.doesNotMatch(await output.textContent(), /WHILE REFUSED/);
    assert.deepEqual(await rig.wire("COM7"), []);
    assert.deepEqual(errors, []);
  });

test("A subscription refused for a port the app does not know says the page is not following it",
  {timeout: 90000}, async t => {
    const rig = await open(t, "/terminal/COM5");
    if (!rig) return;
    const {page, errors} = rig;
    await page.goto(rig.origin + "/terminal/COM5");
    const output = page.locator("#terminal-output");
    await output.getByText("[Unknown port COM5]", {exact: true}).waitFor();
    await output.getByText("[Not following COM5: the app does not know this port.]",
      {exact: true}).waitFor();
    assert.deepEqual(errors, []);
  });
