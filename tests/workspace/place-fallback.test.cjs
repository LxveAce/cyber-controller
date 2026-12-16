"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const tokens = require("../../src/ui/web/workspace/kit/tokens.json");
const raster = require("../../src/ui/web/static/map_raster.js");
const fallback = require("../../src/ui/web/static/maps/place-fallback.js");
const source = fs.readFileSync(require.resolve("../../src/ui/web/static/maps/place-fallback.js"), "utf8");
const outline = require("node:path").resolve(__dirname, "../../src/config/maps/world_110m.geojson");
const world = JSON.parse(fs.readFileSync(outline, "utf8"));
const revealed = {context: "revealed", revision: "one", zoom: 0};
const near = (a, b) => assert.ok(Math.abs(a - b) < 0.01, a + " != " + b);
const point = (id, lon, lat, observedUtcMs) => ({id, lon, lat, observedUtcMs, kind: "gps"});
const line = (id, coordinates) => ({id, geometry: {type: "LineString", coordinates}});
const vector = {lines: [[[0, 0], [128, 128], [256, 128]]], polygons: [], labels: []};

function standalone() {
  const requests = [];
  const scope = {AbortController, setTimeout, clearTimeout, Blob, ArrayBuffer, Uint8Array,
    fetch(...args) { requests.push(args); throw new Error("Unexpected request"); }};
  vm.runInNewContext(source, scope);
  assert.equal(scope.CCMapRaster, undefined);
  assert.equal(scope.maplibregl, undefined);
  return {api: scope.CCPlaceFallback, requests};
}

function surface(api = fallback, theme = "dark", width = 256, height = 256) {
  const events = new Map(), calls = [], picks = [], reports = [], closed = [];
  const vars = {...tokens.type, ...tokens.spacing, ...tokens.themes[theme]};
  const status = {};
  const ctx = {
    measureText: text => ({width: text.length * 6}),
    isPointInStroke(x, y) {
      const path = calls.slice(calls.findLastIndex(c => c.op === "beginPath") + 1);
      return path.some(({args: [a, b], op}, i) => {
        if (op !== "lineTo") return false;
        const [u, v] = path[i - 1].args;
        const dx = a - u, dy = b - v;
        const t = Math.max(0, Math.min(1, ((x - u) * dx + (y - v) * dy) / (dx * dx + dy * dy)));
        return Math.hypot(u + dx * t - x, v + dy * t - y) <= this.lineWidth / 2;
      });
    },
    isPointInPath(x, y, rule) {
      assert.equal(rule, "evenodd");
      const path = calls.slice(calls.findLastIndex(c => c.op === "beginPath") + 1);
      let inside = false;
      path.forEach(({op, args: [a, b]}, i) => {
        if (op !== "lineTo") return;
        const [u, v] = path[i - 1].args;
        if ((b > y) !== (v > y) && x < (u - a) * (y - b) / (v - b) + a) inside = !inside;
      });
      return inside;
    }
  };
  for (const op of ["save", "restore", "clearRect", "fillRect", "strokeRect", "beginPath",
    "rect", "clip", "moveTo", "lineTo", "closePath", "stroke", "fill", "fillText",
    "arc", "drawImage", "setLineDash"]) {
    ctx[op] = (...args) => calls.push({op, args, ink: ctx.strokeStyle, alpha: ctx.globalAlpha});
  }
  const canvas = {width, height, tabIndex: -1,
    getContext(name) { assert.equal(name, "2d"); return ctx; },
    ownerDocument: {defaultView: {getComputedStyle: () => ({
      getPropertyValue: name => vars[name.slice(5)]})}},
    getBoundingClientRect: () => ({left: 20, top: 10, width: width / 2, height: height / 2}),
    addEventListener: (key, fn) => events.set(key, fn),
    removeEventListener(key, fn) { assert.equal(events.get(key), fn); events.delete(key); }};
  const map = api.create(canvas, {status, onSelect: target => picks.push(target),
    onStatus: report => reports.push(report),
    decode: async blob => ({width: 256, height: 256, type: blob.type, close: () => closed.push(blob)})});
  return {map, events, picks, canvas, calls, reports, status, closed,
    ops: op => calls.filter(c => c.op === op).map(c => c.args),
    key: key => events.get("keydown")({key, preventDefault() {}})};
}

function header() {
  const bytes = new Uint8Array(24);
  bytes.set([137, 80, 78, 71, 13, 10, 26, 10, 0, 0, 0, 13, 73, 72, 68, 82]);
  bytes[18] = bytes[22] = 1;
  return bytes;
}

test("standalone Mercator matches region tiles, corners and ground resolution", () => {
  const {api} = standalone();
  const bbox = [37.1, -123, 38, -122], viewport = {width: 720, height: 420}, zoom = 9;
  const ref = raster.planView({bbox, viewport, zoom});
  const plan = api.planView({bbox, zoom, ...viewport});
  assert.equal(plan.count, ref.tiles.length);
  for (const [i, {px, x, y}] of ref.tiles.entries()) {
    const tile = plan.tiles[i];
    assert.deepEqual([tile.x, tile.y], [x, y]);
    for (const k of ["left", "top", "size"]) near(tile.copies[0][k], px[k]);
  }
  const [x, y] = plan.project([-123, 38]);
  near(x, ref.area.left);
  near(y, ref.area.top);
  const mercatorY = lat => Math.asinh(Math.tan(lat * Math.PI / 180));
  const center = Math.atan(Math.sinh((mercatorY(37.1) + mercatorY(38)) / 2));
  near(plan.metersPerPixel * 512 * 2 ** plan.glZoom, Math.cos(center) * raster.WORLD_PX);
  assert.throws(() => api.planView({...viewport, bbox: [0, 1, 0, 2]}));
});

test("no GL, cache viewer or traffic needed for clipped vector roads, water, buildings and labels", async () => {
  const {api, requests} = standalone();
  const s = surface(api, "light");
  const exterior = [[1, 1], [90, 1], [90, 90], [1, 1]];
  const holes = [[[5, 3], [8, 3], [8, 4], [5, 3]]];
  const canvas = {...vector, polygons: ["water", "buildings"].map(layer => ({layer, exterior, holes})),
    labels: ["Town", "東京", "Too long for this cell"].map((text, i) => ({text, x: 32 + i * 64, y: 32}))};
  const result = await s.map.show({...revealed, base: {type: "vector", credits: ["Local attribution"],
    load: async () => ({canvas, losses: {thinned_labels: 3, unsupported_features: 4}})}});
  assert.equal(result.omittedLabels, 5);
  assert.equal(result.unsupportedFeatures, 4);
  assert.deepEqual(s.ops("fillText"), [["Town", 32, 32]]);
  assert.deepEqual(s.ops("fill"), [["evenodd"], ["evenodd"]]);
  assert.equal(s.ops("closePath").length, 4);
  assert.ok(s.ops("lineTo").some(([x, y]) => x === 256 && y === 128));
  assert.ok(s.calls.some(c => c.op === "stroke" && c.ink === tokens.themes.light.secondary));
  assert.match(s.status.textContent, /Canvas 2D \(reduced\).*5 labels omitted.*Local attribution/);
  assert.equal(s.ops("drawImage").length, 0);
  assert.deepEqual(requests, []);
});

test("raster addresses TMS once, draws at XYZ, distinguishes three gaps over Natural Earth", async () => {
  const s = surface();
  const reads = [];
  const result = await s.map.show({...revealed, zoom: 1, outline: world,
    base: {type: "raster", scheme: "tms", credits: ["Pack"], load(key) {
      reads.push(key);
      return [header().buffer, null, {status: "unsupported"}, "https://invalid/"][reads.length - 1];
    }}});
  assert.deepEqual(reads.map(k => [k.x, k.y]), [[0, 1], [0, 0], [1, 1], [1, 0]]);
  const [[image, ...dest]] = s.ops("drawImage");
  assert.equal(image.type, "image/png");
  assert.deepEqual(dest, [0, 0, 128, 128]);
  assert.deepEqual([result.missing, result.unreadable, result.unsupported], [1, 1, 1]);
  assert.equal(s.ops("strokeRect").length, 3);
  assert.ok(s.ops("closePath").length > 100);
  assert.match(s.status.textContent, /gaps show Natural Earth.*Pack.*Natural Earth 1:110m/);
  s.map.destroy();
  assert.equal(s.closed.length, 1);
});

test("invalid pixels, oversized data and excessive tile ranges never reach decoding", async () => {
  const s = surface();
  let calls = 0;
  const base = {type: "raster", load() {
    calls++;
    const bytes = header();
    bytes[18] = 2;
    return calls === 1 ? bytes : new Uint8Array(1048577);
  }};
  assert.equal((await s.map.show({...revealed, zoom: 1, base})).unreadable, 4);
  assert.equal((await s.map.show({...revealed, zoom: 19, base})).unsupported, 2 ** 38);
  assert.equal(calls, 4);
  assert.equal(s.ops("drawImage").length, 0);
});

test("server cells preserve counts and revision-local membership for density, picks and keyboard", async () => {
  const s = surface();
  const members = new Map([["left", ["a", "b"]], ["right", ["c"]]]);
  const index = {revision: "one", count: 3, level: 2, cells: [
    {x: 1, y: 1, id: "left", count: 2, time: [0, 10]}, {x: 2, y: 1, id: "right", count: 1}]};
  const result = await s.map.show({...revealed, index, layers: {density: true}, selected: "left"});
  assert.deepEqual([result.candidates, result.symbols, result.densityMax], [3, 2, 2]);
  assert.ok(s.calls.some(c => c.op === "fillRect" && c.alpha === .5 && c.args[0] === 128));
  assert.deepEqual(s.ops("fillText").map(a => a[0]), ["2", "1"]);
  assert.equal(s.map.hitTest(65, 65).layer, "density");
  const hit = s.map.hitTest(96, 96);
  assert.deepEqual(hit, {id: "left", layer: "cell", count: 2, revision: "one"});
  assert.equal(members.get(hit.id).length, hit.count);
  s.key("ArrowRight");
  s.key("Home");
  s.events.get("click")({clientX: 100, clientY: 58});
  assert.deepEqual(s.picks.map(p => p.id), ["right", "left", "right"]);
  s.map.select("left");
  assert.equal(s.picks.length, 3);
  assert.equal(s.reports.at(-1).selected, "left");
  assert.throws(() => s.map.show({...revealed, index, revision: "other"}), /Refresh/);
  assert.equal(s.map.hitTest(96, 96), null);
  s.map.destroy();
  assert.equal(s.events.size, 0);
  assert.equal(s.canvas.tabIndex, -1);
});

test("time window, cursor, hidden layers, unknown fixes and uncertainty use the same pick set", async () => {
  const s = surface();
  const rows = [{...point("seen", 0, 0, 10), accuracyM: raster.WORLD_PX / 8},
    point("old", -90, 0, 9), point("future", 60, 0, 16), point("end", 90, 0, 20),
    point("undated", 120, 0), {...point("hidden", 150, 0, 10), kind: "mesh"},
    point("pole", 0, 87, 10), {state: "withheld"}, {state: "missing"}];
  const view = {...revealed, rows, layers: {mesh: false}, time: {start: 10, end: 20, cursor: 15}};
  const result = await s.map.show(view);
  assert.deepEqual([result.symbols, result.unplaced, result.withheld, result.clipped], [1, 1, 1, 1]);
  assert.equal(s.map.hitTest(128, 128).id, "seen");
  assert.equal(s.map.hitTest(160, 128).layer, "uncertainty");
  assert.equal(s.map.hitTest(64, 128), null);
  s.key("Enter");
  assert.equal(s.picks[0].layer, "observation");
  const later = await s.map.show({...view, time: {start: 10, end: 20, undated: true}});
  assert.equal(later.symbols, 3);
  assert.equal(s.map.hitTest(192, 128), null);
});

test("a selected table member highlights its cell without becoming another count", async () => {
  const s = surface();
  const rows = [point("member", -45, 40)];
  const index = {revision: "one", count: 3, level: 2, cells: [{x: 1, y: 1, id: "group", count: 3}]};
  const result = await s.map.show({...revealed, rows, index, selected: "member"});
  assert.equal(result.symbols, 1);
  assert.equal(result.selected, "member");
  assert.deepEqual(s.ops("arc").map(a => a.slice(0, 2)), [[96, 96], [96, 96]]);
  assert.equal(s.map.hitTest(96, 96).id, "group");
});

test("trace simplification retains the selected sample and endpoints without bridging a gap", async () => {
  const s = surface();
  const samples = [point("a", -90, 0, 0), point("b", -89.9, 0, 1), point("c", -89.7, 0, 2),
    point("d", -60, 0, 3), {...point("e", 60, 0, 4), gapBefore: true}, point("f", 90, 0, 5)];
  await s.map.show({...revealed, selected: "c", line: [{id: "path", samples}]});
  const vertices = s.ops("lineTo").filter(([, y]) => y === 128).map(([x]) => x);
  const kept = lon => vertices.some(x => Math.abs(x - raster.lonLatToTileFrac(0, lon, 0)[0] * 256) < .01);
  assert.ok(kept(-89.7));
  assert.ok(!kept(-89.9));
  assert.equal(s.map.hitTest(128, 128), null);
  assert.equal(s.map.hitTest(192, 128).id, "path");
});

test("measured polygons, broken traces, dashed plans and fences hit only enabled geometry", async () => {
  const s = surface();
  const polygon = {type: "Polygon", coordinates: [
    [[-140, 10], [-40, 10], [-40, 60], [-140, 60], [-140, 10]]]};
  const view = {...revealed, grid: [{id: "survey", samples: 2, geometry: polygon},
    {id: "blank", samples: 0, geometry: polygon}],
    line: [{id: "trail", geometry: {type: "MultiLineString",
      coordinates: [[[-90, 0], [-45, 0]], [[45, 0], [90, 0]]]}}],
    plan: [line("proposed", [[0, -30], [90, -30]])],
    fence: [{id: "edge", geometry: polygon}]};
  await s.map.show(view);
  const hit = (lon, lat) => s.map.hitTest(...raster.lonLatToTileFrac(lat, lon, 0).map(x => x * 256))?.id;
  assert.equal(hit(-90, 35), "survey");
  assert.equal(hit(-140, 35), "edge");
  assert.equal(hit(60, 0), "trail");
  assert.equal(hit(0, 0), undefined);
  assert.equal(hit(30, -30), "proposed");
  assert.ok(s.ops("setLineDash").some(([dash]) => dash.length === 2));
  await s.map.show({...view, layers: {plan: false, grid: false}});
  assert.equal(hit(30, -30), undefined);
  assert.equal(hit(-90, 35), undefined);
});

test("short wrap draws at both world edges, then one key serves both sides of a region", async () => {
  const s = surface();
  const view = {...revealed, line: [line("wrap", [[175, 0], [-175, 0]])]};
  await s.map.show(view);
  assert.equal(s.map.hitTest(1, 128).id, "wrap");
  assert.equal(s.map.hitTest(255, 128).id, "wrap");
  assert.equal(s.map.hitTest(128, 128), null);
  let reads = 0;
  await s.map.show({...view, bbox: [-10, 170, 10, -170],
    base: {type: "raster", load() { reads++; return header(); }}});
  assert.equal(reads, 1);
  assert.equal(s.ops("drawImage").length, 2);
  assert.equal(s.map.hitTest(128, 128).id, "wrap");
});

test("overflow requires the indexed view and counts every member within 2,000 symbols", async () => {
  const s = surface();
  const rows = Array.from({length: 2001}, (_, i) => point(i, 0, 0));
  const overflow = await s.map.show({...revealed, rows});
  assert.equal(overflow.needsCells, true);
  assert.equal(overflow.symbols, 0);
  const cells = Array.from({length: 2000}, (_, i) => ({x: i % 64, y: Math.floor(i / 64),
    count: 50, id: String(i)}));
  const index = {revision: "one", level: 6, count: 100000, cells, overflow: true};
  const result = await s.map.show({...revealed, index, rows});
  assert.equal(result.symbols, 2000);
  assert.equal(result.candidates, 100000);
  assert.equal(s.ops("arc").length, 2000);
  assert.throws(() => s.map.show({...revealed, index: {...index, cells: [...cells, cells[0]]}}));
});

test("stale reads hold slots until settled and cannot repaint, even after a privacy change", async () => {
  const {api, requests} = standalone();
  const s = surface(api);
  const loads = [];
  const base = {type: "vector", load: (key, signal) =>
    new Promise(resolve => loads.push({signal, resolve}))};
  const old = s.map.show({...revealed, base, zoom: 3});
  assert.equal(loads.length, 4);
  const next = s.map.show({...revealed, base, rows: [point("active", 0, 0)]});
  assert.equal((await old).cancelled, true);
  assert.ok(loads.every(l => l.signal.aborted));
  assert.equal(loads.length, 4);
  loads[0].resolve(vector);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(loads.length, 5);
  assert.equal(s.map.hitTest(128, 128).id, "active");
  const summary = await s.map.show({context: "remote", base, rows: [point("hidden", 0, 0)],
    credits: ["Private"], selected: "hidden", bbox: [20, 30, 40, 50]});
  assert.equal((await next).cancelled, true);
  assert.equal(summary.base, "outline");
  assert.equal(summary.symbols, 0);
  assert.equal(summary.selected, undefined);
  assert.doesNotMatch(s.status.textContent, /Private/);
  assert.equal(s.map.hitTest(128, 128), null);
  const before = s.calls.length;
  for (const load of loads) load.resolve(vector);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(s.calls.length, before);
  assert.equal(loads.length, 5);
  assert.deepEqual(requests, []);
});
