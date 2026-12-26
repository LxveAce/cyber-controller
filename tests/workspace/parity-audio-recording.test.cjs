"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const { deskClient } = require("./desk-client.cjs");

async function mount(t, hz) {
  const { first: { html, assets }, send, page } =
    await deskClient(t, "tests.workspace.test_parity_audio_recording");
  // A receiver refresh supersedes pending workspace reviews. Advance it between commands.
  await page.clock.install({ time: 1799999900000 });
  await page.clock.pauseAt(1800000000000);
  page.setDefaultTimeout(8000);
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  let stale;
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (path === home) return route.fulfill({ contentType: "text/html", body: html });
    if (Object.hasOwn(assets, path)) return route.fulfill({ body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript" });
    if (path.startsWith("/api/sdr/listen/")) {
      const { pcm, ...reply } = await send({ path: path + url.search });
      return route.fulfill({ ...reply, body: Buffer.from(pcm, "base64") });
    }
    if (path === "/api/work/commands") return route.fulfill(await send({ path }));
    if (path !== "/api/work/invoke") return route.abort();
    const json = request.postDataJSON();
    if (!json.id.startsWith("listen.")) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const meant = json.id === stale;
    if (meant) {
      json.request.runId = "0".repeat(32);
      stale = null;
    }
    const reply = await send({ path, method: request.method(), headers, json });
    calls.push({ ...json, meant, status: reply.status, result: reply.json.result });
    return route.fulfill(reply);
  });

  await page.goto(origin + home);
  const live = page.getByRole("region", { name: "Live listening" });
  await live.getByText("Receiver available.", { exact: true }).waitFor();
  await live.getByLabel("Frequency (Hz)").fill(String(hz));
  await live.getByLabel("I understand", { exact: false }).check();
  const dialog = page.getByRole("dialog");
  const confirm = () => dialog.getByRole("button", { name: "Confirm" }).press("Enter");
  await live.getByRole("button", { name: "Start receiver · WRITES" }).click();
  await confirm();

  const pane = page.getByRole("region", { name: "Audio recording", exact: true });
  const button = name => pane.getByRole("button", { name, exact: true });
  async function press(name) {
    const enabled = button(name).and(page.locator(":enabled"));
    await enabled.waitFor();
    await enabled.press("Enter");
  }
  async function succeed(id, name) {
    const asked = page.waitForRequest(request => request.url().endsWith("/api/work/invoke") &&
      request.postDataJSON().id === "listen." + id);
    await press(name);
    assert.equal((await (await asked).response()).status(), 200);
  }
  const line = text => pane.getByRole("status").filter({ hasText: text });
  const see = text => line(text).waitFor();
  // The file is written and closed on a thread of its own, and a busy disk may hold that up past a
  // command's reply. The page then shows it at a later look, and the clock here brings that one.
  async function settles(text) {
    for (let looks = 0; looks < 40; looks++) {
      if (await line(text).waitFor({ timeout: 250 }).then(() => true, () => false)) return;
      await page.clock.fastForward(1000);
    }
    await see(text);
  }
  async function refuse(id, name) {
    stale = "listen." + id;
    await press(name);
    await see("Refused");
    assert.equal(calls.findLast(c => c.id === "listen." + id).status, 409);
  }
  await see(String(hz));
  const field = live.getByLabel("Frequency (Hz)");
  await field.fill(String(hz + 100000));
  assert.ok(await button(begin).isDisabled());
  await field.fill(String(hz));
  assert.ok(await button(begin).isDisabled());
  await live.getByLabel("I understand", { exact: false }).check();
  return { page, pane, calls, errors, send, see, settles, dialog, press, succeed, button, confirm,
    refuse };
}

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
