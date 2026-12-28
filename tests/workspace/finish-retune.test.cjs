"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { mount } = require("./recording-desk.cjs");

const hz = 99500000;
const combined = "Finish WAV and tune · WRITES";
const button = (panel, name) => panel.getByRole("button", { name, exact: true });
const start = "Start recording · WRITES";
const logged = "Record with gap log · WRITES";
const tune = "Tune · WRITES";

async function prepare(t, options = {}) {
  const desk = await mount(t, hz, options);
  const { page, live, pane, field, confirm, send, calls } = desk;
  const gaps = page.getByRole("region", { name: "WAV gap log" });
  const status = text => live.getByRole("status").filter({ hasText: text }).waitFor();
  async function tick() {
    const follow = page.waitForResponse(reply => reply.url().endsWith("/api/work/invoke") &&
      reply.request().postDataJSON().id === "listen.watch");
    await page.clock.fastForward(1000);
    return (await (await follow).json()).result.changes.targets[0];
  }
  const changes = () => calls.filter(call => call.id === "listen.retune" && call.status === 200);
  const source = options.logged ? gaps : pane;
  const finish = button(source, options.logged ? "Finish logged WAV" : "Finish recording");
  if (options.gate) {
    await live.getByRole("combobox", { name: "Receiver squelch" }).selectOption("5");
    await button(live, "Apply squelch · WRITES").press("Enter");
    await confirm();
    await button(live, tune).and(page.locator(":enabled")).waitFor();
  }
  await button(source, options.logged ? logged : start).and(page.locator(":enabled")).press("Enter");
  await confirm();
  await finish.and(page.locator(":enabled")).waitFor();
  await send({ input: "samples" });
  const active = await tick();
  assert.ok(active.record && active.phase === "recording");
  await status(/Receiving/);
  assert.match(await live.getByRole("status").filter({ hasText: /Receiving/ }).innerText(), /Receiving.*99500000 Hz/);
  await field.fill("99600000");
  assert.ok(await button(live, combined).isDisabled());
  await live.getByLabel("I understand").check();
  await button(live, combined).and(page.locator(":enabled")).waitFor();
  assert.equal(await field.inputValue(), "99600000");
  return { ...desk, status, tick, changes, finish, gaps };
}

for (const withLog of [false, true]) {
  test("Finish before tuning a " + (withLog ? "logged" : "session") + " WAV", async t => {
    const { page, live, pane, gaps, field, send, errors, status, dialog, confirm, tick,
      changes, finish, calls } = await prepare(t, { logged: withLog });
    const action = button(live, combined);
    await action.press("Enter");
    await dialog.waitFor();
    const text = await dialog.innerText();
    assert.match(text, /Finish this file first\. Recording will stay off at the new frequency\./);
    for (const fact of ["99500000", "99600000", "wfm", "RTL-SDR", withLog ? "logged" : "session"]) {
      assert.ok(text.includes(fact), text);
    }
    await page.keyboard.press("Escape");
    await action.and(page.locator(":enabled")).waitFor();
    assert.ok(await finish.isEnabled());
    assert.equal(changes().length, 0);
    await send({ input: "hold" });
    try {
      await action.press("Enter");
      await confirm();
      await status(/Still finishing.*Review Tune again/);
      assert.equal(await field.inputValue(), "99600000");
      assert.match(await live.innerText(), /Recording is off\. Still receiving 99500000 Hz\./);
      assert.equal(changes().length, 1);
      assert.equal(changes()[0].result.tuned, false);
      assert.equal(await page.evaluate(() => window.audioStarts), 1);
      assert.ok(await button(live, "Stop receiver").isEnabled());
    } finally {
      await send({ input: "release" });
    }
    await tick();
    await status(/Saved .*\.wav.*frames/);
    await pane.getByText(/Saved .*\.wav/).first().waitFor();
    if (withLog) await gaps.getByText(/Saved .*\.wav/).first().waitFor();
    assert.equal(changes().length, 1);
    await button(live, tune).press("Enter");
    await confirm();
    await status(/Retuning to 99600000 Hz/);
    assert.ok(await button(pane, start).isDisabled() && await button(gaps, logged).isDisabled());
    assert.equal(await page.evaluate(() => window.audioStarts), 2);
    await send({ input: "fresh" });
    await tick();
    await status(/Receiving.*99600000 Hz/);
    await button(pane, start).and(page.locator(":enabled")).waitFor();
    assert.ok(await button(gaps, logged).isEnabled());
    assert.equal(changes().length, 2);
    assert.ok(calls.filter(c => c.id === "listen.watch").length >= 3);
    const counts = {};
    for (const call of calls) counts[call.id] = (counts[call.id] || 0) + 1;
    t.diagnostic(JSON.stringify(counts));
    assert.deepEqual(errors, []);
    await page.close();
  });
}

test("A lost confirmation reads actual frequency and file without repeating Tune", async t => {
  const { live, page, status, changes, confirm, errors, send } = await prepare(t, { lose: true });
  await send({ input: "prompt" });
  await button(live, combined).press("Enter");
  await confirm();
  await status("Tune outcome unknown. Check receiver and file before trying again.");
  await status(/99600000 Hz.*Saved .*\.wav/);
  assert.equal(changes().length, 1);
  assert.deepEqual(errors, []);
  await page.close();
});

test("Menu tuning keeps the logged take and its result when playback fails", async t => {
  const { page, live, status, confirm, changes, errors, send } =
    await prepare(t, { logged: true, gate: true, interrupt: true });
  await send({ input: "prompt" });
  await live.getByText(/Audio interrupted/).waitFor();
  await page.keyboard.press("F10");
  for (const label of ["Run", "Capture", "Listen"]) {
    await page.getByRole("menuitem", { name: label, exact: true }).press("Enter");
  }
  await page.getByRole("menuitem", { name: /^Tune/ }).first().press("Enter");
  await page.getByRole("dialog").filter({ hasText: "Finish this file first." }).waitFor();
  await confirm();
  await status(/Saved .*\.wav/);
  assert.equal(changes().length, 1);
  assert.equal(changes()[0].result.file.kind, "logged");
  assert.deepEqual(errors, []);
  await page.close();
});

for (const withLog of [false, true]) {
  test("Stale review preserves Finish for " + (withLog ? "logged" : "session"), async t => {
    const { page, live, finish, status, calls, confirm, changes, errors, tick, send } =
      await prepare(t, { logged: withLog, stale: true });
    await button(live, combined).press("Enter");
    await confirm();
    await status(/page changed/i);
    assert.equal(changes().length, 0);
    const id = withLog ? "listen.finishLoggedAudio" : "listen.finishAudio";
    const response = page.waitForResponse(reply => reply.url().endsWith("/api/work/invoke") &&
      reply.request().postDataJSON().id === id);
    await send({ input: "hold" });
    try {
      await finish.press("Enter");
      const result = await (await response).json();
      assert.ok(result.result, result.error);
      assert.equal(result.result.file, null);
    } finally {
      await send({ input: "release" });
    }
    const request = calls.find(c => c.id === id).request;
    const final = await tick();
    assert.equal(final.file?.record, request.record, JSON.stringify(final));
    assert.equal(final.file.state, "closed", final.file.says);
    await status(/Saved .*\.wav/);
    const follow = calls.find(c => c.id === "listen.watch" && c.result?.changes.targets[0]?.record).result.changes.targets[0];
    assert.equal(request.record, follow.record);
    assert.equal(request.runId, follow.runId);
    assert.deepEqual(errors, []);
    await page.close();
  });
}
