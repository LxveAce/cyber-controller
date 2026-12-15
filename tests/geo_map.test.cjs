const test = require("node:test");
const assert = require("node:assert/strict");
const { fakeDocument, tagged, button } = require("./fake_dom.cjs");
const raster = require("../src/ui/web/static/map_raster.js");
const outline = require("../src/ui/web/static/map_outline.js");
const geo = require("../src/ui/web/static/geo_map.js");

test("a known tile corner matches the latitude-first Mercator projection", () => {
  const plan = raster.planView({ bbox: [-90, -180, 90, 180], viewport: { width: 720, height: 480 }, zoom: 2 });
  const tile = plan.tiles.find(t => t.x === 1 && t.y === 1);
  const [x, y] = geo.projection(raster, plan).xy(66.51326044311186, -90);
  assert.ok(Math.abs(x - tile.px.left) < 0.01);
  assert.ok(Math.abs(y - tile.px.top) < 0.01);
  assert.ok(Math.abs(x - 240) < 0.01);
  assert.ok(Math.abs(y - 120) < 0.01);
});

test("partial cache keeps the outline, track and selectable text rows", async t => {
  const doc = fakeDocument();
  doc.createElementNS = (ns, tag) => doc.createElement(tag);
  const root = doc.createElement("div");
  const point = { lat: 10, lon: 20, kind: "wifi", label: "<img src=x>", count: 2 };
  const land = { features: [{ geometry: { type: "Polygon", coordinates: [[[20, 10], [21, 11]]] } }] };
  let selected, loads = 0;
  const requests = [];
  global.window = {
    CCMapRaster: raster, CCMapOutline: outline,
    CCMapRasterLoader: { createLoader: () => ({ viewerLoad: async () => loads++ ? null : "data:image/png;base64,AA==" }) },
    fetch: async url => {
      requests.push(url);
      if (url === "/api/maps/world-outline") return Response.json(land);
      if (url.startsWith("/api/geo/points?")) return Response.json({ points: [point], merged: 1, bounds: [10, 20, 10, 20] });
      if (url.startsWith("/api/geo/tracks?")) {
        return Response.json({ tracks: [{ points: [point, { lat: 11, lon: 21 }], session: "a", total: 2 }] });
      }
      throw new Error(url);
    }
  };
  t.after(() => { delete global.window; });
  const map = geo.mount(root, { kinds: ["wifi"], session: "a", onSelect: p => { selected = p; } });
  await map.refresh();
  await new Promise(resolve => setImmediate(resolve));
  assert.ok(requests.some(url => url.startsWith("/api/geo/points?session=a&kinds=wifi&bbox=")));
  assert.equal(tagged(root, "path").length, 2);
  assert.equal(tagged(root, "img").length, 1);
  assert.match(tagged(root, "img")[0].src, /^data:image/);
  assert.ok(!tagged(root, "svg")[0].textContent.includes(point.label));
  button(root, point.label).click();
  assert.deepEqual(selected, point);
  const pending = map.refresh();
  map.destroy();
  await pending;
  assert.equal(root.children.length, 0);
});

test("finder trail follows the last fix and updates independently of session markers", async t => {
  const doc = fakeDocument();
  doc.createElementNS = (ns, tag) => doc.createElement(tag);
  const root = doc.createElement("div");
  const requests = [];
  global.window = {
    CCMapRaster: raster, CCMapOutline: outline,
    CCMapRasterLoader: { createLoader: () => ({ viewerLoad: async () => null }) },
    fetch: async url => {
      requests.push(url);
      if (url === "/api/maps/world-outline") return Response.json({ features: [] });
      if (url.startsWith("/api/geo/tracks?")) return Response.json({ tracks: [] });
      if (url.startsWith("/api/geo/layers?")) return Response.json({ sessions: [] });
      if (url.includes("kinds=alert&")) {
        return Response.json({ points: [{ kind: "alert", lat: 10, lon: 20, count: 1 }], merged: 0 });
      }
      throw new Error(url);
    }
  };
  const map = geo.mount(root, { kinds: ["alerts"], follow: true });
  t.after(() => { map.destroy(); delete global.window; });
  const last = { lat: 10, lon: 20, level: 6 };
  map.setTrail([{ lat: 10.001, lon: 20, level: 0 }, { lat: NaN, lon: 0, level: 2 }, last]);
  await map.refresh();
  const trail = tagged(root, "g").find(node => node.getAttribute("class") === "geo-trail");
  const [weak, strong] = tagged(trail, "circle");
  assert.equal(tagged(trail, "circle").length, 2);
  assert.ok(Number(weak.getAttribute("r")) < Number(strong.getAttribute("r")));
  assert.ok(Math.abs(Number(strong.getAttribute("cx")) - 360) < 0.01);
  assert.ok(Math.abs(Number(strong.getAttribute("cy")) - 240) < 0.01);
  assert.match(tagged(trail, "path")[0].getAttribute("d"), /^M.*L/);
  const count = requests.length;
  map.setTrail([last]);
  assert.equal(tagged(trail, "circle").length, 1);
  map.clearTrail();
  assert.equal(trail.children.length, 0);
  assert.equal(requests.length, count);
  await map.refresh();
  assert.equal(tagged(root, "circle").length, 1);
});
