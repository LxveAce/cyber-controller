"use strict";

const assert = require("node:assert/strict");
const {spawn} = require("node:child_process");
const {once} = require("node:events");
const {createInterface} = require("node:readline");
const test = require("node:test");
const {chromium} = require("playwright-core");

test("test beacon replay through the signed-in Evidence shell", async t => {
  const browser = await chromium.launch({channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]});
  t.after(() => browser.close());
  const app = spawn("py", ["-3.12", "-u", "-m", "tests.workspace.test_meter_tools"],
    {windowsHide: true, stdio: ["pipe", "pipe", "ignore"]});
  const done = once(app, "close");
  const replies = createInterface({input: app.stdout})[Symbol.asyncIterator]();
  t.after(async () => {
    app.stdin.end();
    assert.equal((await done)[0], 0);
  });
  const page = await browser.newPage({serviceWorkers: "block"});
  page.setDefaultTimeout(7000);
  const errors = [], posts = [];
  page.on("pageerror", error => errors.push(error.message));
  const origin = "https://workspace.invalid";
  const path = "/work/analyze/evidence";
  let reject = false, hold, snapshot;
  await page.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    const address = url.pathname + url.search;
    if (url.origin !== origin || !(address.startsWith("/work/assets/") ||
        [path, "/api/work/commands", "/api/work/invoke"].includes(address))) return route.abort();
    const data = address === "/api/work/invoke" ? request.postDataJSON() : null;
    const meter = data?.id === "evidence.readMeter";
    if (meter && reject) data.revision = -1;
    app.stdin.write(JSON.stringify({path: address, method: request.method(), headers: request.headers(),
      data: data ? JSON.stringify(data) : request.postData()}) + "\n");
    const reply = JSON.parse((await replies.next()).value);
    if (address === "/api/work/commands") snapshot = JSON.parse(reply.body);
    if (meter) {
      posts.push({data, status: reply.status, result: JSON.parse(reply.body).result});
      if (hold) await hold;
    }
    await route.fulfill(reply);
  });

  // Render the oscillator and gain into memory without an audio device.
  await page.addInitScript(() => {
    window.tones = [];
    window.AudioContext = class extends OfflineAudioContext {
      constructor() {
        super(1, 8000, 16000);
        window.tones.push(this);
      }
      async resume() {}
      async close() {}
      createOscillator() {
        const tone = super.createOscillator();
        const stop = tone.stop.bind(tone);
        tone.stop = at => {
          stop(at);
          this.output = this.startRendering().then(buffer => {
            const samples = buffer.getChannelData(0);
            return {hz: tone.frequency.value, peak: Math.max(...samples)};
          });
        };
        return tone;
      }
    };
  });
  await page.goto(origin + path);
  const region = (parent, name) => parent.getByRole("region", {name, exact: true});
  const panel = region(page, "Test beacon replay");
  const signal = region(panel, "Signal meter");
  const radio = region(panel, "Radio detail");
  const health = region(panel, "Input health");
  const history = panel.getByRole("table", {name: /Signal history/});
  const gauge = signal.getByRole("meter", {name: "Smoothed signal"});
  const status = panel.getByRole("status", {name: "Replay status"});
  const button = (parent, name) => parent.getByRole("button", {name, exact: true});
  const select = (parent, name, value) =>
    parent.getByRole("combobox", {name, exact: true}).selectOption(String(value));
  const seek = second => select(panel, "Replay time", second);
  const sample = index => select(panel, "Test address", index);
  const mute = parent => parent.getByRole("checkbox", {name: "Mute cues"});
  const reset = parent => button(parent, "Reset peak and trail");
  const read = button(panel, "Read test beacon");
  const tones = () => page.evaluate(() => Promise.all(window.tones.map(tone => tone.output)));
  await read.waitFor();
  const config = await page.locator("#workspace-config").evaluate(node => JSON.parse(node.textContent)[0]);
  const raw = page.locator("#work-raw");
  const rows = () => history.evaluate(table => table.tBodies[0].rows.length);
  assert.equal(posts.length, 0);
  assert.match(await status.innerText(), /Waiting/);

  async function change(action) {
    const count = posts.length;
    const response = page.waitForResponse(res => res.url().endsWith("/api/work/invoke") &&
      res.request().postDataJSON().id === "evidence.readMeter");
    await action();
    await response;
    await status.filter({hasText: reject ? /refused/ : /recorded seconds/}).waitFor();
    assert.equal(posts.length, count + 1);
    const {status: code, data, result} = posts.at(-1);
    assert.equal(code, reject ? 409 : 200);
    if (reject) return;
    assert.equal(data.documentId, config.documentId);
    assert.equal(data.revision, config.revision);
    assert.equal(data.registryRevision, snapshot.revision);
    assert.deepEqual(JSON.parse(await raw.textContent()), result);
    assert.ok((await status.innerText()).includes("Address " + result.address +
      " · " + result.second + " s · " + result.state));
    if (result.current) {
      assert.equal(await gauge.getAttribute("aria-valuenow"), String(result.level));
      assert.equal(await gauge.innerText(), "■".repeat(result.level) + "□".repeat(7 - result.level));
    } else assert.equal(await gauge.count(), 0);
    for (const view of [signal, radio]) {
      assert.equal(await mute(view).isChecked(), result.muted);
      for (const [name, value] of [["Scale", result.scale], ["Cue volume", result.volume]]) {
        assert.equal(await view.getByRole("combobox", {name}).inputValue(), String(value));
      }
      if (result.current) {
        assert.ok((await view.innerText()).includes("Level " + result.level + " of 7"));
        assert.ok((await view.innerText()).includes("Peak " + result.peak + " dBm"));
      }
    }
    return result;
  }

  await t.test("fields, grade, calibrated estimate, history and age", async () => {
    await change(async () => {
      await read.press("Control+k");
      const palette = page.locator("#tools").getByRole("combobox", {name: "Find a page or command"});
      await palette.fill("Read test beacon");
      await palette.press("Enter");
    });
    assert.match(await radio.innerText(), /Corroborated.*00000000-0000-4000-8000-000000000001.*7 \/ 3.*-59 dBm.*About .* m.*Reflections/s);
    assert.match(await signal.innerText(), /Falling.*30 s trail/s);
    assert.equal(await rows(), 30);
    await history.focus();
    assert.ok(await history.evaluate(node => document.activeElement === node));
    assert.match(await history.innerText(), /36\s+-64/);
    assert.match(await health.innerText(), /Left · Active · 1 readings\/s · Age 0 s.*Right · Active.*Auxiliary · Failed.*Incomplete frame/s);
    for (const [second, state] of [[0, "Waiting"], [40, "Stale"], [49, "Lost"]]) {
      await change(() => seek(second));
      assert.match(await status.innerText(), new RegExp(state + " · Age " + (second ? second - 36 + " s" : "Unknown")));
      assert.match(await signal.innerText(), /No current signal.*No cue · Silent/s);
      assert.match(await radio.innerText(), /Unavailable/);
    }
    await change(() => seek(15));
    assert.match(await health.innerText(), /Auxiliary · Idle/);
    assert.match(await signal.innerText(), /Recent.*Rising/);
    assert.deepEqual(await tones(), []);
    await page.setViewportSize({width: 640, height: 800});
    await page.evaluate(() => { document.body.dataset.theme = "light"; });
    assert.ok(await panel.evaluate(node => node.scrollWidth <= node.clientWidth));
    await page.setViewportSize({width: 1280, height: 800});
    await page.evaluate(() => { document.body.dataset.theme = "dark"; });
  });

  await t.test("ambiguous address changes stay separate", async () => {
    await change(() => seek(40));
    for (const [index, raw] of [[1, -85], [2, -49]]) {
      const result = await change(() => sample(index));
      assert.equal(result.current.raw, raw);
      assert.match(await radio.innerText(), /Grade Ambiguous.*Unavailable/s);
      assert.equal(await rows(), 4);
    }
    await change(() => sample(0));
    await change(() => read.click());
    assert.match(await status.innerText(), /Address A · 40 s · Stale/);
  });

  for (const [name, view] of [["Signal meter", signal], ["Radio detail", radio]]) {
    await t.test(name + " shares scale, reset, keyboard, volume and silence", async () => {
      await change(() => seek(36));
      const high = await change(() => select(view, "Scale", 15));
      const low = await change(() => select(view, "Scale", -15));
      assert.ok(high.level > low.level);
      assert.equal((await change(() => reset(view).press("]"))).scale, -10);
      assert.equal((await change(() => reset(view).press("["))).scale, -15);
      await change(() => select(view, "Scale", 0));
      await change(() => reset(view).click());
      assert.equal(await rows(), 1);
      await change(() => seek(30));
      assert.equal(await rows(), 30);
      await change(() => reset(view).press("r"));
      assert.equal(await rows(), 1);
      assert.match(await signal.innerText(), /Reset at 30 s/);
      const count = (await tones()).length;
      await change(() => select(view, "Cue volume", 20));
      assert.equal((await tones()).length, count);
      const soft = await change(() => mute(view).click());
      const loud = await change(() => select(view, "Cue volume", 70));
      const higher = await change(() => seek(15));
      const sounds = await tones();
      assert.equal(sounds.length, count + 3);
      for (const [i, frame] of [soft, loud, higher].entries()) {
        assert.equal(sounds[count + i].hz, frame.frequency);
        assert.ok(Math.abs(sounds[count + i].peak - frame.volume / 1000) < 0.001);
      }
      assert.ok(higher.frequency > soft.frequency);
      await change(() => seek(50));
      await change(() => reset(view).press("m"));
      await change(() => seek(12));
      assert.equal((await tones()).length, count + 3);
      assert.match(await signal.innerText(), /Hz · Silent/);
    });
  }

  await t.test("refused changes and cancelled sound leave both views intact", async () => {
    const before = await raw.textContent();
    const count = (await tones()).length;
    reject = true;
    const denied = [() => read.click(), () => sample(2), () => seek(30)];
    for (const view of [signal, radio]) {
      denied.push(() => select(view, "Scale", 10), () => select(view, "Cue volume", 40),
        () => reset(view).click(), () => mute(view).click());
    }
    for (const action of denied) {
      await change(action);
      assert.equal(await raw.textContent(), before);
      assert.ok(await mute(signal).isChecked() && await mute(radio).isChecked());
    }
    reject = false;
    let release;
    hold = new Promise(resolve => { release = resolve; });
    const response = page.waitForResponse(res => res.url().endsWith("/api/work/invoke"));
    await mute(radio).click();
    await status.filter({hasText: /Reading test sample/}).waitFor();
    await mute(radio).press("Escape");
    release();
    await (await response).finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => resolve())));
    assert.match(await status.innerText(), /cancelled/);
    assert.equal(await raw.textContent(), before);
    assert.equal((await tones()).length, count);
    assert.ok(await mute(radio).isChecked());
    await page.evaluate(() => window.workspace.destroy());
    assert.equal(await read.count(), 0);
    assert.deepEqual(errors, []);
  });
});
