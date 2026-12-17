(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCPlaceGL = factory();
})(globalThis, function () {
  "use strict";

  let serial = 0;
  const assets = "/api/work/maps/assets/";
  const ranges = ["0-255", "256-511", "512-767", "768-1023", "7680-7935", "8192-8447"];
  const collection = features => ({type: "FeatureCollection", features});
  const source = features => ({type: "geojson", data: collection(features)});
  const feature = (geometry, properties) => ({type: "Feature", geometry, properties});
  const point = (coordinates, properties) => feature({type: "Point", coordinates}, properties);
  const xy = row => row.geometry?.coordinates ?? [row.lon, row.lat];
  const valid = ([x, y]) => Number.isFinite(x) && Number.isFinite(y) &&
    Math.abs(x) <= 180 && Math.abs(y) <= 85.05112878;

  async function readStyle() {
    const response = await fetch(assets + "streets.json", {mode: "same-origin", redirect: "error"});
    if (!response.ok) throw new Error("Local street style unavailable.");
    return response.json();
  }

  function unwrap(line) {
    let last = line[0][0];
    return line.map(([lon, lat]) => {
      last = lon + 360 * Math.round((last - lon) / 360);
      return [last, lat];
    });
  }

  // The local reader emits only varints and length-delimited fields. Blank a
  // whole unsupported name in place so feature indexes and byte lengths survive.
  function localLabels(data) {
    const bytes = new Uint8Array(data), decoder = new TextDecoder("utf-8", {fatal: true});
    let pos = 0, omitted = 0;
    function number() {
      let value = 0;
      for (let shift = 0; shift <= 28 && pos < bytes.length; shift += 7) {
        const b = bytes[pos++];
        value += (b & 127) * 2 ** shift;
        if (b < 128) return value;
      }
      throw new RangeError();
    }
    function fields(end, depth) {
      while (pos < end) {
        const tag = number();
        if (tag % 8 === 0) { number(); continue; }
        if (tag % 8 !== 2) throw new RangeError();
        const stop = number() + pos;
        if (stop > end) throw new RangeError();
        if (depth === 2 && tag === 10) {
          const name = decoder.decode(bytes.subarray(pos, stop));
          if (/[^\u0020-\u007e\u00a0-\u03ff\u1e00-\u1eff\u2000-\u20ff]/u.test(name)) {
            bytes.fill(32, pos, stop);
            omitted++;
          }
        } else if (depth === 0 && tag === 26 || depth === 1 && tag === 34) {
          fields(stop, depth + 1);
        }
        pos = stop;
      }
    }
    fields(bytes.length, 0);
    return omitted;
  }

  function project(view, plan) {
    const {layers = {}, time, index} = view;
    const points = [], shapes = [];
    let vertices = 100000, omitted = 0;
    function active(row) {
      if (row.state && row.state !== "placed" || layers[row.kind] === false) return false;
      const t = row.observedUtcMs;
      if (!time) return true;
      if (t == null) return !!time.undated;
      return t >= (time.start ?? 0) && t < (time.end ?? Infinity) && t <= (time.cursor ?? Infinity);
    }
    function path(layer, id, type, coords) {
      const rings = type === "Polygon" ? coords : [coords];
      const count = rings.reduce((n, ring) => n + ring.length, 0);
      if (!count || count > vertices) { omitted++; return; }
      vertices -= count;
      const coordinates = type === "Polygon" ? coords.map(unwrap) : unwrap(coords);
      shapes.push(feature({type, coordinates}, {id, layer}));
    }
    function shape(row, layer) {
      if (layers[layer] === false || row.state && row.state !== "placed" ||
          row.observedUtcMs != null && !active(row) ||
          layer === "grid" && (row.unknown || row.samples === 0)) return;
      if (Array.isArray(row.samples)) {
        let leg = [];
        function finish() {
          if (leg.length > 1) path(layer, row.id, "LineString", leg);
          leg = [];
        }
        for (const sample of row.samples) {
          if (sample.gapBefore) finish();
          if (!active(sample) || !valid(xy(sample))) finish();
          else leg.push(xy(sample));
        }
        finish();
        return;
      }
      const {type, coordinates} = row.geometry;
      if (type === "Point") shapes.push(point(coordinates, {layer, id: row.id}));
      else if (type.startsWith("Multi")) {
        for (const part of coordinates) path(layer, row.id, type.slice(5), part);
      } else path(layer, row.id, type, coordinates);
    }
    if (view.base?.coverage) shape({geometry: view.base.coverage}, "coverage");
    for (const layer of ["grid", "line", "plan", "fence"]) {
      for (const row of view[layer] ?? []) shape(row, layer);
    }
    for (const row of view.rows ?? []) {
      if (!active(row) || row.role === "aggregate") continue;
      if (row.geometry && row.geometry.type !== "Point") { shape(row, "line"); continue; }
      const coords = xy(row);
      if (!valid(coords)) continue;
      const {id, kind, role, observedUtcMs} = row;
      points.push(point(coords, {id, kind, role, observedUtcMs}));
      if (layers.uncertainty !== false && Number.isFinite(row.accuracyM) && row.accuracyM > 0 &&
          (!index?.overflow || id === view.selected)) {
        const radius = row.accuracyM * plan.pixels / (40075016 * Math.cos(coords[1] * Math.PI / 180));
        shapes.push(point(coords, {layer: "uncertainty", id, radius}));
      }
    }
    if (points.length > 100000) throw new RangeError("Too many map points.");
    let symbols = points;
    if (index && index.revision !== view.revision) throw new Error("Stale map cells.");
    if (index?.overflow) {
      if (index.cells.length > 2000 || index.cells.reduce((sum, c) => sum + c.count, 0) !== index.count) {
        throw new RangeError("Refresh indexed map cells.");
      }
      const n = 2 ** index.level;
      symbols = index.cells.map(({id, x, y, count, bounds}) => {
        const center = bounds ? [(bounds[1] + bounds[3]) / 2, (bounds[0] + bounds[2]) / 2] :
          [(x + .5) * 360 / n - 180, Math.atan(Math.sinh(Math.PI * (1 - 2 * (y + .5) / n))) * 180 / Math.PI];
        return point(center, {id, layer: "cell", count});
      });
    }
    return {points, symbols: layers.observations === false ? [] : symbols, shapes, omitted};
  }

  function styleFor(view, plan, css, street, prefix, fonts) {
    const {points, symbols, shapes, omitted} = project(view, plan);
    const color = name => css.getPropertyValue("--ws-" + name).trim();
    const px = name => parseFloat(color(name));
    const layers = [{id: "paper", type: "background", paint: {"background-color": color("canvas")}}];
    const sources = {points: {...source(symbols), cluster: !view.index?.overflow},
      shapes: source(shapes)};
    if (view.outline) {
      sources.outline = {type: "geojson", data: view.outline};
      layers.push({id: "land", source: "outline", type: "fill",
        paint: {"fill-color": color("header"), "fill-outline-color": color("secondary")}});
    }
    if (view.base) {
      const tiles = [prefix + "{z}/{x}/{y}"];
      if (street) {
        sources.pack = {type: "vector", tiles, maxzoom: 19};
        layers.push(...street.layers.filter(layer => layer.type !== "background"));
      } else {
        sources.pack = {type: "raster", tiles, tileSize: 256, maxzoom: 19};
        layers.push({id: "raster", source: "pack", type: "raster"});
      }
    }
    if (view.layers?.density) {
      sources.density = source(points);
      layers.push({id: "density", source: "density", type: "heatmap", paint: {
        "heatmap-color": ["interpolate", ["linear"], ["heatmap-density"],
          0, "transparent", .5, color("focus"), 1, color("warning")]}});
    }
    const layer = ["get", "layer"], thin = px("divider-width"), stroke = px("focus-width");
    const isPoint = ["==", ["geometry-type"], "Point"];
    const group = ["any", ["has", "cluster_id"], ["has", "count"]];
    const count = ["coalesce", ["get", "point_count_abbreviated"], ["get", "count"], ""];
    layers.push(
      {id: "coverage", type: "fill", source: "shapes", filter: ["==", layer, "grid"],
        paint: {"fill-color": color("selection")}},
      {id: "paths", type: "line", source: "shapes", filter: ["!", isPoint], paint: {
        "line-width": stroke, "line-color": ["match", layer, "grid", color("valid"),
          "fence", color("danger"), "plan", color("warning"), "coverage", color("secondary"),
          color("focus")]}},
      {id: "annotations", type: "circle", source: "shapes", filter: isPoint, paint: {
        "circle-color": ["case", ["has", "radius"], "transparent", color("focus")],
        "circle-radius": ["coalesce", ["get", "radius"], px("gap-xs")],
        "circle-stroke-width": thin, "circle-stroke-color": color("warning")}},
      {id: "markers", type: "circle", source: "points", paint: {
        "circle-color": color("focus"), "circle-stroke-color": color("canvas"),
        "circle-stroke-width": thin, "circle-radius": ["case", group, px("status-size"), px("gap-xs")]}},
      {id: "counts", source: "points", type: "symbol", filter: group,
        layout: {"text-field": ["to-string", count], "text-size": px("status-size"),
          "text-font": ["noto-sans-regular"], "text-allow-overlap": true},
        paint: {"text-color": color("canvas")}}
    );
    return {style: {version: 8, sources, layers, glyphs: fonts + "{fontstack}/{range}.pbf"}, omitted};
  }

  async function create(container, {places, planView, onSelect, onFailure, onStatus,
    readStyle: styleReader = readStyle}) {
    const gl = await places.libre();
    gl.setWorkerUrl(assets + "libre/maplibre-gl-worker.mjs");
    const win = container.ownerDocument.defaultView;
    const fonts = win.location.origin + "/static/maps/fonts/";
    const allowed = new Set(ranges.map(range => fonts + "noto-sans-regular/" + range + ".pbf"));
    let map, current, timer, closed = false;
    function cancel() {
      clearTimeout(timer);
      if (!current) return;
      gl.removeProtocol(current.key);
      current.abort.abort();
      current = null;
    }
    function destroy() {
      closed = true;
      cancel();
      map?.remove();
      map = null;
    }
    function fail() {
      if (closed) return;
      destroy();
      onFailure?.("MapLibre stopped. WebGL or its worker is unavailable.");
    }
    function transformRequest(url) {
      if (!current || !(allowed.has(url) || url.startsWith(current.prefix))) {
        throw new Error("Map resource unavailable.");
      }
      return {url};
    }
    function report(frame) {
      if (current !== frame) return;
      const {status} = frame;
      status.text = [status.renderer, status.base, status.source, status.date,
        "z" + status.zoom, status.metersPerPixel.toPrecision(3) + " m/px",
        status.missing + " missing", status.unreadable + " unreadable",
        status.unsupported + " unsupported", status.omittedLabels + " labels omitted",
        status.omittedFeatures + " features omitted", ...status.credits].filter(Boolean).join(" · ");
      onStatus?.(status);
    }
    async function tile(frame, url, controller) {
      const {base, prefix, status} = frame;
      const coords = url.slice(prefix.length);
      if (frame !== current || !base || !url.startsWith(prefix) || !/^\d+\/\d+\/\d+$/.test(coords)) {
        throw new Error("Map tile unavailable.");
      }
      const [z, x, y] = coords.split("/").map(Number);
      if (z > 19 || x >= 2 ** z || y >= 2 ** z) throw new RangeError("Invalid tile.");
      const signal = AbortSignal.any([frame.abort.signal, controller.signal]);
      try {
        const result = await base.load({z, x, y}, signal);
        signal.throwIfAborted();
        if (!result || result.status === "missing") status.missing++;
        else if (result.status === "unsupported") status.unsupported++;
        else {
          const data = result.data ?? result;
          if (!(data instanceof ArrayBuffer) || data.byteLength > 1048576) throw new RangeError();
          if (base.type === "vector") status.omittedLabels += localLabels(data);
          status.omittedLabels += result.losses?.unsupported_labels ?? 0;
          return {data};
        }
      } catch {
        signal.throwIfAborted();
        status.unreadable++;
      } finally {
        report(frame);
      }
      return {data: null};
    }
    function select(id) {
      if (current) current.selected = id;
      if (current && map?.isStyleLoaded()) {
        const css = win.getComputedStyle(container);
        map.setPaintProperty("markers", "circle-color", ["case", ["==", ["get", "id"], id ?? ""],
          css.getPropertyValue("--ws-valid").trim(), css.getPropertyValue("--ws-focus").trim()]);
      }
    }
    function pick({point}) {
      if (!current) return;
      const [hit] = map.queryRenderedFeatures(point, {layers: ["markers", "annotations", "paths", "coverage"]});
      if (!hit) return;
      const p = hit.properties, revision = current.revision;
      if (p.cluster_id != null) {
        onSelect?.({layer: "cluster", id: p.cluster_id, count: p.point_count, revision});
      } else if (p.id != null) {
        onSelect?.({layer: p.layer ?? "observation", id: p.id, count: p.count ?? 1, revision});
      }
    }
    async function leaves(target, offset = 0) {
      const frame = current;
      if (!frame || frame.revision !== target.revision || !Number.isSafeInteger(offset) ||
          offset < 0) throw new Error("Stale cluster.");
      const rows = await map.getSource("points").getClusterLeaves(target.id, 200, offset);
      if (current !== frame) throw new Error("Stale cluster.");
      return rows.map(row => row.properties.id);
    }
    async function show(input) {
      if (closed) throw new Error("Map closed.");
      cancel();
      const view = input.context === "revealed" ? input : {outline: input.outline};
      const {base, revision} = view;
      const width = container.clientWidth, height = container.clientHeight;
      const plan = planView({...view, width, height});
      const key = "ccpack" + ++serial, prefix = key + "://selected/";
      const status = {renderer: "MapLibre GL", base: base?.type ?? "outline", source: base?.source,
        date: base?.date, zoom: plan.zoom, metersPerPixel: plan.metersPerPixel,
        missing: 0, unsupported: 0, unreadable: 0, omittedLabels: 0,
        credits: [...new Set([...(view.credits ?? []), ...(base?.credits ?? []),
          ...(view.outline ? ["Natural Earth 1:110m"] : [])])]};
      const frame = current = {key, prefix, base, status, revision, selected: view.selected,
        abort: new AbortController()};
      try {
        const street = base?.type === "vector" ? await styleReader() : null;
        if (frame !== current) return {cancelled: true};
        const {style, omitted} = styleFor(view, plan, win.getComputedStyle(container), street, prefix, fonts);
        status.omittedFeatures = omitted;
        gl.addProtocol(key, ({url}, controller) => tile(frame, url, controller));
        const lat = Math.atan(Math.sinh((plan.y(0) - height / 2) * 2 * Math.PI / plan.pixels));
        const camera = {center: [plan.cx * 360 - 180, lat * 180 / Math.PI], zoom: plan.glZoom};
        if (!map) {
          map = new gl.Map({container, style, ...camera, transformRequest, minZoom: -2,
            interactive: false, attributionControl: false, refreshExpiredTiles: false,
            fadeDuration: 0, renderWorldCopies: true});
          map.on("webglcontextlost", fail);
          map.on("error", event => { if (event.sourceId !== "pack") fail(); });
          map.on("style.load", () => select(current?.selected));
          map.on("idle", () => clearTimeout(timer));
          map.on("click", pick);
        } else {
          map.resize();
          map.jumpTo(camera);
          map.setStyle(style, {diff: false});
        }
        timer = setTimeout(fail, 15000);
        report(frame);
        return status;
      } catch (error) {
        if (frame !== current) return {cancelled: true};
        destroy();
        throw error;
      }
    }
    return {show, select, leaves, destroy};
  }
  return Object.freeze({create});
});
