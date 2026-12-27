"use strict";
const assert = require("node:assert/strict");
const test = require("node:test");
const {fakeDocument} = require("../fake_dom.cjs");
const routes = require("../../src/ui/web/workspace/kit/routes.js");
const catalog = require("../../src/ui/web/workspace/kit/routes.json");
const assets = "/api/work/maps/assets/";

test("places.load reports a failed map script to every caller and permits a retry", async () => {
  const doc = fakeDocument();
  doc.scripts = [];
  doc.querySelector = () => null;
  doc.getElementById = () => doc.createElement("div");
  doc.addEventListener = () => {};
  const attempts = [];
  let failed = "place-gl.js";
  doc.head = {append(node) {
    attempts.push(node.src);
    queueMicrotask(() => node.src.endsWith(failed) ? node.onerror() : node.onload());
  }};
  let places;
  doc.defaultView = new EventTarget();
  doc.body = {dataset: {}};
  const win = {CCTheme: require("../../src/ui/web/workspace/kit/theme.js"),
    document: doc, location: {}, WorkspaceFrame: {mount(_, {initial}) {
    places = initial.places;
    throw new Error("captured");
  }}};
  await assert.rejects(routes.boot(win, {route: {stage: "analyze", slug: "map"},
    capabilities: {}}, catalog), /captured/);
  await Promise.all([1, 2].map(() => assert.rejects(places.load(), /Map asset/)));
  failed = "wire-place-view.js";
  await assert.rejects(places.load(), /Map asset/);
  failed = "none";
  await places.load();
  assert.equal(attempts.filter(s => s === assets + "place-gl.js").length, 2);
  assert.equal(attempts.filter(s => s.endsWith("wire-place-view.js")).length, 2);
});

const adapter = require("../../src/ui/web/static/maps/place-gl.js");
const fallback = require("../../src/ui/web/static/maps/place-fallback.js");
const streets = require("../../src/ui/web/static/maps/streets.json");

function host(failure) {
  const protocols = new Map(), maps = [], events = [], picked = [], errors = [];
  const places = {assets, libre: async () => ({
    setWorkerUrl(url) { events.push(url); },
    addProtocol(k, fn) { protocols.set(k, fn); },
    removeProtocol(k) { protocols.delete(k); },
    Map: class {
      constructor(options) {
        events.push("map");
        if (failure) throw Error("WebGL unavailable");
        this.options = options;
        this.handlers = {};
        maps.push(this);
      }
      on(key, fn) { this.handlers[key] = fn; }
      getSource() { return this.source; }
      remove() { this.removed = true; }
      setPaintProperty() {}
      setStyle(style) { this.options.style = style; }
      jumpTo() {}
      resize() {}
      queryRenderedFeatures() { return this.hits || []; }
    }
  })};
  const container = {clientWidth: 512, clientHeight: 512, ownerDocument: {defaultView: {
    location: {origin: "https://app.invalid"},
    getComputedStyle: () => ({getPropertyValue: name => name.includes("width") ||
      name.includes("gap") || name.includes("size") ? "4px" : "#10151B"})
  }}};
  const create = () => adapter.create(container, {places, planView: fallback.planView,
    onSelect: x => picked.push(x), onFailure: x => errors.push(x),
    readStyle: async () => structuredClone(streets)});
  return {create, protocols, events, maps, errors, picked};
}
const row = i => ({id: "r" + i, lon: i % 2 ? 25 : -25, lat: 1, kind: i % 2 ? "gps" : "mesh",
  role: "receiver", observedUtcMs: i});
const view = {context: "revealed", revision: "a", layers: {density: true}};

test("the pinned worker groups all 100,000 raw points and returns exact pages", async t => {
  global.self = global.window = global;
  const lib = await import("../../src/ui/web/static/maps/libre/maplibre-gl.mjs");
  const Worker = (await import("../../src/ui/web/static/maps/libre/maplibre-gl-worker.mjs")).default;
  const worker = new Worker(new EventTarget());
  t.after(() => {
    worker.actor.invoker._channel.port1.close();
    worker.actor.remove();
  });
  const h = host(), gl = await h.create();
  t.after(gl.destroy);
  const rows = Array.from({length: 100000}, (_, i) => row(i));
  await gl.show({...view, rows: [...rows, {...row(1), state: "withheld"}, {...row(2), role: "aggregate"}]});
  const map = h.maps[0], {sources, layers} = map.options.style;
  const target = {fire(e) { throw e.error; }, setGlobalState() { throw Error("accepted"); }};
  assert.throws(() => lib.Style.prototype._load.call(target, map.options.style, {validate: true}),
    /accepted/);
  assert.equal(sources.points.cluster, true);
  assert.ok(!sources.density.cluster);
  assert.equal(layers.find(l => l.type === "heatmap").source, "density");
  assert.deepEqual(sources.density.data.features.map(f => f.properties.id), rows.map(r => r.id));
  const work = worker._getWorkerSource(1, "geojson", "points");
  map.source = new lib.GeoJSONSource("points", sources.points, {getActor: () => ({
    sendAsync: ({data}) => work.getClusterLeaves(data)
  })});
  await work.loadData({...map.source.workerOptions, data: sources.points.data});
  const clusters = work._geoJSONIndex.getTile(2, 1, 1).features.concat(
    work._geoJSONIndex.getTile(2, 2, 1).features);
  const found = new Set();
  for (const {tags} of clusters) {
    assert.equal(tags.point_count, 50000);
    for (let offset = 0; offset < tags.point_count; offset += 200) {
      const page = await gl.leaves({id: tags.cluster_id, revision: "a"}, offset);
      assert.equal(page.length, 200);
      for (const key of page) found.add(key);
    }
  }
  assert.deepEqual(found, new Set(rows.map(r => r.id)));
  await gl.show({...view, revision: "b", rows, index: {revision: "b", count: rows.length,
    overflow: true, level: 0, cells: [{id: "one", x: 0, y: 0, count: rows.length}]}});
  assert.equal(map.options.style.sources.points.data.features.length, 1);
  assert.equal(map.options.style.sources.density.data.features.length, 100000);
  await assert.rejects(gl.leaves({id: 1, revision: "a"}, 0));
});

test("worker precedes construction, document tile leases and failures stay isolated", async () => {
  const h = host(), a = await h.create(), b = await h.create();
  const data = new ArrayBuffer(10);
  const frame = { ...view, rows: [row(1)], base: {type: "raster", load: async () => data} };
  await a.show(frame);
  const names = Buffer.from("AὌ");
  const tile = Uint8Array.of(26, 8, 34, 6, 10, 4, ...names);
  const report = await b.show({...frame, base: {type: "vector", load: async () => tile.buffer}});
  const [map, second] = h.maps;
  assert.equal(h.events[0], assets + "libre/maplibre-gl-worker.mjs");
  assert.ok(h.events.indexOf("map") > 0);
  assert.equal(h.protocols.size, 2);
  const [key, read] = [...h.protocols][0];
  const [vector, load] = [...h.protocols][1];
  await load({url: vector + "://selected/0/0/0"}, new AbortController());
  assert.equal(report.omittedLabels, 1);
  assert.deepEqual([...tile.slice(-4)], [32,32,32,32]);
  const url = key + "://selected/0/0/0";
  assert.equal((await read({url}, new AbortController())).data, data);
  await assert.rejects(read({url: key + "://selected/1/2/0"}, new AbortController()));
  assert.throws(() => map.options.transformRequest("https://outside.invalid/tile"));
  assert.throws(() => second.options.transformRequest(url));
  const font = second.options.style.glyphs.replace("{fontstack}", "noto-sans-regular");
  assert.ok(second.options.transformRequest(font.replace("{range}", "0-255")));
  assert.throws(() => second.options.transformRequest(font.replace("{range}", "7936-8191")));
  map.handlers.webglcontextlost();
  assert.equal(h.errors.length, 1);
  a.destroy();
  assert.equal(h.protocols.size, 1);
  await assert.rejects(read({url}, new AbortController()));
  b.destroy();
  assert.equal(h.protocols.size, 0);
  assert.ok(h.maps.every(m => m.removed));
  const broken = host(true);
  const fail = await broken.create();
  await assert.rejects(fail.show(frame));
  assert.equal(broken.protocols.size, 0);
});

test("wrap, gaps, uncertainty, selection and unknown coverage survive projection", async () => {
  const h = host(), gl = await h.create();
  const rows = [{...row(1), lon: 179, accuracyM: 10}, {...row(2), lon: -179}];
  await gl.show({...view, rows, bbox: [-5, 175, 5, -175], line: [{samples: [
    ...rows, {state: "unplaced"}, ...rows]}], grid: [{unknown: true}, {samples: 0}]});
  const map = h.maps[0], style = map.options.style;
  const shapes = style.sources.shapes.data.features;
  assert.equal(shapes.filter(f => f.properties.layer === "grid").length, 0);
  assert.equal(shapes.filter(f => f.properties.layer === "uncertainty").length, 1);
  const legs = shapes.filter(f => f.properties.layer === "line");
  assert.equal(legs.length, 2);
  assert.deepEqual(legs[0].geometry.coordinates.map(p => p[0]), [179,181]);
  map.hits = [{properties: {cluster_id: 1, point_count: 2}, layer: {id: "markers"}}];
  map.handlers.click({point: {}});
  assert.deepEqual(h.picked, [{layer: "cluster", id: 1, count: 2, revision: "a"}]);
  await gl.show({context: "masked", rows, base: {type: "vector"}});
  assert.equal(map.options.style.sources.points.data.features.length, 0);
  assert.ok(!map.options.style.sources.pack);
  gl.destroy();
});
