"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

const changed = "Frequency or mode changed. Acknowledge the notice again to start, tune or record.";

async function workspace(t) {
  const server = spawn("py", ["-3.12", "-m", "tests.workspace.test_listen_tuning"],
    {windowsHide: true, stdio: ["pipe", "pipe", "inherit"]});
  const closed = once(server, "close");
  const lines = createInterface({input: server.stdout})[Symbol.asyncIterator]();
  let browser;
  t.after(async () => {
    await browser?.close();
    server.stdin.end();
    assert.equal((await closed)[0], 0);
  });
  async function receive() {
    const line = await lines.next();
    assert.ok(!line.done, "The app client closed early");
    return JSON.parse(line.value);
  }
  const {html, assets} = await receive();
  browser = await chromium.launch({channel: "chrome", headless: true, args: [
    "--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND",
    "--mute-audio", "--disable-audio-output"]});
  const page = await browser.newPage({serviceWorkers: "block"});
  const errors = [], commands = [], responses = [];
  page.on("pageerror", error => errors.push(error.message));
  page.setDefaultTimeout(8000);
  const origin = "https://workspace.invalid";
  const home = "/work/capture/listen";
  await page.addInitScript(() => {
    document.addEventListener("listen-controls", event => { window.controls = event.detail; }, true);
    const start = AudioBufferSourceNode.prototype.start;
    const connect = AudioBufferSourceNode.prototype.connect;
    AudioBufferSourceNode.prototype.connect = function (destination, ...args) {
      window.audioOutput = destination;
      return connect.call(this, destination, ...args);
    };
    AudioBufferSourceNode.prototype.start = function (at) {
      window.buffered = [this.buffer.numberOfChannels, this.buffer.sampleRate, at >= this.context.currentTime];
      return start.call(this, at);
    };
  });
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname === "/api/work/describe" ? url.pathname + url.search : url.pathname;
    if (path === home) return route.fulfill({contentType: "text/html", body: html});
    if (Object.hasOwn(assets, path)) return route.fulfill({body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript"});
    const pcm = path.endsWith("/pcm");
    if (!pcm && !["/api/work/commands", "/api/work/invoke", "/api/work/describe?page=listen"].includes(path)) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    const message = {path: url.pathname + url.search, headers, method: request.method()};
    if (path === "/api/work/invoke") {
      message.json = request.postDataJSON();
      if (!message.json.id.startsWith("listen.")) return route.abort();
      commands.push(message.json);
    }
    server.stdin.write(JSON.stringify(message) + "\n");
    const reply = await receive();
    if (pcm) {
      reply.body = Buffer.from(reply.body, "base64");
      reply.contentType = "application/octet-stream";
    } else if (message.json) responses.push(reply.json);
    await route.fulfill(reply);
  });
  t.after(async () => {
    assert.deepEqual(errors, []);
    assert.doesNotMatch(JSON.stringify([commands, responses]), /alpha-local|beta-local/);
  });
  await page.goto(origin + home);
  const live = page.getByRole("region", {name: "Live listening"});
  const tuning = page.getByRole("region", {name: "Tuning preview"});
  const prefs = page.getByRole("region", {name: "Listening preferences"});
  const visible = (panel, text) => panel.getByRole("status").filter({hasText: text}).waitFor();
  const preview = text => visible(tuning, text);
  const status = text => visible(live, text);
  const button = name => live.getByRole("button", {name, exact: true});
  const start = button("Start receiver · WRITES");
  const stop = button("Stop receiver");
  const tune = button("Tune · WRITES");
  const dialog = page.getByRole("dialog");
  const confirm = () => dialog.getByText("Confirm", {exact: true}).click();
  const mhz = tuning.getByLabel("Frequency (MHz)");
  const channel = tuning.getByLabel("Channel");
  const mode = live.getByRole("combobox", {name: "Mode", exact: true});
  const gain = live.getByRole("combobox", {name: "Receiver gain"});
  const squelch = live.getByRole("combobox", {name: "Receiver squelch"});
  const accept = live.getByLabel("I understand");
  await visible(prefs, "Defaults ·");
  return {page, commands, responses, live, tuning, prefs, preview, visible, status, button,
    start, stop, tune, confirm, dialog, mhz, channel, mode, gain, squelch, accept};
}

test("MHz, numbered channels and rapid fractional steps preview before starting", async t => {
  const {commands, live, tuning, prefs, preview, visible, status, start, mhz, channel, mode, accept} =
    await workspace(t);
  await status("Receiver available.");
  await accept.check();
  assert.ok(await start.isEnabled());
  await mhz.fill("162.55");
  await preview("Channel 7 of 7");
  await live.getByText(changed).waitFor();
  assert.ok(!await accept.isChecked());
  assert.ok(await start.isDisabled());
  assert.equal(await start.getAttribute("title"), "Acknowledge the notice first.");
  assert.equal(await mode.inputValue(), "nfm");
  await tuning.getByText("Step up").click();
  await preview("162400000 Hz");
  await tuning.getByText("Step down").click();
  await preview("162550000 Hz");
  await channel.fill("2");
  await preview("162425000 Hz");
  await channel.fill("5");
  await preview("162500000 Hz");
  await channel.fill("8");
  await preview("Choose a listed channel");
  assert.ok(await start.isDisabled());
  await mhz.fill("1767");
  await preview("between 24 and 1766");
  assert.ok(await start.isDisabled());
  await mhz.fill("99,5");
  await preview("200 kHz step");
  assert.equal(await mode.inputValue(), "wfm");
  await prefs.getByLabel("Country").selectOption("GB");
  await visible(prefs, "Band plan for GB");
  await mhz.fill("118");
  await preview("25/3 kHz step");
  assert.equal(await mode.inputValue(), "am");
  await mhz.press("ArrowDown");
  await preview("136975000 Hz");
  await mhz.press("ArrowUp");
  await preview("118000000 Hz");
  await mhz.press("ArrowUp");
  await mhz.press("ArrowUp");
  await mhz.press("ArrowUp");
  await preview("118025000 Hz");
  assert.equal(await mhz.inputValue(), "118.025");
  assert.ok(await start.isDisabled());
  await accept.check();
  assert.ok(await start.isEnabled());
  assert.ok(commands.every(c => !["listen.start", "listen.receive", "listen.retune"].includes(c.id)));
});

test("a fixed preset survives stepping and a typed base wins over the last preview", async t => {
  const {page, commands, prefs, visible, tuning, preview, mhz, mode, live, start, accept} =
    await workspace(t);
  await prefs.getByLabel("Preset").selectOption("guard");
  await visible(prefs, "Air emergency · Air voice");
  await tuning.getByText("Step up").click();
  await preview(/Hz/);
  assert.equal(await live.getByLabel("Frequency (Hz)").inputValue(), "121500000");
  await preview("Fixed frequency");
  assert.equal(await prefs.getByLabel("Preset").inputValue(), "guard");
  const sent = () => commands.filter(c => c.id === "listen.previewTuning").map(c => c.request);
  assert.equal(sent().length, 1);
  assert.equal(sent()[0].automatic, false);
  await prefs.getByLabel("Country").selectOption("GB");
  await visible(prefs, "Band plan for GB");
  await accept.check();
  await mhz.evaluate(input => {
    input.value = "118";
    input.dispatchEvent(new Event("input", {bubbles: true}));
    for (let i = 0; i < 3; i++) input.dispatchEvent(new KeyboardEvent("keydown",
      {key: "ArrowUp", bubbles: true}));
  });
  assert.ok(await start.isDisabled());
  await preview("118025000 Hz");
  assert.equal(sent().length, 2);
  assert.equal(sent()[1].automatic, true);
  assert.equal(sent()[1].mhz, "118");
  assert.equal(sent()[1].offset, 3);
  assert.ok(sent()[1].edit >= sent()[0].edit + 4);
  assert.equal(await mode.inputValue(), "am");
  await page.evaluate(edit => {
    document.querySelector("#document").dispatchEvent(new CustomEvent("result", {detail: {
      kind: "tuningPreview", country: "US", freq_hz: 99500000, preset: "fm",
      step_hz: 200000, edit, mode: "wfm", title: "FM broadcast"
    }}));
  }, sent()[0].edit);
  assert.equal(await mhz.inputValue(), "118.025");
  assert.equal(await prefs.getByLabel("Preset").inputValue(), "air");
  await page.keyboard.press("F10");
  for (const name of ["Tools", "Capture", "Listen", "Preview tuning"]) {
    await page.getByRole("menuitem", {name, exact: true}).first().press("Enter");
  }
  await preview("118025000 Hz");
  await page.waitForFunction(edit => window.controls.read().edit > edit,
    sent()[1].edit + 1);
  await page.locator(".palette-trigger").click();
  await page.locator(".ws-palette input").fill("listen.previewTuning");
  await page.locator(".ws-palette input").press("Enter");
  await page.waitForFunction(edit => window.controls.read().edit > edit,
    sent()[2].edit + 1);
  const {edit, ...menu} = sent()[2];
  const {edit: later, ...palette} = sent()[3];
  assert.deepEqual(menu, palette);
  assert.equal(menu.preset, "air");
  assert.equal(menu.step_hz, 8333);
  assert.equal(menu.automatic, false);
  assert.equal(later, edit + 1);
});

test("a restored audio draft supplies the reviewed start and local playback level", async t => {
  const {page, commands, prefs, visible, live, start, stop, accept, gain, mode, squelch,
    mhz, confirm, status, dialog} = await workspace(t);
  const volume = live.getByLabel("Output volume");
  const preset = prefs.getByLabel("Preset");
  await preset.selectOption("guard");
  await visible(prefs, "Air emergency · Air voice");
  await gain.selectOption("33.8");
  await volume.fill("55");
  await squelch.selectOption("8");
  await prefs.getByText(/Gain.*auto → 33.8/).waitFor();
  await prefs.getByText("Save settings · WRITES").click();
  await confirm();
  await visible(prefs, "Saved ·");
  await accept.check();
  await gain.selectOption("auto");
  await volume.fill("20");
  await squelch.selectOption("1");
  await live.getByLabel("Mute", {exact: true}).check();
  const before = commands.length;
  await prefs.getByText("Restore settings", {exact: true}).click();
  await visible(prefs, /Restored · .* · AM · Fixed · Gain 33.8 · Volume 55% · Squelch 8/);
  assert.deepEqual(commands.slice(before).filter(c => c.id !== "listen.watch").map(c => c.id),
    ["listen.restoreChoices"]);
  assert.equal(await page.evaluate(() => !!window.audioOutput), false);
  assert.equal(await accept.isChecked(), false);
  assert.equal(await start.isDisabled(), true);
  assert.equal(await mhz.inputValue(), "121.5");
  assert.ok(await live.getByLabel("Mute", {exact: true}).isChecked());
  await live.getByLabel("Mute", {exact: true}).uncheck();
  await mode.selectOption("wfm");
  assert.equal(await squelch.inputValue(), "8");
  assert.ok(await squelch.isDisabled());
  await live.getByText("Off in wide FM").waitFor();
  await accept.check();
  await start.click();
  await dialog.waitFor();
  assert.equal(commands.findLast(c => c.id === "listen.receive").request.squelch, 0);
  await page.keyboard.press("Escape");
  await status("cancelled");
  await mode.selectOption("am");
  assert.equal(await squelch.inputValue(), "8");
  await volume.fill("11");
  await prefs.getByText(/Volume.*55% → 11%/).waitFor();
  const edits = commands.length;
  await prefs.getByText("Undo edits").click();
  assert.equal(await volume.inputValue(), "55");
  assert.deepEqual(commands.slice(edits).filter(c => c.id !== "listen.watch"), []);
  await accept.check();
  await start.click();
  await dialog.waitFor();
  const request = commands.findLast(c => c.id === "listen.receive").request;
  assert.deepEqual([request.mode, request.freq_hz, request.gain, request.squelch,
    request.acknowledgedHz, request.acknowledgedMode], ["am", 121500000, "33.8", 8, 121500000, "am"]);
  await page.keyboard.press("Escape");
  await status("cancelled");
  await page.keyboard.press("F10");
  for (const name of ["Run", "Capture", "Listen"]) {
    await page.getByRole("menuitem", {name, exact: true}).press("Enter");
  }
  await page.getByRole("menuitem", {name: /^Start with gain and squelch/}).first().press("Enter");
  await dialog.waitFor();
  assert.deepEqual(commands.findLast(c => c.id === "listen.receive").request, request);
  await page.keyboard.press("Escape");
  await dialog.waitFor({state: "hidden"});
  await page.locator(".palette-trigger").click();
  await page.locator(".ws-palette input").fill("listen.receive");
  await page.locator(".ws-palette input").press("Enter");
  await dialog.waitFor();
  assert.deepEqual(commands.findLast(c => c.id === "listen.receive").request, request);
  await confirm();
  await status("Reported gain 33.8 dB");
  await page.waitForFunction(() => !!window.audioOutput);
  assert.ok(Math.abs(await page.evaluate(() => window.audioOutput.gain.value) - 0.55) < 0.001);
  assert.ok(await prefs.getByText("Undo edits").isDisabled());
  await mhz.fill("99.5");
  await visible(page.getByRole("region", {name: "Tuning preview"}), "Stop to switch modes");
  assert.equal(await mode.inputValue(), "am");
  await stop.click();
  await status("Receiver released.");
});

test("Local receiver choice, reviewed gain, live gate, buffered mono, mute and release", async t => {
  const {page, live, prefs, visible, start, stop, tune, dialog, confirm, status, preview, mhz,
    button, gain, squelch, accept, commands, responses} = await workspace(t);
  const serial = live.getByLabel("Match serial locally");
  const receiver = live.getByRole("combobox", {name: "Receiver", exact: true});
  await serial.fill("missing");
  await live.getByText("No matching free receiver.", {exact: false}).waitFor();
  assert.ok(await start.isDisabled());
  for (const [id, name] of [["beta-local", "Topaz"], ["alpha-local", "Quartz"]]) {
    await serial.fill(id);
    await live.getByText(new RegExp(name + " .*Serial ID")).waitFor();
    await visible(prefs, name);
    assert.match(await receiver.locator("option:checked").innerText(), new RegExp(name + " · USB"));
    assert.equal(await serial.inputValue(), "");
  }
  await mhz.fill("118");
  await preview("118000000 Hz");
  await gain.selectOption("7.7");
  await squelch.selectOption("5");
  assert.ok(await start.isDisabled());
  await accept.check();
  await start.click();
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /"freq_hz": 118000000/);
  assert.match(await dialog.innerText(), /"squelch": 5/);
  assert.equal(await dialog.getByText("Cancel", {exact: true}).evaluate(
    el => el === document.activeElement), true);
  await page.keyboard.press("Escape");
  await status("cancelled");
  assert.ok(!responses.some(reply => reply.result?.started));
  await start.click();
  await confirm();
  await status("Reported gain 7.7 dB");
  await status("Quartz");
  const signal = live.locator(".listen-monitor span").filter({hasText: "Gate closed"});
  await signal.waitFor();
  assert.match(await signal.innerText(), /Suppressed intervals observed 1/);
  assert.match(await signal.innerText(), /Samples dropped 0/);
  assert.deepEqual(await page.evaluate(() => window.buffered), [1, 24000, true]);
  const volume = live.getByLabel("Output volume");
  const mute = live.getByLabel("Mute", {exact: true});
  const actual = () => page.evaluate(() => window.audioOutput.gain.value);
  await volume.press("Home");
  assert.equal(await actual(), 0);
  await volume.press("End");
  assert.equal(await actual(), 1);
  await mute.check();
  assert.equal(await actual(), 0);
  await live.getByText("Muted", {exact: true}).waitFor();
  await volume.press("ArrowLeft");
  assert.equal(await actual(), 0);
  await mute.uncheck();
  assert.ok(Math.abs(await actual() - 0.99) < 0.001);
  await squelch.selectOption("0");
  const apply = button("Apply squelch · WRITES");
  await apply.click();
  await dialog.getByText("Cancel", {exact: true}).click();
  await status("cancelled");
  await live.getByText(/Gate closed.*Squelch 5/).waitFor();
  await apply.click();
  await confirm();
  await live.getByText(/Gate open.*Squelch 0/).waitFor();
  await mhz.fill("119");
  await preview("119000000 Hz");
  await live.getByText(changed).waitFor();
  assert.ok(await tune.isDisabled());
  assert.equal(await tune.getAttribute("title"), "Acknowledge the notice first.");
  assert.ok(!commands.some(c => c.id === "listen.retune"));
  await accept.check();
  await tune.click();
  await dialog.getByText("Cancel", {exact: true}).click();
  assert.ok(!responses.some(reply => reply.result?.tuned));
  await mhz.fill("121.5");
  await preview("121500000 Hz");
  assert.ok(await tune.isDisabled());
  await accept.check();
  await tune.click();
  await confirm();
  await status("Requested 121500000 Hz");
  await live.getByText(/Overload/).waitFor();
  const recording = page.getByRole("region", {name: "Audio recording", exact: true});
  const record = recording.getByRole("button", {name: "Start recording · WRITES", exact: true});
  await record.and(page.locator(":enabled")).waitFor();
  await mhz.fill("119");
  await preview("119000000 Hz");
  assert.ok(await record.isDisabled());
  await accept.check();
  await live.getByText("This acknowledgement is for 119000000 Hz. Tune there before recording.").waitFor();
  assert.ok(await record.isDisabled());
  await mhz.fill("121.5");
  await preview("121500000 Hz");
  await live.getByText(changed).waitFor();
  assert.ok(await record.isDisabled());
  await accept.check();
  await record.and(page.locator(":enabled")).waitFor();
  assert.ok(!commands.some(c => c.id === "listen.beginAudio"));
  await stop.click();
  await status("Receiver released.");
  assert.equal(await page.evaluate(() => window.audioOutput.context.state), "closed");
  await receiver.selectOption({index: 1});
  await visible(prefs, "Topaz");
  await mhz.fill("162.4");
  await preview("162400000 Hz");
  await gain.selectOption("14.4");
  await squelch.selectOption("6");
  await accept.check();
  await start.click();
  await confirm();
  await live.getByText(/Relative quiet.*Gate closed/).waitFor();
  await status("Reported gain 14.4 dB");
  await status("Topaz");
  await stop.click();
  await status("Receiver released.");
  await live.getByText(/Receiver free/).waitFor();
});

test("Wide FM excludes squelch and distinguishes a stalled receiver from a driver failure", async t => {
  const {live, mhz, preview, start, status, squelch, accept, confirm} = await workspace(t);
  for (const [value, reason] of [["100.5", "Receiver audio stopped."], ["100.1", "driver"],
    ["100.3", "index changed"]]) {
    await mhz.fill(value);
    await preview("FM broadcast");
    assert.ok(await squelch.isDisabled());
    await accept.check();
    await start.click();
    await confirm();
    if (value === "100.5") {
      await live.getByText(/Mono audio buffered.*Output gaps/).waitFor();
      await live.getByText(/Buffer empty.*Output gaps [1-9]/).waitFor();
      await status("Reported gain automatic");
    }
    await status(reason);
    await status("Receiver released.");
    await live.getByText(/Receiver free/).waitFor();
    assert.ok(!await accept.isChecked() && await start.isDisabled());
  }
});
