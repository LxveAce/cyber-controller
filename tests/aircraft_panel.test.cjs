const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const { drawRoute, mount } = require("../src/ui/web/static/aircraft_panel.js");

function panelRoot() {
  const doc = fakeDocument();
  doc.createElementNS = (_, tag) => doc.createElement(tag);
  return doc.createElement("div");
}

test("north-up track wraps across the date line and never joins a reception gap", () => {
  const root = panelRoot();
  drawRoute(root, [
    { lat: 0, lon: 179.99 }, { lat: 0.01, lon: 179.99 },
    { lat: 0, lon: -179.99, gap_before: true }, { lat: 0.01, lon: -179.99 },
  ], null);
  const lines = tagged(root, "line");
  assert.equal(lines.length, 2);
  assert.ok(+lines[0].getAttribute("y2") < +lines[0].getAttribute("y1"));
  assert.ok(+lines[1].getAttribute("x1") > +lines[0].getAttribute("x1"));
  assert.equal(tagged(root, "circle")[0].getAttribute("r"), "68");
  assert.equal(tagged(root, "text")[0].getAttribute("y"), "17");
  assert.match(root.textContent, /2 km/);
  assert.match(root.textContent, /no receiver fix/i);
  drawRoute(root, [], null);
  assert.equal(tagged(root, "svg").length, 0);
  assert.match(root.textContent, /no positions/i);
});

async function selectedAircraft() {
  const root = panelRoot();
  const downloads = [];
  let visible = true, next;
  const plane = {
    icao: "ABC123", callsign: "<flight>", distance_km: 2, gs_kt: 0,
    airspeed_kt: null, placements: null,
  };
  const other = { icao: "DEF456", distance_km: 4 };
  const replies = {
    state: { viewer: true, capture: {} },
    list: { rows: [plane, other], next_cursor: 4, dropped: 0 },
    ABC123: plane, "ABC123/route": { rows: [], positions: 0 },
  };
  const panel = mount(root, {
    location: { assign: url => downloads.push(url) },
    visible: () => visible,
    fetch: async url => ({
      ok: true, json: () => replies[url.split("?")[0].slice("/api/aircraft/".length)],
    }),
    setTimeout: fn => { next = fn; return 1; },
    clearTimeout: () => { next = null; },
  });
  await panel.syncVisibility();
  button(root, "ABC123").click();
  await new Promise(resolve => setImmediate(resolve));
  return {
    root, replies, other, downloads, refresh: () => next(),
    hide() { visible = false; panel.syncVisibility(); },
    get pending() { return next; },
  };
}

test("capture downloads keep the name in one path segment", async () => {
  const { root, replies, downloads } = await selectedAircraft();
  replies.captures = {
    rows: [{ stem: "flight/a?#", types: ["track", "avr"], bytes: 10 }], total: 1,
  };
  button(root, "Captures").click();
  await new Promise(resolve => setImmediate(resolve));
  for (const label of ["Track CSV", "Frames AVR", "GeoJSON"]) button(root, label).click();
  assert.deepEqual(downloads, [
    "/api/aircraft/captures/flight%2Fa%3F%23/track",
    "/api/aircraft/captures/flight%2Fa%3F%23/avr",
    "/api/aircraft/captures/flight%2Fa%3F%23/geojson",
  ]);
});

test("airspeed and total positions distinguish missing values, zero and retained points", async () => {
  const { root, replies, refresh } = await selectedAircraft();
  function reading(label) {
    return tagged(root, "dt").find(dt => dt.textContent === label).parentNode.children[1].textContent;
  }
  assert.equal(reading("Airspeed"), "Unknown");
  assert.equal(reading("Total positions"), "Unknown");
  replies.ABC123 = { ...replies.ABC123, airspeed_kt: 0, placements: 0 };
  await refresh();
  assert.equal(reading("Airspeed"), "0 kt");
  assert.equal(reading("Total positions"), "0");
  replies.ABC123 = { ...replies.ABC123, airspeed_kt: 156, placements: 2345 };
  replies["ABC123/route"].positions = 2000;
  await refresh();
  assert.equal(reading("Airspeed"), "156 kt");
  assert.equal(reading("Total positions"), "2345");
  assert.equal(reading("Retained positions"), "2000");
});

test("selection follows the ICAO through reordering and polling stops when hidden", async () => {
  const panel = await selectedAircraft();
  const { root, replies, other, refresh } = panel;
  replies.list = { rows: [{ ...other, distance_km: 1 }], next_cursor: 5, dropped: 0 };
  await refresh();
  assert.equal(tagged(root, "tbody")[0].children[0].children[0].textContent, "DEF456");
  assert.equal(button(root, "ABC123").getAttribute("aria-pressed"), "true");
  assert.match(root.textContent, /0 kt/);
  assert.match(root.textContent, /<flight>/);
  assert.equal(tagged(root, "flight").length, 0);
  button(root, "Show route").click();
  assert.match(root.textContent, /no positions/i);
  panel.hide();
  assert.equal(panel.pending, null);
});
