"use strict";
const test = require("node:test");
const assert = require("node:assert/strict");
const {fakeDocument, tagged, button} = require("../fake_dom.cjs");
const kit = "../../src/ui/web/workspace/kit/";
const tokens = require(kit + "tokens.json");
const fallback = require("../../src/ui/web/static/maps/place-fallback.js");
const gl = require("../../src/ui/web/static/maps/place-gl.js");
const panel = require("../../src/ui/web/workspace/pages/analyze/map/wire-place-view.js");
const tick = () => new Promise(setImmediate);

function setup(failure = false) {
  const doc = fakeDocument(), root = doc.createElement("section");
  const create = doc.createElement;
  const events = new EventTarget(), calls = [], maps = [], marks = [], links = [];
  doc.addEventListener = events.addEventListener.bind(events);
  doc.removeEventListener = events.removeEventListener.bind(events);
  const vars = Object.assign({}, ...Object.values(tokens), tokens.themes.dark);
  const pen = {measureText: text => ({width: text.length * 6}), arc: (...args) => marks.push(args)};
  for (const name of ["beginPath", "stroke", "fill", "fillText", "save", "restore", "clearRect",
    "fillRect", "rect", "clip", "moveTo", "lineTo", "setLineDash"]) pen[name] = () => {};
  doc.createElement = tag => {
    const node = create(tag);
    node.clientWidth = 720;
    node.clientHeight = 480;
    node.getContext = () => pen;
    node.contains = other => other === node;
    node.removeEventListener = (key, fn) => {
      node.listeners[key] = node.listeners[key].filter(f => f !== fn);
    };
    return node;
  };
  doc.defaultView = {
    CCPlaceGL: gl, CCPlaceFallback: fallback, CCTreeSplit: require(kit + "tree-split.js"),
    location: {origin: "https://local.invalid"},
    getComputedStyle: () => ({getPropertyValue: k => String(vars[k.slice(5)] ?? "")}),
    fetch: async (url, options) => {
      assert.equal(url, "/api/maps/world-outline");
      assert.equal(options.mode, "same-origin");
      return {ok: true, json: async () => ({type: "FeatureCollection", features: []})};
    }
  };
  const rows = ["one", "two"].map((id, i) => ({id, kind: "mesh", role: "receiver",
    lon: i ? 179 : -179, lat: 0, observedUtcMs: i, gapBefore: !!i, state: "placed"}));
  const index = {revision: "v", count: 2, level: 0, cells: [{x: 0, y: 0, count: 2, id: "cell"}]};
  const page = {revision: "v", rows, total: 2, offset: 0};
  const result = {source: "run", context: "revealed", summary: {total: 2, points: 2, revision: "v",
    unplaced: 0, clipped: 0, withheld: 0, dropped: 0}, index, page, chunks: ["lease"],
    remainingMs: 60000, credits: ["Local credit"]};
  let listener, receive, closed = 0;
  const places = {
    load: async () => { if (failure) throw Error("missing"); },
    libre: async () => ({
      setWorkerUrl() {}, addProtocol() {}, removeProtocol() {},
      Map: class {
        constructor(options) { this.options = options; this.handlers = {}; maps.push(this); }
        on(type, fn) { this.handlers[type] = fn; }
        getSource() { return {getClusterLeaves: async () => [{properties: rows[1]}]}; }
        remove() { this.removed = true; }
        resize() {}
        jumpTo(camera) { this.camera = camera; }
        setStyle(style) { this.options.style = style; }
        isStyleLoaded() { return true; }
        setPaintProperty(k, prop, expr) { this.selected = expr[1][2]; }
        queryRenderedFeatures() { return this.hits; }
      }
    }),
    resource: async (type, lease) => {
      assert.equal(type, "projection");
      assert.equal(lease, "lease");
      return {chunks: [{revision: "v", offset: 0, total: 2, points: rows}]};
    },
    onSelection(fn) { listener = fn; return () => { listener = null; }; },
    onResult(fn) { receive = fn; return () => { receive = null; }; },
    close() { closed++; },
    select(target) { links.push(target); }
  };
  const context = {places, documentId: "doc", revision: 1, scope: "map", role: "operator",
    capabilities: {local: true, "placeRead.places.view": true}, requests: {},
    async invoke(id, data) {
      assert.equal(id, "places.view");
      assert.deepEqual(data, context.requests[id]);
      calls.push(data);
      if (data.action === "open") return result;
      if (data.action === "view") return {index};
      if (data.action === "leaves") return {page: {...page, rows: [rows[1]]}};
      return {page};
    }};
  const mounted = panel.mount(root, context);
  return {mounted, context, root, maps, marks, doc, calls, links, result,
    closed: () => closed, listener: () => listener, receive: () => receive};
}

test("private review, linked rows, paged cluster and context loss preserve focus", async t => {
  const h = setup();
  t.after(h.mounted.unmount);
  await tick();
  assert.equal(h.calls.length, 0);
  assert.equal(panel.mount(h.root, h.context), h.mounted);
  button(h.root, "Show selected records").click();
  await tick();
  assert.equal(h.calls.length, 1);
  assert.match(h.root.textContent, /Local credit/);
  const map = h.maps[0];
  assert.equal(map.options.style.sources.points.data.features.length, 2);
  const first = tagged(h.root, "tbody")[0].children[0];
  tagged(first, "button")[0].click();
  assert.equal(map.selected, "one");
  assert.equal(h.links.length, 1);
  h.listener()({documentId: "doc", revision: 1, key: "two"});
  assert.equal(map.selected, "two");
  map.hits = [{properties: {id: "one"}}];
  map.handlers.click({point: {}});
  assert.equal(h.links.at(-1).key, "one");
  map.hits = [{properties: {cluster_id: 3, point_count: 1}}];
  map.handlers.click({point: {}});
  await tick();
  assert.equal(h.calls.at(-1).member, "two");
  const row = tagged(h.root, "tbody")[0].children[0];
  const key = tagged(row, "button")[0];
  key.focus();
  const scale = h.root.textContent.match(/[\d.]+e?\+?\d* m\/px/)[0];
  map.handlers.webglcontextlost();
  await tick();
  assert.match(h.root.textContent, /Canvas 2D/);
  assert.ok(h.root.textContent.includes(scale));
  assert.ok(h.marks.length > 0);
  assert.equal(h.doc.activeElement, key);
  assert.equal(tagged(h.root, "canvas").length, 1);
  assert.ok(map.removed);
  h.mounted.unmount();
  assert.equal(h.listener(), null);
  assert.equal(h.root.textContent, "");
  assert.ok(h.closed());
});

test("asset failure says why, Canvas picks a cell once and a late reply cannot restore rows", async t => {
  const h = setup(true);
  t.after(h.mounted.unmount);
  await tick();
  assert.match(h.root.textContent, /asset/i);
  button(h.root, "Show selected records").click();
  await tick();
  const canvas = tagged(h.root, "canvas")[0];
  assert.ok(canvas.fire("keydown", {key: "Enter"}).prevented);
  await tick();
  assert.deepEqual(h.calls.map(v => v.action), ["open", "cell"]);
  let release;
  h.context.invoke = () => new Promise(resolve => { release = resolve; });
  button(h.root, "Show selected records").click();
  h.mounted.update({...h.context, revision: 2, role: "viewer"});
  release(h.result);
  await tick();
  assert.doesNotMatch(h.root.textContent, /Local credit/);
  assert.equal(tagged(h.root, "tbody")[0].children.length, 0);
  assert.equal(h.marks.length > 0, true);
});

test("a split uses its own command and cannot disclose rows on a stale page", async t => {
  const h = setup();
  h.mounted.unmount();
  const calls = [];
  const ctx = {...h.context, scope: "library", capabilities: {local: true, "placeRead.library.map": true},
    invoke: async id => { calls.push(id); return h.result; }};
  const split = panel.mount(h.root, ctx, "library.map");
  t.after(split.unmount);
  await tick();
  button(h.root, "Show selected records").click();
  await tick();
  assert.deepEqual(calls, ["library.map"]);
  assert.ok(tagged(h.root, "tbody")[0].children.length);
  split.update({...ctx, revision: 2});
  assert.equal(tagged(h.root, "tbody")[0].children.length, 0);
});

test("the keyboard menu delivers the installed READ exactly once", async t => {
  const h = setup();
  t.after(h.mounted.unmount);
  await tick();
  const {commands} = require("../../src/ui/web/workspace/pages/analyze/map/wire-place-view.json");
  const registry = require(kit + "registry.js").createRegistry({
    version: 1, revision: "current", commands, disabled: {}
  }, {pages: ["map"], handlers: ["places.view"], contexts: ["map"],
    roles: ["operator"], capabilities: ["local"]});
  const doc = fakeDocument();
  let keyboard;
  doc.defaultView = {addEventListener(type, fn) { if (type === "keydown") keyboard = fn; },
    removeEventListener() {}};
  doc.documentElement = {clientWidth: 1200, clientHeight: 800};
  doc.getElementById = () => null;
  doc.addEventListener = doc.removeEventListener = () => {};
  const create = doc.createElement;
  doc.createElementNS = (_, name) => doc.createElement(name);
  doc.createElement = tag => {
    const node = create(tag);
    node.after = () => {};
    node.getBoundingClientRect = () => ({bottom: 0, left: 0});
    node.contains = target => target === node || node.children.includes(target);
    node.click = () => node.onclick?.();
    Object.defineProperty(node, "firstElementChild", {get: () => node.children[0]});
    return node;
  };
  const bar = doc.createElement("div");
  const deliveries = [];
  const menus = require(kit + "menus.js").mount(bar, {...h.context, context: "map", registry,
    host: "browser", prerequisites: h.context.capabilities,
    request: command => h.context.requests[command.id],
    emit(type, event) {
      if (type === "invoke") {
        deliveries.push(event);
        h.receive()({...event, result: h.result});
      }
    }});
  t.after(menus.destroy);
  button(bar, "View").focus();
  for (const key of ["ArrowDown", "Enter", "Enter", "Enter"]) {
    keyboard({key, preventDefault() {}, stopPropagation() {}});
  }
  await tick();
  assert.equal(deliveries.length, 1);
  assert.equal(deliveries[0].request.reveal, true);
  assert.equal(h.calls.length, 0);
  assert.equal(tagged(h.root, "tbody")[0].children.length, 2);
});
