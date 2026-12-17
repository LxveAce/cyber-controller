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
      if (older) await page.evaluate(() => { socket.disconnect(); socket.connect(); });
      else await choose(page, "COM7");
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
