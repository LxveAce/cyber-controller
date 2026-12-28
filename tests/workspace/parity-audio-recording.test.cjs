"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { mount } = require("./recording-desk.cjs");

const begin = "Start recording · WRITES";
const finish = "Finish recording";
const refresh = "Refresh audio files";
const remove = "Remove recording · ERASES";
const undo = "Undo removal · WRITES";

test("Recording after the receiver was retuned elsewhere is refused with the reason", async t => {
  const { calls, errors, send, see, press } = await mount(t, 99500000);
  await send({ input: "retune", hz: 99600000 });
  await press(begin);
  await see("Acknowledge the listening and recording notice for 99600000 Hz wide FM first.");
  const refused = calls.findLast(c => c.id === "listen.beginAudio");
  assert.equal(refused.status, 403);
  assert.equal(refused.request.acknowledgedHz, 99500000);
  assert.equal(refused.request.acknowledgedMode, "wfm");
  assert.ok(!calls.some(c => c.id === "listen.beginAudio" && c.status === 200));
  assert.deepEqual(errors, []);
});

for (const hz of [99500000, 100100000]) {
  test("Session at " + hz + " Hz shows writes, reviews removal and restores audio", async t => {
    const { page, pane, calls, errors, send, see, settles, dialog, press, succeed, button,
      confirm, refuse } = await mount(t, hz);
    await refuse("beginAudio", begin);
    await press(begin);
    await dialog.waitFor();
    assert.match(await dialog.innerText(), new RegExp(hz + " Hz"));
    await page.keyboard.press("Escape");
    await see("cancelled");
    assert.ok(!calls.some(c => c.id === "listen.beginAudio" && c.status === 200));
    await press(begin);
    await confirm();
    await see("Recording started.");
    await succeed("audioFiles", refresh);
    await settles(/Recording.*\.part · 1004 bytes/);
    assert.ok(await button(remove).isDisabled());
    await send({ input: "samples" });
    await succeed("audioFiles", refresh);
    await settles("· 2924 bytes");
    await refuse("finishAudio", finish);
    await succeed("finishAudio", finish);
    await settles(/Closed.*\.wav · 2924 bytes/);
    await refuse("audioFiles", refresh);
    await succeed("audioFiles", refresh);
    await see("Closed");
    await refuse("removeAudio", remove);
    await press(remove);
    await dialog.waitFor();
    assert.equal(await page.locator(":focus").innerText(), "Cancel");
    assert.match(await dialog.innerText(), /local recovery.*\.wav/);
    await page.keyboard.press("Escape");
    await see("cancelled");
    assert.ok(!calls.some(c => c.id === "listen.removeAudio" && c.status === 200));
    await press(remove);
    await confirm();
    await see("Removed locally");
    assert.ok(await button(remove).isDisabled());
    await refuse("restoreAudio", undo);
    await press(undo);
    await confirm();
    await see(/Restored.*Closed.*\.wav · 2924 bytes/);
    const actions = ["beginAudio", "audioFiles", "finishAudio", "removeAudio", "restoreAudio"];
    const run = calls.find(c => c.id === "listen.start" && c.status === 200).result.runId;
    for (const id of actions) {
      const call = calls.find(c => c.id === "listen." + id && c.status === 200);
      assert.equal(call.request.runId, run);
      assert.equal(call.result.rows[0].runId, run);
    }
    await press(begin);
    await confirm();
    await see("Recording started.");
    await succeed("audioFiles", refresh);
    await settles(/Recording.*\.part · 1004 bytes/);
    await send({ input: "eof" });
    await succeed("audioFiles", refresh);
    await settles(/Partial.*\.wav · 1004 bytes/);
    assert.ok(await button(remove).isDisabled());
    const files = pane.getByRole("combobox");
    const closed = calls.find(c => c.id === "listen.finishAudio" && c.status === 200);
    await files.selectOption(closed.request.record);
    await see(/Closed.*\.wav · 2924 bytes/);
    assert.ok(await button(remove).isEnabled());
    // The page also looks on its own, so the state it shows does not prove that a press succeeded.
    assert.deepEqual(calls.filter(c => actions.includes(c.id.slice(7)) && !c.meant &&
      ![200, 428].includes(c.status)).map(c => c.id + " " + c.status), []);
    assert.deepEqual(errors, []);
    await page.close();
  });
}
