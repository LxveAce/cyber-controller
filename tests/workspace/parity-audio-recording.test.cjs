"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

async function mount(t, hz) {
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_audio_recording"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(app, "close");
  let browser, page;
  // The page asks the receiver for its state until it closes. A request in flight gets its
  // reply before the client is told to end.
  t.after(async () => {
    try {
      if (page && !page.isClosed()) await page.unrouteAll({ behavior: "wait" });
      if (browser) await browser.close();
    } finally {
      app.stdin.end();
    }
    assert.equal((await closed)[0], 0);
  });
  const lines = createInterface({ input: app.stdout })[Symbol.asyncIterator]();
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop test client stopped");
    return JSON.parse(line.value);
  }
  const { html, assets } = await receive();
  let queue = Promise.resolve();
  function send(message) {
    queue = queue.then(() => {
      app.stdin.write(JSON.stringify(message) + "\n");
      return receive();
    });
    return queue;
  }

  browser = await chromium.launch({ channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"] });
  page = await browser.newPage({ serviceWorkers: "block" });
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
    if (json.id === stale) {
      json.request.runId = "0".repeat(32);
      stale = null;
    }
    const reply = await send({ path, method: request.method(), headers, json });
    calls.push({ ...json, status: reply.status, result: reply.json.result });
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
  const see = text => pane.getByRole("status").filter({ hasText: text }).waitFor();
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
  return { page, pane, calls, errors, send, see, dialog, press, button, confirm, refuse };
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
    const { page, pane, calls, errors, send, see, dialog, press, button, confirm, refuse } =
      await mount(t, hz);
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
    await page.clock.fastForward(1000);
    await see(/Recording.*\.part.*1004 bytes/);
    assert.ok(await button(remove).isDisabled());
    await send({ input: "samples" });
    await press(refresh);
    await see("2924 bytes");
    await refuse("finishAudio", finish);
    await press(finish);
    await see(/Closed.*\.wav.*2924 bytes/);
    await refuse("audioFiles", refresh);
    await press(refresh);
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
    await see(/Restored.*Closed.*2924 bytes/);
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
    await page.clock.fastForward(1000);
    await see(/Recording.*\.part.*1004 bytes/);
    await send({ input: "eof" });
    await press(refresh);
    await see(/Partial.*\.wav.*1004 bytes/);
    assert.ok(await button(remove).isDisabled());
    const files = pane.getByRole("combobox");
    const closed = calls.find(c => c.id === "listen.finishAudio" && c.status === 200);
    await files.selectOption(closed.request.record);
    await see(/Closed.*2924 bytes/);
    assert.ok(await button(remove).isEnabled());
    assert.deepEqual(errors, []);
    await page.close();
  });
}
