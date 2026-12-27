"use strict";

const assert = require("node:assert/strict");
const { spawn } = require("node:child_process");
const { once } = require("node:events");
const { createInterface } = require("node:readline");
const test = require("node:test");
const { chromium } = require("playwright-core");

async function open(t) {
  const app = spawn("py", ["-3.12", "-m", "tests.workspace.test_parity_alert_audio"],
    { windowsHide: true, stdio: ["pipe", "pipe", "inherit"] });
  const closed = once(app, "close");
  let browser;
  let pending = Promise.resolve();
  t.after(async () => {
    try {
      // Notices poll while the page is open. Finish their reads before closing the client.
      await browser?.close();
      await pending;
    } finally {
      app.stdin.end();
      assert.equal((await closed)[0], 0);
    }
  });
  const lines = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  async function read() {
    const line = await lines.next();
    assert.ok(!line.done, "Desktop client stopped");
    return JSON.parse(line.value);
  }
  const {html, assets} = await read();
  function send(request) {
    pending = pending.then(() => {
      app.stdin.write(JSON.stringify(request) + "\n");
      return read();
    });
    return pending;
  }

  browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND", "--mute-audio"]});
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(6000);
  const errors = [], calls = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const home = "/work/settings/notifications";
  let stale;
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    const path = url.pathname;
    if (path === home) return route.fulfill({contentType: "text/html", body: html});
    if (Object.hasOwn(assets, path)) return route.fulfill({body: assets[path],
      contentType: path.endsWith(".css") ? "text/css" : "application/javascript"});
    if (path.startsWith("/api/alerts/sounds/")) {
      const reply = await send({path});
      assert.equal(reply.status, 200);
      return route.fulfill({contentType: "audio/wav", body: Buffer.from(reply.wav, "base64")});
    }
    if (path === "/api/work/commands") return route.fulfill(await send({path}));
    if (path === "/api/work/describe") return route.fulfill(await send({path: path + url.search, headers: request.headers()}));
    if (path !== "/api/work/invoke") return route.abort();
    const json = request.postDataJSON();
    if (!(json.id.startsWith("alertAudio.") || json.id === "policy.load" || json.id === "notices.read")) return route.abort();
    const headers = Object.fromEntries(Object.entries(request.headers())
      .filter(([key]) => key.startsWith("x-workspace-") || key === "x-csrf-token"));
    if (json.id === stale) {
      if (json.request.stamp) json.request.stamp = "expired";
      else json.documentId = "expired";
      stale = null;
    }
    const reply = await send({path, method: request.method(), headers, json});
    if (json.id !== "notices.read") calls.push({id: json.id, status: reply.status, result: reply.json.result});
    if (page.hold === json.id && reply.status === 200) await new Promise(resolve => {
      page.release = resolve;
      page.asked();
    });
    return route.fulfill(reply);
  });
  await page.addInitScript(() => {
    const decoder = new OfflineAudioContext(1, 8000, 8000);
    window.output = {played: [], failures: 0, damaged: false, decodes: 0, active: 0};
    window.AudioContext = class {
      state = "running";
      createBuffer(...args) { return decoder.createBuffer(...args); }
      decodeAudioData(data) {
        output.decodes++;
        if (output.damaged) throw Error("Damaged media");
        return decoder.decodeAudioData(data);
      }
      createGain() { return {gain: {}, connect() {}, disconnect() {}}; }
      createBufferSource() {
        return {
          connect(gain) { this.gain = gain.gain; },
          disconnect() {},
          start() {
            const samples = this.buffer.getChannelData(0);
            if (output.active) throw Error("Overlapping sounds");
            output.played.push({frames: samples.length, level: this.gain.value,
              audible: samples.every(Number.isFinite) && samples.some(n => Math.abs(n) > 0.1)});
            if (output.failures > 0) {
              output.failures--;
              throw Error("Speaker unavailable");
            }
            output.active++;
            if (!output.hold) queueMicrotask(() => this.stop());
          },
          stop() {
            output.active--;
            this.onended();
          }
        };
      }
      close() {}
    };
  });
  await page.goto(origin + home);
  const pane = page.getByRole("region", {name: "Alert audio", exact: true});
  const label = name => pane.getByLabel(name, {exact: true});
  const see = text => pane.getByText(text, {exact: false}).first().waitFor();
  const button = key => pane.locator('[data-command="alertAudio.' + key + '"]');
  async function press(key) {
    await button(key).and(page.locator(":enabled")).waitFor();
    await button(key).press("Enter");
  }
  const dialog = page.getByRole("dialog");
  async function confirm() {
    await dialog.waitFor();
    assert.equal(await page.evaluate(() => document.activeElement.textContent), "Cancel");
    await dialog.getByRole("button", {name: "Confirm", exact: true}).press("Enter");
  }
  async function save() {
    await press("save");
    await confirm();
    await see("Audio choices saved.");
  }
  async function refuse(key) {
    stale = "alertAudio." + key;
    await press(key);
    await see("Refused or cancelled");
    assert.equal(calls.findLast(call => call.id === "alertAudio." + key).status, 409);
  }
  const output = () => page.evaluate(() => window.output);
  await press("load");
  await see("Audio choices loaded.");
  return {page, pane, label, press, confirm, save, see, output, dialog, refuse, calls, errors};
}

for (const key of ["save", "add"]) {
  test("STOP ALL while preparing alert audio " + key, async t => {
    const {page, press, label, dialog, calls, see, confirm} = await open(t);
    if (key === "save") {
      const held = new Promise(resolve => { page.asked = resolve; });
      page.hold = "alertAudio.load";
      await press(key);
      await held;
    } else {
      await label("Local audio file").setInputFiles(wav("bell", 300));
      await page.evaluate(() => {
        const read = File.prototype.arrayBuffer;
        File.prototype.arrayBuffer = async function () {
          await new Promise(resolve => { window.release = resolve; });
          return read.call(this);
        };
      });
      await press(key);
      await page.waitForFunction(() => window.release);
    }
    await page.keyboard.press("Control+Shift+F12");
    if (key === "save") page.release();
    else await page.evaluate(() => release());
    await page.waitForFunction(() => !!document.querySelector("dialog[open]") ||
      /cancelled/i.test(document.querySelector('[aria-label="Alert audio"]').innerText));
    assert.equal(calls.some(c => c.id === "alertAudio." + key), false);
    assert.equal(await dialog.count(), 0);
    await see("Refused or cancelled");
    if (key === "save") {
      const sent = new Promise(resolve => { page.asked = resolve; });
      page.hold = "alertAudio.save";
      await press(key);
      await confirm();
      await sent;
      await page.keyboard.press("Control+Shift+F12");
      page.release();
      await see("Audio choices saved.");
    }
  });
}

test("Survey and Drive share tone, category mute and level with a separate survey switch", async t => {
  const {page, label, press, save, see, dialog, output, refuse, errors} = await open(t);
  await refuse("load");
  await label("Preview source").selectOption("Survey");
  await label("Alert sound").selectOption("ping");
  await label("Category volume").selectOption("35");
  await press("preview");
  await see("Survey audio is off.");
  assert.equal((await output()).played.length, 0);
  await label("Survey audio").press("Space");
  await see("Test level 35%");
  await refuse("preview");
  await press("preview");
  await see("ping · Played at 35%");
  await save();
  await label("Mute category").check();
  await label("Alert sound").selectOption("silent");
  await press("save");
  await dialog.waitFor();
  await page.keyboard.press("Escape");
  await see("Refused or cancelled");
  await press("load");
  await see("Audio choices loaded.");
  assert.equal(await label("Alert sound").inputValue(), "ping");
  assert.equal(await label("Mute category").isChecked(), false);
  await label("Mute category").check();
  await refuse("save");
  await save();
  await press("notices");
  await see("Drive · Flock camera · ping · Category muted.");
  await see("Survey · Flock camera · ping · Category muted.");
  await label("Alert category").selectOption("axon");
  assert.equal(await label("Mute category").isChecked(), false);
  await label("Alert sound").selectOption("silent");
  await press("preview");
  await see("Silence selected.");
  await label("Alert sound").selectOption("speech");
  await label("Shared volume").selectOption("kinda");
  await press("preview");
  await see("Speech · Uh-oh · Played at 70%");
  assert.deepEqual((await output()).played.at(-1), {frames: 12800, level: 0.7, audible: true});
  await save();
  await press("load");
  await see("Audio choices loaded.");
  assert.equal(await label("Alert sound").inputValue(), "speech");
  await page.evaluate(() => { output.hold = true; });
  await press("preview");
  await see("Speech · Uh-oh · Playing");
  await label("Mute category").press("Space");
  await see("Speech · Uh-oh · Cancelled");
  assert.equal((await output()).active, 0);
  assert.deepEqual(errors, []);
});

function wav(name, hz) {
  const buffer = Buffer.alloc(1644);
  buffer.write("RIFF");
  buffer.writeUInt32LE(buffer.length - 8, 4);
  buffer.write("WAVEfmt ", 8);
  buffer.writeUInt32LE(16, 16);
  buffer.writeUInt16LE(1, 20);
  buffer.writeUInt16LE(1, 22);
  buffer.writeUInt32LE(8000, 24);
  buffer.writeUInt32LE(16000, 28);
  buffer.writeUInt16LE(2, 32);
  buffer.writeUInt16LE(16, 34);
  buffer.write("data", 36);
  buffer.writeUInt32LE(1600, 40);
  for (let i = 0; i < 800; i++) buffer.writeInt16LE(12000 * Math.sin(i * Math.PI * hz / 4000), 44 + 2 * i);
  return {name: name + ".wav", mimeType: "audio/wav", buffer};
}

// A 550 Hz sine generated locally and encoded as MPEG Layer III.
const mp3 = {name: "bell.mp3", mimeType: "audio/mpeg",
  buffer: Buffer.from("SUQzBAAAAAAACgAAAAAAAAAAAAD/4xjEAAyQsq25SAAAZUAu23Ad3d3d+kREr/5d3/9Er3dBQGgCgCgLA8Md8oc/P8o7h/lPf0e/+GAffWBAxwfVMi8SRj/l0cL/4xjECA6A9pwBjdAATh7f4lw7QuoDZ1/EKYAnUfYk/z/KDDcdv//yqhNOMf//+rS0tampsTv8qIgqCoiPf+v/Hg8YVP8WGFT/4xjECQ6BLqABiqAAERp0kggAKAIADiIG8ADzwKBACyIyHCSIDBjxvkDIOb//+Zl83WXwuf/6RO8Pl3//k3AvkAH/7My/xmb/4xjECg84trD5wwgDZf2ZmZf4wYCAiYCAgJqoCN/+gw34oKFb6CgwV+IKFP/EGf/QUKCvxBgo78YQV//kd//KTEFNRTMuMTA=", "base64")};

test("Local clips decode, prefer WAV and restore only confirmed assignments", async t => {
  const {page, label, press, save, confirm, see, dialog, refuse, output, calls, errors} = await open(t);
  const choose = files => label("Local audio file").setInputFiles(files);
  await choose({...mp3, buffer: Buffer.from("ID3damaged")});
  await press("add");
  await see("Cannot decode this clip");
  await choose([mp3, wav("bell", 300)]);
  await refuse("add");
  await press("add");
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /bell.wav.*0.10 seconds/s);
  await confirm();
  await see("Local clip added.");
  await choose(mp3);
  await press("add");
  await see("Name already used");
  await choose({...mp3, name: "ring.mp3"});
  await press("add");
  await confirm();
  await see("Local clip added.");
  assert.equal(calls.findLast(call => call.id === "alertAudio.add").result.clips.length, 2);
  await label("Alert sound").selectOption("my:ring");
  await press("preview");
  await see("my:ring · Played at 45%");
  assert.ok((await output()).played.at(-1).audible);
  await label("Alert sound").selectOption("my:bell");
  await save();
  await label("Saved clip").selectOption("bell");
  await see("Removal restores defaults for Flock camera");
  await page.evaluate(() => { output.damaged = true; });
  await press("preview");
  await see("Sound failed twice.");
  assert.equal((await output()).decodes, 3);
  await refuse("remove");
  await press("remove");
  await dialog.waitFor();
  assert.match(await dialog.innerText(), /Flock camera/);
  await page.keyboard.press("Escape");
  await see("Refused or cancelled");
  await press("load");
  await see("Audio choices loaded.");
  assert.equal(await label("Alert sound").inputValue(), "my:bell");
  await press("remove");
  await confirm();
  await see("Clip removed.");
  assert.equal(await label("Alert sound").inputValue(), "");
  assert.equal(await label("Saved clip").inputValue(), "ring");
  assert.deepEqual(errors, []);
});

test("Battery and write faults lead the queue, retry once and stay visible when muted", async t => {
  const {page, pane, label, press, save, see, output, refuse, errors} = await open(t);
  await label("Alert sound").selectOption("ping");
  await label("Category volume").selectOption("20");
  await label("Survey audio").check();
  await save();
  await refuse("notices");
  await page.evaluate(() => { output.failures = 3; });
  await press("notices");
  await see("Survey · Flock camera · ping · Played at 20%");
  const faults = pane.getByRole("alert");
  assert.match(await faults.innerText(), /Low battery.*Sound failed twice.*Cannot save.*Played at 45%/s);
  const played = (await output()).played;
  assert.deepEqual(played.map(p => p.level), [0.45, 0.45, 0.45, 0.45, 0.2, 0.2]);
  assert.ok(played.every(p => p.audible));
  await label("Shared sound").uncheck();
  await save();
  await press("notices");
  await see("Drive · Flock camera · ping · Shared sound is off.");
  assert.match(await faults.innerText(), /Low battery.*Shared sound is off.*Cannot save.*Shared sound is off/s);
  assert.equal((await output()).played.length, played.length);
  await press("preview");
  await see("Shared sound is off.");
  assert.match(await faults.innerText(), /Cannot save/);
  assert.deepEqual(errors, []);
});
