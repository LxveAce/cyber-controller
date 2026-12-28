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
