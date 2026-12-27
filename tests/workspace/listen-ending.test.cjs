"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { settles } = require("./desk-client.cjs");
const { mount } = require("./recording-desk.cjs");

for (const action of ["stop-middle", "stop-saving", "all", "lost"]) {
  test("Show the final recording after " + action, async t => {
    const { live, page, pane, confirm, press, button, send, errors } = await mount(t, 99500000);
    const status = text => live.getByRole("status").filter({ hasText: text }).waitFor();
    await press("Start recording · WRITES");
    await confirm();
    await button("Finish recording").and(page.locator(":enabled")).waitFor();
    const saving = action !== "stop-middle";
    if (saving) {
      await send({ input: "saving" });
      await page.clock.fastForward(1000);
      await status(/Finishing WAV at/);
    }
    try {
      if (action.startsWith("stop")) {
        await live.getByRole("button", { name: "Stop receiver", exact: true }).press("Enter");
        await status(/Receiver released|asked to stop/);
      } else {
        await send({ input: action });
        await page.clock.fastForward(1000);
        await status(/Receiver released|asked to stop|Receiver unavailable/);
      }
    } finally {
      if (saving) await send({ input: "release" });
    }
    await page.clock.fastForward(1000);
    const result = action === "lost" ? /Partial WAV .*\.wav.*480 frames/ : /Saved .*\.wav.*480 frames/;
    await settles(page, live.getByRole("status").filter({ hasText: result }));
    await settles(page, live.getByRole("status").filter({ hasText: /Receiver released/ }));
    await settles(page, pane.filter({ hasNotText: /\.part\b/ }).getByRole("status").filter({ hasText: result }));
    assert.deepEqual(errors, []);
    await page.close();
  });
}
