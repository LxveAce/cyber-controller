const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged } = require("./fake_dom.cjs");
const listen = require("../src/ui/web/static/listen_panel.js");

const air = { key: "air", title: "Air voice", mode: "AM", start_hz: 121475000,
  low_hz: 118000000, high_hz: 136975000, step_hz: 25000 };
const guard = { key: "guard", title: "Air emergency", mode: "AM", start_hz: 121500000,
  low_hz: 121500000, high_hz: 121500000, step_hz: 0 };
const us = {
  country: "US", available: true,
  presets: [
    { key: "fm", title: "FM broadcast", mode: "WFM", start_hz: 98100000,
      low_hz: 87900000, high_hz: 107900000, step_hz: 200000 },
    air, guard,
    { key: "frs", title: "FRS", mode: "NFM", start_hz: 462562500,
      channels_hz: [462562500, 467562500], step_hz: 0 },
  ],
  label_ranges: [
    { low_hz: 76000000, high_hz: 88000000, title: "TV" },
    { low_hz: 121500000, high_hz: 121550000, title: "Air emergency" },
    { low_hz: 118000000, high_hz: 137000000, title: "Air voice" },
    { low_hz: 137000000, high_hz: 138000000, title: "Weather satellites" },
  ],
};
const jp = {
  country: "JP", available: true,
  presets: [{ ...us.presets[0], start_hz: 82500000, low_hz: 76000000, high_hz: 95000000,
    step_hz: 100000 }, air, guard],
  label_ranges: us.label_ranges.slice(1),
};

test("inclusive overlaps keep preset order, deduplicate titles and respect channel gaps", () => {
  assert.deepEqual(listen.bandLabels(121500000, us), ["Air voice", "Air emergency"]);
  assert.deepEqual(listen.bandLabels(137000000, us), ["Air voice", "Weather satellites"]);
  assert.deepEqual(listen.bandLabels(137000001, us), ["Weather satellites"]);
  assert.deepEqual(listen.bandLabels(462562500, us), ["FRS"]);
  assert.deepEqual(listen.bandLabels(465000000, us), []);
  assert.deepEqual(listen.bandLabels(24000000, us), []);
});

test("restoring a regional preset uses the current plan's step", () => {
  const saved = { country: "US", band: "fm", freq_hz: 90100000, step_hz: 200000 };
  assert.equal(listen.restore(jp, saved).step_hz, 100000);
});

const settle = () => new Promise(resolve => setImmediate(resolve));

async function workspace() {
  const doc = fakeDocument();
  const root = doc.createElement("div");
  const calls = [];
  let audioStarts = 0;
  let saved = JSON.stringify({ acknowledged: true, country: "JP", band: "fm", freq_hz: 82500000 });
  const ui = listen.mount(doc, root, {
    visible: () => true,
    storage: () => ({ getItem: () => saved, setItem: (_, value) => { saved = value; } }),
    audio() { audioStarts++; throw new Error("Unexpected playback"); },
    async fetch(path, options) {
      calls.push([path, options.method || "GET"]);
      if (path.includes("recordings?")) return Response.json({ rows: [] });
      const query = new URLSearchParams(path.split("?")[1]);
      if (query.has("direction")) {
        return Response.json({ freq_hz: Number(query.get("freq_hz")) +
          Number(query.get("direction")) * Number(query.get("step_hz")) });
      }
      return Response.json(query.get("country") === "JP" ? jp : us);
    },
  });
  ui.syncVisibility();
  await settle();
  const [country, frequency] = tagged(root, "input");
  const [preset] = tagged(root, "select");
  async function key(key, target = root) {
    ui.keydown({ key, target, preventDefault() {} });
    await settle();
  }
  return { root, country, frequency, preset, calls, key, audioStarts: () => audioStarts };
}

test("keyboard entry, preset selection and free steps replace the displayed uses", async () => {
  const { root, frequency, preset, key, calls } = await workspace();
  frequency.value = "121.5";
  await key("Enter", frequency);
  assert.match(root.textContent, /Band uses · Air voice · Air emergency/);
  preset.value = "guard";
  preset.fire("change");
  await settle();
  assert.match(root.textContent, /Band uses · Air voice · Air emergency/);
  preset.value = "air";
  preset.fire("change");
  await settle();
  await key("c");
  assert.match(calls.at(-1)[0], /band=air/);
  assert.match(root.textContent, /Band uses · Air voice · Air emergency/);
  preset.value = "";
  preset.fire("change");
  await settle();
  await key("z");
  assert.match(calls.at(-1)[0], /band=&/);
  assert.match(root.textContent, /Free tuning · 121\.475 MHz/);
  assert.doesNotMatch(root.textContent, /Band uses · Air voice · Air emergency/);
  frequency.value = "24";
  await key("Enter", frequency);
  assert.match(root.textContent, /No matching band use/);
  assert.doesNotMatch(root.textContent, /Band uses ·/);
});

test("a changed region restores and refreshes the same frequency without starting audio", async () => {
  const { root, country, preset, calls, key, audioStarts } = await workspace();
  assert.match(root.textContent, /Free tuning · 82\.500 MHz/);
  assert.match(root.textContent, /Band uses · TV/);
  country.value = "JP";
  await key("Enter", country);
  assert.match(root.textContent, /Free tuning · 82\.500 MHz/);
  assert.match(root.textContent, /Band uses · FM broadcast/);
  assert.doesNotMatch(root.textContent, /Band uses · TV/);
  assert.deepEqual(preset.children.map(p => p.value), ["", "fm", "air", "guard"]);
  assert.equal(audioStarts(), 0);
  assert.deepEqual(calls, [
    ["/api/sdr/listen/state", "GET"],
    ["/api/sdr/recordings?cursor=0&limit=25", "GET"],
    ["/api/sdr/listen/state?country=JP", "GET"],
  ]);
  preset.value = "fm";
  preset.fire("change");
  await settle();
  await key("c");
  assert.match(calls.at(-1)[0], /country=JP/);
  assert.match(root.textContent, /FM broadcast · 82\.600 MHz/);
  country.value = "US";
  country.fire("change");
  await settle();
  assert.equal(preset.value, "");
  assert.match(root.textContent, /Free tuning · 82\.600 MHz/);
  assert.match(root.textContent, /Band uses · TV/);
  assert.equal(audioStarts(), 0);
});
