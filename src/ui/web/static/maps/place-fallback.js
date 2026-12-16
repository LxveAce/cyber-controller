/* The host supplies a revealed projection, the matching filtered PlaceIndex.view
 * and an optional base.load({z,x,y}, signal). Return local raster bytes or
 * {canvas, losses} from the reduced vector projection. Only a reader addressing
 * storage rows directly uses scheme "tms". Cell picks address PlaceIndex.page. */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../map_raster.js"), require("../map_raster_loader.js"));
  } else root.CCPlaceFallback = factory(root.CCMapRaster, root.CCMapRasterLoader);
})(globalThis, function (raster, loader) {
  "use strict";

  const size = raster?.TILE_SIZE ?? 256;
  const edge = raster?.MERC_LAT_LIMIT ?? 85.05112878;
  const circumference = raster?.WORLD_PX ?? 40075016;
  const tileLimit = raster?.MAX_TILES_PER_VIEW ?? 64;
  const byteLimit = loader?.MAX_TILE_BYTES ?? 1048576;
  const deadline = loader?.DEFAULT_DEADLINE_MS ?? 15000;
  const symbolLimit = 2000;
  const world = [-edge, -180, edge, 180];
  const clamp = (v, low, high) => Math.max(low, Math.min(v, high));
  const radians = degrees => degrees * Math.PI / 180;
  const resolution = (lat, pixels) => circumference * Math.cos(radians(lat)) / pixels;

  // The workspace can load this script alone, without the old cache viewer.
  function mercator(lat, lon) {
    // The rounded latitude limit projects a fraction beyond the tile grid.
    if (Math.abs(lat) >= edge) return [(lon + 180) / 360, lat > 0 ? 0 : 1];
    if (raster) return raster.lonLatToTileFrac(lat, lon, 0);
    const angle = radians(lat);
    return [(lon + 180) / 360, (1 - Math.asinh(Math.tan(angle)) / Math.PI) / 2];
  }

  function planView({bbox = world, zoom, width, height}) {
    const [south, west, north, east] = bbox;
    if (bbox.length !== 4 || !bbox.every(Number.isFinite) || south < -90 || north > 90 ||
        Math.abs(west) > 180 || Math.abs(east) > 180 || ![width, height].every(n =>
          Number.isFinite(n) && n > 0)) throw new RangeError("Invalid map extent");
    const [left, bottom] = mercator(south, west);
    const [eastX, top] = mercator(north, east);
    const right = eastX + (west > east ? 1 : 0);
    if (bottom <= top || right <= left) throw new RangeError("Empty map extent");
    const pixels = Math.min(width / (right - left), height / (bottom - top));
    if (pixels > Number.MAX_SAFE_INTEGER / size) throw new RangeError("Map extent too small");
    const cx = (left + right) / 2, cy = (top + bottom) / 2;
    const x = u => width / 2 + (u - cx) * pixels;
    const y = v => height / 2 + (v - cy) * pixels;
    const area = {left: x(left), right: x(right), top: y(top), bottom: y(bottom)};
    const center = Math.atan(Math.sinh(Math.PI * (1 - 2 * cy))) * 180 / Math.PI;
    function project([lon, lat]) {
      const [u, v] = mercator(lat, lon);
      return [x(u + (u < cx - .5 ? 1 : u > cx + .5 ? -1 : 0)), y(v)];
    }
    function range(z) {
      const n = 2 ** z;
      const x0 = Math.floor(left * n), x1 = Math.ceil(right * n);
      const y0 = Math.floor(top * n), y1 = Math.ceil(bottom * n);
      return {n, x0, x1, y0, y1, count: Math.min(n, x1 - x0) * (y1 - y0)};
    }
    if (zoom == null) {
      zoom = clamp(Math.round(Math.log2(pixels / size)), 0, 19);
      while (zoom && range(zoom).count > tileLimit) zoom--;
    }
    if (!Number.isInteger(zoom) || zoom < 0 || zoom > 19) throw new RangeError("Invalid zoom");
    const {n, x0, x1, y0, y1, count} = range(zoom);
    const tiles = new Map();
    if (count <= tileLimit) {
      for (let i = x0; i < x1; i++) {
        for (let j = y0; j < y1; j++) {
          const key = (i % n) * n + j;
          if (!tiles.has(key)) tiles.set(key, {z: zoom, x: i % n, y: j, copies: []});
          tiles.get(key).copies.push({left: x(i / n), top: y(j / n), size: pixels / n});
        }
      }
    }
    return {area, project, pixels, zoom, tiles: [...tiles.values()], count, x, y, cx,
      metersPerPixel: resolution(center, pixels), glZoom: Math.log2(pixels / (2 * size))};
  }

  function imageType(bytes) {
    const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.length);
    if (bytes.length >= 24 && view.getUint32(0) === 0x89504e47 &&
        view.getUint32(4) === 0x0d0a1a0a && view.getUint32(12) === 0x49484452 &&
        view.getUint32(16) === size && view.getUint32(20) === size) return "image/png";
    if (bytes[0] !== 255 || bytes[1] !== 216) return;
    for (let i = 2; i + 9 < bytes.length && bytes[i] === 255;) {
      const marker = bytes[i + 1], length = view.getUint16(i + 2);
      if (length < 2 || i + 2 + length > bytes.length || marker === 218) return;
      if ([192, 193, 194].includes(marker)) {
        if (view.getUint16(i + 5) === size && view.getUint16(i + 7) === size) return "image/jpeg";
        return;
      }
      i += length + 2;
    }
  }

  function validVector({lines, polygons, labels}) {
    let remaining = 100000;
    const pixel = n => Number.isFinite(n) && n >= 0 && n <= size;
    const path = points => Array.isArray(points) && points.length >= 2 &&
      (remaining -= points.length) >= 0 && points.every(([x, y]) => pixel(x) && pixel(y));
    return Array.isArray(lines) && Array.isArray(polygons) && Array.isArray(labels) &&
      lines.length + polygons.length <= 20000 && labels.length <= 16 && lines.every(path) &&
      polygons.every(p => ["water", "buildings"].includes(p.layer) &&
        path(p.exterior) && p.holes.every(path)) && labels.every(l => pixel(l.x) && pixel(l.y));
  }

  async function readTile(base, {z, x, y}, signal, decode) {
    if (!["raster", "vector"].includes(base.type) ||
        !["xyz", "tms"].includes(base.scheme ?? "xyz")) return {gap: "unsupported"};
    const row = base.scheme === "tms" ? 2 ** z - 1 - y : y;
    const data = await base.load({z, x, y: row}, signal);
    if (signal.aborted || data == null || data.status === "missing") return {gap: "missing"};
    if (data.status === "unsupported") return {gap: "unsupported"};
    if (base.type === "vector") {
      const vector = data.canvas ?? data;
      return validVector(vector) ? {vector, losses: data.losses} : {gap: "unreadable"};
    }
    const bytes = data instanceof ArrayBuffer ? new Uint8Array(data) : data;
    if (!(bytes instanceof Uint8Array) || !bytes.length || bytes.length > byteLimit) {
      return {gap: "unreadable"};
    }
    const type = imageType(bytes);
    if (!type) return {gap: "unreadable"};
    const image = await decode(new Blob([bytes], {type}));
    if (signal.aborted || image.width !== size || image.height !== size) {
      image.close();
      return {gap: "unreadable"};
    }
    return {image};
  }

  function theme(canvas) {
    const style = canvas.ownerDocument.defaultView.getComputedStyle(canvas);
    const value = name => style.getPropertyValue("--ws-" + name).trim();
    const px = name => parseFloat(value(name));
    return {paper: value("canvas"), land: value("header"), edge: value("divider"),
      muted: value("secondary"), ink: value("text"), active: value("focus"),
      water: value("selection"), valid: value("valid"), warning: value("warning"),
      danger: value("danger"), thin: px("divider-width"), stroke: px("focus-width"),
      bold: px("selection-width"), radius: px("gap-xs"), inset: px("control-inset"),
      text: px("status-size"), font: value("status-size") + " " + value("font-ui")};
  }

  function trace(ctx, points, closed) {
    ctx.moveTo(...points[0]);
    for (let i = 1; i < points.length; i++) ctx.lineTo(...points[i]);
    if (closed) ctx.closePath();
  }

  function paintTile(ctx, tile, t, counts) {
    const {image, vector, gap, losses} = tile;
    if (gap) counts[gap]++;
    counts.unsupportedFeatures += losses?.unsupported_features ?? 0;
    for (const [key, n] of Object.entries(losses ?? {})) {
      if (key.endsWith("_labels")) counts.omittedLabels += n;
    }
    let omitted = 0;
    for (const {left, top, size: span} of tile.copies) {
      if (image) {
        ctx.drawImage(image, left, top, span, span);
        continue;
      }
      ctx.save();
      ctx.beginPath();
      ctx.rect(left, top, span, span);
      ctx.clip();
      if (vector) {
        const pixel = ([x, y]) => [left + x * span / size, top + y * span / size];
        ctx.fillStyle = t.paper;
        ctx.fillRect(left, top, span, span);
        for (const p of vector.polygons) {
          ctx.beginPath();
          trace(ctx, p.exterior.map(pixel), true);
          for (const hole of p.holes) trace(ctx, hole.map(pixel), true);
          ctx.fillStyle = p.layer === "water" ? t.water : t.edge;
          ctx.fill("evenodd");
        }
        ctx.beginPath();
        for (const path of vector.lines) trace(ctx, path.map(pixel));
        ctx.strokeStyle = t.muted;
        ctx.lineWidth = t.stroke;
        ctx.stroke();
        ctx.fillStyle = t.ink;
        omitted = 0;
        for (const {x, y, text} of vector.labels) {
          if (typeof text !== "string" || text.length > 128 || !text.trim() ||
              /[^\u0020-\u007e\u00a0-\u03ff\u1e00-\u1eff\u2000-\u20ff]/u.test(text) ||
              ctx.measureText(text).width > span / 4) omitted++;
          else ctx.fillText(text, ...pixel([x, y]));
        }
      } else if (gap) {
        ctx.strokeStyle = t.warning;
        ctx.lineWidth = t.thin;
        ctx.setLineDash([t.radius, t.radius]);
        ctx.strokeRect(left, top, span, span);
        ctx.beginPath();
        ctx.moveTo(left, top);
        ctx.lineTo(left + span, top + span);
        ctx.stroke();
      }
      ctx.restore();
    }
    counts.omittedLabels += omitted;
  }

  function inside(area, x, y) {
    return x >= area.left && x <= area.right && y >= area.top && y <= area.bottom;
  }

  // Keep adjacent vertices on the nearest world copy. A leg can meet both
  // edges of a world view without a connecting line across the middle.
  function paths(plan, rings) {
    const {pixels, area, project} = plan;
    let low = Infinity, high = -Infinity, top = Infinity, bottom = -Infinity;
    let anchor;
    const parts = rings.map(ring => {
      let last = anchor;
      return ring.map(point => {
        let [x, y] = project(point);
        if (last != null) x += pixels * Math.round((last - x) / pixels);
        anchor ??= x;
        last = x;
        low = Math.min(low, x);
        high = Math.max(high, x);
        top = Math.min(top, y);
        bottom = Math.max(bottom, y);
        return [x, y];
      });
    });
    if (top > area.bottom || bottom < area.top) return [];
    const copies = [];
    for (const shift of [-pixels, 0, pixels]) {
      if (low + shift > area.right || high + shift < area.left) continue;
      copies.push(...(shift ? parts.map(p => p.map(([x, y]) => [x + shift, y])) : parts));
    }
    return copies;
  }

  function geometry(ctx, plan, shape, fill, hit) {
    const {type, coordinates} = shape;
    const closed = type === "Polygon" || type === "MultiPolygon";
    const parts = type === "MultiPolygon" ? coordinates :
      type === "MultiLineString" ? coordinates.map(line => [line]) :
      type === "Polygon" ? [coordinates] : [[coordinates]];
    ctx.beginPath();
    let visible = false;
    for (const rings of parts) {
      for (const line of paths(plan, rings)) {
        trace(ctx, line, closed);
        visible = true;
      }
    }
    if (hit) return visible && (ctx.isPointInStroke(...hit) ||
      (closed && fill && ctx.isPointInPath(...hit, "evenodd")));
    if (visible) {
      if (closed && fill) ctx.fill("evenodd");
      ctx.stroke();
    }
    return visible;
  }

  function background(ctx, plan, outline, t) {
    const {area, pixels, project} = plan;
    ctx.lineWidth = t.thin;
    ctx.strokeStyle = t.edge;
    ctx.beginPath();
    const spacing = 10 ** Math.floor(Math.log10(t.text * 3600 / pixels));
    const step = Math.min(30, spacing);
    const [zeroX, zeroY] = project([0, 0]);
    const gap = pixels * step / 360;
    for (let i = Math.ceil((area.left - zeroX) / gap); i * gap <= area.right - zeroX; i++) {
      ctx.moveTo(zeroX + i * gap, area.top);
      ctx.lineTo(zeroX + i * gap, area.bottom);
    }
    const latitude = y => Math.atan(Math.sinh((zeroY - y) * 2 * Math.PI / pixels)) * 180 / Math.PI;
    for (let i = Math.floor(latitude(area.top) / step); i >= latitude(area.bottom) / step; i--) {
      const y = project([0, i * step])[1];
      ctx.moveTo(area.left, y);
      ctx.lineTo(area.right, y);
    }
    ctx.stroke();
    ctx.fillStyle = t.land;
    ctx.strokeStyle = t.muted;
    for (const {geometry: shape} of outline?.features ?? []) {
      if (["Polygon", "MultiPolygon"].includes(shape?.type)) geometry(ctx, plan, shape, true);
    }
  }

  function inTime(stamp, time) {
    if (!time) return true;
    if (stamp == null) return time.undated === true;
    return stamp >= (time.start ?? -Infinity) && stamp < (time.end ?? Infinity) &&
      stamp <= (time.cursor ?? Infinity);
  }

  function coordinates(row) {
    return row.geometry?.coordinates ?? [row.lon, row.lat];
  }

  function traceLegs(samples, plan, view, tolerance) {
    const legs = [];
    let leg = [], last, end;
    function finish() {
      if (end && end !== leg.at(-1)) leg.push(end);
      if (leg.length > 1) legs.push(leg);
      leg = [];
      last = end = null;
    }
    for (const sample of samples) {
      const xy = coordinates(sample);
      if ((sample.state && sample.state !== "placed") || !inTime(sample.observedUtcMs, view.time) ||
          !xy.every(Number.isFinite) || Math.abs(xy[1]) > edge) {
        finish();
        continue;
      }
      if (sample.gapBefore) finish();
      const [x, y] = plan.project(xy);
      if (!last || sample.id === view.selected || Math.hypot(x - last[0], y - last[1]) >= tolerance) {
        leg.push(xy);
        last = [x, y];
      }
      end = xy;
    }
    finish();
    return {type: "MultiLineString", coordinates: legs};
  }

  function overlays(ctx, plan, view, t, counts) {
    const {area, pixels, project} = plan;
    const {index, time, layers = {}, selected, revision} = view;
    const hits = [];
    let vertices = 100000;
    const enabled = name => layers[name] !== false;
    function add(layer, id, test, count = 1) {
      if (id != null) hits.push({target: {layer, id, count, revision}, test});
    }
    function mark(x, y, radius, id, layer, count) {
      ctx.beginPath();
      ctx.arc(x, y, radius, 0, 2 * Math.PI);
      ctx.fillStyle = id === selected ? t.valid : t.active;
      ctx.fill();
      ctx.lineWidth = id === selected ? t.bold : t.thin;
      ctx.strokeStyle = t.paper;
      ctx.stroke();
      if (count != null) {
        ctx.fillStyle = t.paper;
        ctx.fillText(String(count), x, y, radius * 2);
      }
      add(layer, id, (a, b) => Math.hypot(a - x, b - y) <= radius + t.stroke, count);
    }
    function feature(row, layer, color) {
      if (!enabled(layer) || row.state && row.state !== "placed" ||
          row.observedUtcMs != null && !inTime(row.observedUtcMs, time)) return;
      const shape = layer === "line" && Array.isArray(row.samples)
        ? traceLegs(row.samples, plan, view, t.thin) : row.geometry;
      if (!shape || layer === "grid" && (row.samples === 0 || row.unknown)) return;
      const {type, coordinates} = shape;
      if (type === "Point") {
        point(row, coordinates, layer);
        return;
      }
      if (!["Polygon", "MultiPolygon", "LineString", "MultiLineString"].includes(type)) {
        counts.unsupportedFeatures++;
        return;
      }
      const length = type === "LineString" ? coordinates.length :
        (type === "MultiPolygon" ? coordinates.flat() : coordinates).reduce((n, p) => n + p.length, 0);
      if (length > vertices) {
        counts.omittedFeatures++;
        return;
      }
      vertices -= length;
      const fill = layer === "grid";
      const highlighted = selected != null && row.id === selected;
      ctx.strokeStyle = highlighted ? t.active : color;
      ctx.lineWidth = highlighted ? t.bold : t.stroke;
      ctx.fillStyle = t.water;
      ctx.setLineDash(layer === "plan" ? [t.inset, t.radius] : []);
      if (geometry(ctx, plan, shape, fill)) {
        add(layer, row.id, (a, b) => {
          ctx.lineWidth = t.inset;
          return geometry(ctx, plan, shape, fill, [a, b]);
        });
      }
      ctx.setLineDash([]);
    }
    function point(row, coords, layer) {
      const [lon, lat] = coords;
      if (!Number.isFinite(lon) || !Number.isFinite(lat) || Math.abs(lon) > 180) {
        counts.unplaced++;
        return;
      }
      if (Math.abs(lat) > edge) {
        counts.clipped++;
        return;
      }
      const [x, y] = project(coords);
      if (!inside(area, x, y)) return;
      if (counts.symbols >= symbolLimit - (enabled("observations") ? cells.length : 0)) {
        counts.omittedFeatures++;
        return;
      }
      if (enabled("uncertainty") && Number.isFinite(row.accuracyM) && row.accuracyM > 0) {
        const radius = row.accuracyM / resolution(lat, pixels);
        ctx.beginPath();
        ctx.arc(x, y, radius, 0, 2 * Math.PI);
        ctx.strokeStyle = t.warning;
        ctx.lineWidth = t.thin;
        ctx.stroke();
        add("uncertainty", row.id, (a, b) => Math.abs(Math.hypot(a - x, b - y) - radius) <= t.radius);
      }
      mark(x, y, row.id === selected ? t.inset : t.radius, row.id, layer);
      counts.symbols++;
    }
    const cells = index?.cells ?? [];
    const span = pixels / 2 ** (index?.level ?? 0);
    counts.candidates = index?.count ?? 0;
    counts.densityMax = 0;
    for (const cell of cells) counts.densityMax = Math.max(counts.densityMax, cell.count);
    function cellBox(cell) {
      const y = plan.y(0) + cell.y * span;
      const left = plan.x(0) + cell.x * span +
        pixels * Math.round(plan.cx - (cell.x + .5) / 2 ** index.level);
      return [Math.max(area.left, left), Math.max(area.top, y),
        Math.min(area.right, left + span), Math.min(area.bottom, y + span)];
    }
    if (layers.density && counts.densityMax) {
      for (const cell of cells) {
        const [x, y, right, bottom] = cellBox(cell);
        if (right < x || bottom < y) continue;
        ctx.fillStyle = t.active;
        ctx.globalAlpha = cell.count / counts.densityMax;
        ctx.fillRect(x, y, right - x, bottom - y);
        add("density", cell.id, (a, b) => a >= x && a <= right && b >= y && b <= bottom, cell.count);
      }
      ctx.globalAlpha = 1;
    }
    if (view.base?.coverage) feature({geometry: view.base.coverage}, "coverage", t.muted);
    for (const [layer, color] of [["grid", t.valid], ["line", t.active],
      ["plan", t.warning], ["fence", t.danger]]) {
      for (const row of view[layer] ?? []) feature(row, layer, color);
    }
    const points = [];
    let member;
    for (const row of view.rows ?? []) {
      if (!enabled(row.kind) || row.role === "aggregate") continue;
      if (row.state === "withheld") { counts.withheld++; continue; }
      if (row.state && row.state !== "placed") { counts.unplaced++; continue; }
      if (!inTime(row.observedUtcMs, time)) continue;
      if (row.geometry && row.geometry.type !== "Point") feature(row, "line", t.active);
      else if (!index && enabled("observations")) points.push(row);
      else if (index && row.id === selected && selected != null) {
        const [lon, lat] = coordinates(row);
        if (Number.isFinite(lon) && Number.isFinite(lat) && Math.abs(lat) <= edge) {
          const n = 2 ** index.level;
          member = mercator(lat, lon === 180 ? -180 : lon).map(v => Math.min(n - 1, Math.floor(v * n)));
        }
      }
    }
    if (enabled("observations") && index) {
      for (const cell of cells) {
        const [x, y, right, bottom] = cellBox(cell);
        if (right < x || bottom < y) continue;
        const label = String(cell.count);
        const radius = Math.max(t.inset, ctx.measureText(label).width / 2 + t.radius);
        const cx = (x + right) / 2, cy = (y + bottom) / 2;
        mark(cx, cy, radius, cell.id, "cell", cell.count);
        if (member && member[0] === cell.x && member[1] === cell.y) {
          ctx.beginPath();
          ctx.arc(cx, cy, radius + t.radius, 0, 2 * Math.PI);
          ctx.strokeStyle = t.valid;
          ctx.lineWidth = t.stroke;
          ctx.stroke();
        }
        counts.symbols++;
      }
    }
    if (!index) counts.candidates = points.length;
    if (points.length > symbolLimit) {
      counts.needsCells = true;
      counts.omittedFeatures += points.length;
    } else {
      for (const row of points) point(row, coordinates(row), "observation");
    }
    return hits;
  }

  function draw(canvas, ctx, frame) {
    const {plan, view} = frame;
    const {area, zoom, metersPerPixel} = plan;
    const t = theme(canvas);
    const counts = {renderer: "Canvas 2D (reduced)", zoom, metersPerPixel,
      base: view.base?.type ?? "outline", outline: !!view.outline?.features?.length,
      credits: [...new Set([...(view.credits ?? []), ...(view.base?.credits ?? []),
        ...(view.outline ? ["Natural Earth 1:110m"] : [])])],
      symbols: 0, missing: 0, unreadable: 0, unsupported: 0, unsupportedFeatures: 0,
      omittedLabels: 0, omittedFeatures: 0, clipped: 0, withheld: 0, unplaced: 0,
      pending: frame.pending, selected: view.selected};
    ctx.save();
    try {
      ctx.font = t.font;
      ctx.textAlign = "center";
      ctx.textBaseline = "middle";
      ctx.fillStyle = t.paper;
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.beginPath();
      ctx.rect(area.left, area.top, area.right - area.left, area.bottom - area.top);
      ctx.clip();
      background(ctx, plan, view.outline, t);
      if (view.base) {
        if (plan.count > tileLimit) counts.unsupported = plan.count;
        for (const tile of plan.tiles) paintTile(ctx, tile, t, counts);
      }
      frame.hits = overlays(ctx, plan, view, t, counts);
      if (view.summary) {
        for (const name of ["unplaced", "clipped", "withheld", "dropped"]) {
          counts[name] = view.summary[name] ?? counts[name];
        }
      }
    } finally {
      ctx.restore();
    }
    const gap = counts.missing + counts.unreadable + counts.unsupported;
    const parts = [counts.renderer, counts.base, "z" + zoom, metersPerPixel.toPrecision(3) + " m/px"];
    if (view.base?.source) parts.push(view.base.source);
    if (view.base?.date) parts.push(view.base.date);
    if (counts.pending) parts.push(counts.pending + " tiles pending");
    if (gap) parts.push(counts.missing + " missing, " + counts.unreadable + " unreadable, " +
      counts.unsupported + " unsupported · gaps show " + (counts.outline ? "Natural Earth" : "grid"));
    if (counts.needsCells) parts.push("Request indexed cells");
    if (counts.omittedFeatures) parts.push(counts.omittedFeatures + " features omitted");
    if (counts.unsupportedFeatures) parts.push(counts.unsupportedFeatures + " unsupported features");
    if (counts.omittedLabels) parts.push(counts.omittedLabels + " labels omitted");
    if (view.layers?.density) parts.push("Density 0–" + counts.densityMax + " per cell");
    counts.text = parts.concat(counts.credits).join(" · ");
    return counts;
  }

  function create(canvas, {onSelect, onStatus, status, decode = blob => createImageBitmap(blob)} = {}) {
    const ctx = canvas.getContext("2d");
    if (!ctx) throw new Error("Canvas unavailable. Use the table.");
    let current, closed = false, busy = 0;
    const originalTabIndex = canvas.tabIndex;
    canvas.tabIndex = 0;

    function paint(frame) {
      const report = draw(canvas, ctx, frame);
      if (status) status.textContent = report.text;
      onStatus?.(report);
      return report;
    }

    function cancel() {
      const frame = current;
      current = null;
      ctx.beginPath();
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      if (status) status.textContent = "";
      if (!frame) return;
      frame.resolve({cancelled: true});
      frame.controller.abort();
      for (const tile of frame.plan.tiles) tile.image?.close();
      frame.hits = [];
      frame.view = frame.plan = null;
    }

    // Aborted reads still own their slots until the underlying promises settle.
    function pump() {
      const frame = current;
      while (frame && frame === current && frame.pending && busy < 4 && frame.next < frame.plan.tiles.length) {
        const tile = frame.plan.tiles[frame.next++];
        busy++;
        readTile(frame.view.base, tile, frame.controller.signal, decode)
          .catch(() => ({gap: "unreadable"}))
          .then(result => {
            busy--;
            if (current !== frame || !frame.pending) result.image?.close();
            else {
              Object.assign(tile, result);
              if (--frame.pending === 0) finish(frame);
            }
            pump();
          });
      }
    }

    function finish(frame) {
      clearTimeout(frame.timer);
      try {
        frame.resolve(paint(frame));
      } catch {
        frame.reject(new Error("Canvas unavailable. Use the table."));
        cancel();
      }
    }

    function show(input) {
      if (closed) throw new Error("Map closed");
      cancel();
      const view = input.context === "revealed" ? {...input} : {outline: input.outline};
      const {index, revision} = view;
      if (index && (!revision || index.revision !== revision ||
          !Number.isInteger(index.level) || index.level < 0 || index.level > 22 ||
          index.cells.length > symbolLimit ||
          index.cells.reduce((n, c) => n + c.count, 0) !== index.count)) {
        throw new RangeError("Refresh indexed map cells");
      }
      const plan = planView({...view, width: canvas.width, height: canvas.height});
      const pending = view.base ? plan.tiles.length : 0;
      return new Promise((resolve, reject) => {
        const frame = {view, plan, resolve, reject, pending, next: 0, controller: new AbortController()};
        current = frame;
        if (!pending) return finish(frame);
        frame.timer = setTimeout(() => {
          frame.controller.abort();
          for (const tile of plan.tiles) {
            if (!tile.gap && !tile.image && !tile.vector) tile.gap = "unreadable";
          }
          frame.pending = 0;
          finish(frame);
        }, deadline);
        frame.controller.signal.addEventListener("abort", () => clearTimeout(frame.timer));
        try {
          paint(frame);
          pump();
        } catch {
          reject(new Error("Canvas unavailable. Use the table."));
          cancel();
        }
      });
    }

    function hitTest(x, y) {
      if (!current || !inside(current.plan.area, x, y)) return null;
      ctx.save();
      try {
        return current.hits.findLast(hit => hit.test(x, y))?.target ?? null;
      } finally {
        ctx.restore();
      }
    }

    function select(id) {
      if (!current) return;
      current.view.selected = id;
      paint(current);
    }

    function choose(target) {
      if (!target) return;
      select(target.id);
      onSelect?.(target);
    }

    function click(event) {
      const box = canvas.getBoundingClientRect();
      choose(hitTest((event.clientX - box.left) * canvas.width / box.width,
        (event.clientY - box.top) * canvas.height / box.height));
    }

    function keydown(event) {
      if (event.altKey || event.ctrlKey || event.metaKey || !current?.hits.length) return;
      const {hits, view} = current;
      const targets = new Map(hits.map(({target}) => [target.id, target]));
      const items = [...targets.values()];
      const i = items.findIndex(target => target.id === view.selected);
      let next;
      switch (event.key) {
        case "Home": next = 0; break;
        case "End": next = items.length - 1; break;
        case "ArrowRight": case "ArrowDown": next = (i + 1) % items.length; break;
        case "ArrowLeft": case "ArrowUp": next = (i < 1 ? items.length : i) - 1; break;
        case "Enter": case " ": next = Math.max(0, i); break;
        default: return;
      }
      event.preventDefault();
      choose(items[next]);
    }

    canvas.addEventListener("click", click);
    canvas.addEventListener("keydown", keydown);
    function destroy() {
      closed = true;
      canvas.removeEventListener("click", click);
      canvas.removeEventListener("keydown", keydown);
      canvas.tabIndex = originalTabIndex;
      cancel();
    }
    return {show, cancel, select, hitTest, destroy};
  }

  return Object.freeze({create, planView});
});
