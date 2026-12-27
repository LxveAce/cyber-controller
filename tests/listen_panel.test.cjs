const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const listen = require("../src/ui/web/static/listen_panel.js");

const plan = {
  available: true, country: "US", presets: [
    { key: "fm", title: "FM", mode: "WFM", low_hz: 87900000, high_hz: 107900000, start_hz: 98100000, step_hz: 200000 },
    { key: "frs", title: "FRS", mode: "NFM", channels_hz: [462562500, 462587500], step_hz: 0 },
  ],
};
const settle = () => new Promise(resolve => setImmediate(resolve));

function panel(start = () => ({ id: "job" }), reply = () => null) {
  const doc = fakeDocument();
  const root = doc.createElement("div");
  const calls = [], samples = [], timers = new Map();
  let saved;
  const audio = {
    state: "running", currentTime: 0, close() { this.state = "closed"; },
    createGain: () => ({ gain: {}, connect() {}, disconnect() {} }),
    createBuffer(channels, length, rate) {
      assert.deepEqual([channels, rate], [1, 24000]);
      const data = new Float32Array(length);
      samples.push(data);
      return { duration: length / rate, getChannelData: () => data };
    },
    createBufferSource: () => ({ connect() {}, start() {} }),
  };
  const ui = listen.mount(doc, root, {
    visible: () => true, csrf: () => "csrf", confirm: () => false, audio: () => audio,
    storage: () => ({ getItem: () => saved, setItem: (_, value) => { saved = value; } }),
    setTimeout(fn, delay) { timers.set(fn, delay); return fn; },
    clearTimeout: fn => timers.delete(fn),
    async fetch(url, options) {
      calls.push([url, options]);
      const override = reply(url);
      if (override) return override;
      if (url.includes("/pcm?")) return new Response(Uint8Array.of(0, 128, 0, 64), {
        headers: { "X-Level": "0.75", "X-Gate": "1", "X-Next-Cursor": "48" },
      });
      if (url.endsWith("/state")) return Response.json(plan);
      if (url.includes("receivers=")) return Response.json({ rows: [{ id: "rtlsdr:test", index: 0 }] });
      if (url.includes("recordings?")) return Response.json({
        rows: [{ name: "<em>audio</em>.wav", seconds: 65, bytes: 2048 }],
      });
      if (url.endsWith("/listen")) return Response.json(await start());
      if (url.endsWith("/record")) return Response.json({ ok: true, record: "take" });
      if (url.includes("direction=")) return Response.json({ freq_hz: 98300000 });
      return Response.json({ ok: true });
    },
  });
  ui.syncVisibility();
  return { ui, root, calls, audio, timers, samples };
}

test("direct MHz entry, remembered presets and channel labels", () => {
  assert.equal(listen.direct("462,5625", plan).band, "frs");
  assert.equal(listen.direct("225", plan).mode, "am");
  assert.throws(() => listen.direct("1766.01", plan));
  assert.throws(() => listen.direct("1e2", plan));
  assert.equal(listen.restore(plan, { band: "fm", freq_hz: 225000000 }).band, "");
  assert.equal(listen.channel(118008333, null, 8333), "Channel 118.010");
  assert.equal(listen.channel(156800000, { key: "marine" }), "Channel 16");
});

test("notice, meter, PCM cursor, recording controls and local files", async () => {
  const { ui, root, calls, audio, timers, samples } = panel();
  await settle();
  assert.equal(calls.length, 1);
  button(root, "I understand · Listen").click();
  await settle();
  assert.equal(tagged(root, "meter")[0].value, 75);
  assert.match(root.textContent, /Gate open/);
  assert.deepEqual([...samples[0]], [-1, 0.5]);
  const next = [...timers].find(([, delay]) => delay <= 250)[0];
  timers.delete(next);
  await next();
  assert.ok(calls.at(-1)[0].endsWith("/pcm?cursor=48"));
  assert.match(root.textContent, /<em>audio<\/em>\.wav1:052 KiB/);
  assert.equal(tagged(root, "em").length, 0);
  button(root, "Delete").click();
  await settle();
  assert.ok(!calls.some(([, opts]) => opts.method === "DELETE"));
  button(root, "Record").click();
  await settle();
  assert.equal(calls.at(-1)[1].headers["X-CSRF-Token"], "csrf");
  assert.deepEqual(JSON.parse(calls.at(-1)[1].body), { on: true, acknowledged: true });
  assert.ok(button(root, "+ Step").disabled);
  button(root, "Stop").click();
  await settle();
  assert.equal(audio.state, "closed");
  assert.equal(timers.size, 0);
  button(root, "+ Step").click();
  await settle();
  assert.match(root.textContent, /98\.300 MHz/);
  ui.close();
});

test("Record off names the take and Tune names the idle state", async () => {
  const { ui, root, calls, timers } = panel();
  await settle();
  button(root, "I understand · Listen").click();
  await settle();
  button(root, "+ Step").click();
  await settle();
  const body = path => JSON.parse(calls.findLast(([url]) => url.endsWith(path))[1].body);
  assert.equal(body("/tune").record, null);
  const next = [...timers].find(([, delay]) => delay <= 250)[0];
  await next();
  button(root, "Record").click();
  await settle();
  button(root, "Stop recording").click();
  await settle();
  assert.deepEqual(body("/record"), { on: false, record: "take" });
  ui.close();
});

test("A pending Stop follows release and the final file without starting playback", async () => {
  let stopping = false, released = false;
  const { root, ui, timers, audio, calls } = panel(undefined, url => {
    if (url.endsWith("/stop")) {
      stopping = true;
      return Response.json({ progress: "Receiver asked to stop." }, { status: 202 });
    }
    if (stopping && url.includes("state?id=")) {
      return Response.json({ released, finishing: !released, progress: "Receiver asked to stop.",
        file: released ? { says: "Saved last.wav" } : null });
    }
  });
  await settle();
  button(root, "I understand · Listen").click();
  await settle();
  button(root, "Stop").click();
  await settle();
  assert.match(root.textContent, /asked to stop/);
  assert.equal(audio.state, "closed");
  assert.ok(button(root, "Stop").disabled);
  released = true;
  const poll = [...timers].find(([, ms]) => ms === 2000)[0];
  await poll();
  assert.match(root.textContent, /Saved last.wav/);
  assert.equal(calls.filter(([url]) => url.endsWith("/listen")).length, 1);
  assert.ok(!button(root, "Play").disabled);
  ui.close();
});

test("leaving during startup releases the late receiver without playing it", async () => {
  let finish;
  const { ui, root, calls, timers, samples } = panel(() => new Promise(resolve => { finish = resolve; }));
  await settle();
  button(root, "I understand · Listen").click();
  await settle();
  ui.close();
  finish({ id: "late" });
  await settle();
  assert.equal(calls.at(-1)[0], "/api/sdr/listen/late/stop");
  assert.equal(timers.size, 0);
  assert.equal(samples.length, 0);
});
