(function () {
  "use strict";

  const width = 720, height = 480;
  const world = [-90, -180, 90, 180];
  const labels = { wifi: "Wi-Fi", ble: "BLE", bt: "Bluetooth", aircraft: "Aircraft", mesh: "Mesh", alert: "Alerts" };

  function latitude(y) {
    return Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;
  }

  function around(x, y, span) {
    const w = Math.min(1, Math.max(0.000005, span)), h = w * height / width;
    const left = Math.max(0, Math.min(1 - w, x - w / 2));
    const top = Math.max(0, Math.min(1 - h, y - h / 2));
    return [top + h >= 1 ? -90 : latitude(top + h), left * 360 - 180,
            top === 0 ? 90 : latitude(top), Math.min(180, (left + w) * 360 - 180)];
  }

  function fit(raster, bounds, routes, follow, trail = []) {
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity, latest;
    function include(lat, lon) {
      const [x, y] = raster.lonLatToWorld(lat, lon);
      left = Math.min(left, x);
      top = Math.min(top, y);
      right = Math.max(right, x);
      bottom = Math.max(bottom, y);
    }
    if (bounds) {
      include(bounds[0], bounds[1]);
      include(bounds[2], bounds[3]);
    }
    for (const route of routes) {
      for (const p of route.points) {
        include(p.lat, p.lon);
        if (!latest || p.time >= latest.time) latest = p;
      }
    }
    for (const p of trail) include(p.lat, p.lon);
    if (trail.length) latest = trail[trail.length - 1];
    const size = raster.WORLD_PX;
    if (follow && latest) {
      const [x, y] = raster.lonLatToWorld(latest.lat, latest.lon);
      return around(x / size, y / size, 0.0001);
    }
    if (!Number.isFinite(left)) return world;
    const span = 1.12 * Math.max(right - left, (bottom - top) * width / height) / size;
    if (span >= 1) return world;
    return around((left + right) / (2 * size), (top + bottom) / (2 * size), span || 0.0001);
  }

  function projection(raster, plan) {
    const { wx0, wy0, wx1, wy1 } = plan.worldRect;
    const scale = Math.min(width / (wx1 - wx0), height / (wy1 - wy0));
    const cx = (wx0 + wx1) / 2, cy = (wy0 + wy1) / 2;
    function xy(lat, lon) {
      const [x, y] = raster.lonLatToWorld(lat, lon);
      return [width / 2 + (x - cx) * scale, height / 2 + (y - cy) * scale];
    }
    const meters = Math.cos(latitude(cy / raster.WORLD_PX) * Math.PI / 180) / scale;
    return { xy, meters, center: [cx, cy] };
  }

  function mount(root, options = {}) {
    const document = root.ownerDocument;
    const raster = window.CCMapRaster, outline = window.CCMapOutline;
    const kinds = (options.kinds || Object.keys(labels)).map(kind => kind === "alerts" ? "alert" : kind);
    const session = options.session || "";
    let bounds, view, selected, current, baseKey, geography, timer, destroyed = false;
    let trail = [];
    let follow = options.follow;

    function el(tag, text) {
      const node = document.createElement(tag);
      if (text != null) node.textContent = text;
      return node;
    }
    function svg(tag, attrs) {
      const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const key in attrs) node.setAttribute(key, attrs[key]);
      return node;
    }
    function button(text, run) {
      const node = el("button", text);
      node.type = "button";
      node.addEventListener("click", run);
      return node;
    }
    function choice(select, value, label) {
      const option = el("option", label);
      option.value = value;
      select.appendChild(option);
    }
    function select(title) {
      const node = el("select");
      node.setAttribute("aria-label", title);
      return node;
    }

    const panel = el("div"), controls = el("div"), layout = el("div");
    panel.className = "field-card geo-map";
    controls.className = "field-row";
    layout.className = "geo-layout";
    const sessions = select("Session"), layer = select("Layer"), provider = select("Cached tiles");
    choice(sessions, "", "All sessions");
    choice(layer, "", "All layers");
    for (const kind of kinds) choice(layer, kind, labels[kind]);
    for (const p of raster.providerList().providers) choice(provider, p.id, p.label);
    provider.value = raster.DEFAULT_PROVIDER;

    const canvas = svg("svg", { viewBox: "0 0 720 480", role: "img", "aria-label": "Session positions and GPS tracks" });
    const base = svg("g", {}), tiles = svg("g", {}), overlay = svg("g", {}), scale = svg("g", {});
    const trailLayer = svg("g", { class: "geo-trail", "pointer-events": "none" });
    canvas.append(base, tiles, overlay, trailLayer, scale);
    const side = el("div"), table = el("table"), head = el("thead"), tr = el("tr"), body = el("tbody");
    side.className = "geo-rows";
    table.className = "field-table";
    for (const title of ["Layer", "Name", "Position", "Count"]) tr.appendChild(el("th", title));
    head.appendChild(tr);
    table.append(head, body);
    side.appendChild(table);
    layout.append(canvas, side);
    const note = el("p"), credit = el("div");
    note.className = "field-note";
    note.setAttribute("role", "status");
    credit.className = "field-state";
    if (!session) controls.appendChild(sessions);
    if (kinds.length > 1) controls.appendChild(layer);
    controls.append(provider, button("Zoom in", () => zoom(0.5)), button("Zoom out", () => zoom(2)),
      button("Fit", reset), button("Refresh", refresh));
    panel.append(controls, note, layout, credit);
    root.appendChild(panel);

    function onTile(tile, url) {
      const { left, top, size } = tile.px;
      const box = svg("foreignObject", { x: left, y: top, width: size, height: size });
      const img = document.createElement("img");
      img.alt = "";
      img.src = url;
      box.appendChild(img);
      tiles.appendChild(box);
    }

    const viewer = raster.createViewer({ load: window.CCMapRasterLoader.createLoader().viewerLoad, onTile });

    function path(coords, xy) {
      let d = "", prev;
      for (const [lon, lat] of coords) {
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
        const [x, y] = xy(lat, lon);
        d += (Math.abs(prev - lon) <= 180 ? "L" : "M") + x.toFixed(2) + " " + y.toFixed(2);
        prev = lon;
      }
      return d;
    }

    function drawBase(plan, view) {
      const key = [plan.provider, ...bounds].join(",");
      if (baseKey === key) return;
      baseKey = key;
      base.replaceChildren();
      tiles.replaceChildren();
      scale.replaceChildren();
      const { xy, meters } = view;
      const [s, w, n, e] = bounds;
      const step = Math.pow(10, Math.floor(Math.log10((e - w) / 3)));
      for (let lon = Math.ceil(w / step) * step; lon <= e; lon += step) {
        const [x] = xy(0, lon);
        base.appendChild(svg("line", { x1: x, x2: x, y1: 0, y2: height }));
      }
      const first = Math.ceil(Math.max(s, -raster.MERC_LAT_LIMIT) / step);
      for (let lat = first * step; lat <= Math.min(n, raster.MERC_LAT_LIMIT); lat += step) {
        const y = xy(lat, 0)[1];
        base.appendChild(svg("line", { x1: 0, x2: width, y1: y, y2: y }));
      }
      for (const feature of geography?.features || []) {
        const g = feature.geometry;
        const polygons = g?.type === "Polygon" ? [g.coordinates] : g?.type === "MultiPolygon" ? g.coordinates : [];
        for (const polygon of polygons) {
          for (const ring of polygon) base.appendChild(svg("path", { d: path(ring, xy) }));
        }
      }
      const unit = Math.pow(10, Math.floor(Math.log10(meters * 110)));
      const distance = Math.floor(meters * 110 / unit) * unit;
      const text = svg("text", { x: 16, y: 450 });
      text.textContent = distance >= 1000 ? distance / 1000 + " km" : distance + " m";
      scale.append(text, svg("line", { x1: 16, x2: 16 + distance / meters, y1: 460, y2: 460 }));
      credit.textContent = plan.attribution + (geography ? " · Natural Earth outline" : " · Outline unavailable");
      viewer.show(plan);
    }

    function drawTrail() {
      trailLayer.replaceChildren();
      if (!view || !trail.length) return;
      const coords = trail.map(p => [p.lon, p.lat]);
      trailLayer.appendChild(svg("path", { d: path(coords, view.xy) }));
      for (const { lat, lon, level } of trail) {
        const [cx, cy] = view.xy(lat, lon);
        trailLayer.appendChild(svg("circle", { cx, cy, r: 3 + level }));
      }
    }

    // On the map returned by CCGeoMap.mount, call map.setTrail([{lat, lon, level}]) with levels 0–6 or map.clearTrail().
    function setTrail(points) {
      if (destroyed) return;
      trail = [];
      for (const point of points) {
        if (!point) continue;
        const { lat, lon, level } = point;
        if (Number.isFinite(lat) && Math.abs(lat) <= 90 && Number.isFinite(lon) && Math.abs(lon) <= 180 &&
            Number.isInteger(level) && level >= 0 && level <= 6) {
          trail.push({ lat, lon, level });
        }
      }
      drawTrail();
    }

    function draw(data, routes) {
      const plan = raster.planView({ bbox: bounds, provider: provider.value, viewport: { width, height } });
      if (!plan.ok) throw new Error("Invalid map area");
      view = projection(raster, plan);
      drawBase(plan, view);
      drawTrail();
      overlay.replaceChildren();
      body.replaceChildren();
      selected = null;
      for (const route of routes) {
        const coords = route.points.map(p => [p.lon, p.lat]);
        overlay.appendChild(svg("path", { class: "geo-track", d: path(coords, view.xy) }));
        const last = route.points[route.points.length - 1];
        const [cx, cy] = view.xy(last.lat, last.lon);
        overlay.appendChild(svg("circle", { class: "geo-fix", cx, cy, r: 4 }));
        const row = el("tr");
        row.append(el("td", "GPS"), el("td", route.session), el("td", position(last)), el("td", route.total));
        body.appendChild(row);
      }
      for (const point of data.points) {
        const [cx, cy] = view.xy(point.lat, point.lon);
        const dot = svg("circle", { cx, cy, r: point.count > 1 ? 7 : 5, class: "geo-dot" });
        dot.classList.add("geo-" + point.kind);
        const row = el("tr"), cell = el("td");
        function choose() {
          if (selected) {
            selected.dot.classList.remove("chosen");
            selected.row.classList.remove("chosen");
          }
          selected = { point, row, dot };
          dot.classList.add("chosen");
          row.classList.add("chosen");
          if (options.onSelect) options.onSelect(point);
        }
        dot.addEventListener("click", () => {
          choose();
          row.scrollIntoView?.({ block: "nearest" });
        });
        cell.appendChild(button(point.label || "Unnamed", choose));
        row.append(el("td", labels[point.kind]), cell, el("td", position(point)), el("td", point.count));
        overlay.appendChild(dot);
        body.appendChild(row);
      }
      note.textContent = data.points.length + " markers · " + data.merged + " merged · " + routes.length +
        " GPS tracks" + (data.points.length ? " · Select a point to zoom around it." : "");
    }

    function position(point) {
      return point.lat.toFixed(5) + ", " + point.lon.toFixed(5);
    }

    function zoom(factor) {
      if (!bounds) return;
      const [x, y] = selected ? raster.lonLatToWorld(selected.point.lat, selected.point.lon) : view.center;
      const span = (bounds[3] - bounds[1]) * factor / 360;
      bounds = span >= 1 ? world : around(x / raster.WORLD_PX, y / raster.WORLD_PX, span);
      follow = false;
      refresh();
    }

    function reset() {
      bounds = null;
      follow = options.follow;
      refresh();
    }

    async function read(url, signal) {
      const response = await window.fetch(url, { signal });
      if (!response.ok) throw new Error("Map data not available");
      return response.json();
    }

    async function listSessions(signal) {
      const rows = [];
      let cursor = 0;
      while (true) {
        const page = await read("/api/geo/layers?cursor=" + cursor, signal);
        rows.push(...page.sessions);
        if (!page.more || page.next_cursor <= cursor) break;
        cursor = page.next_cursor;
      }
      if (signal.aborted) return;
      const id = sessions.value;
      if (id && !rows.some(item => item.id === id)) return;
      sessions.replaceChildren();
      choice(sessions, "", "All sessions");
      for (const item of rows) choice(sessions, item.id, item.id);
      sessions.value = id;
    }

    async function refresh() {
      if (destroyed) return;
      clearTimeout(timer);
      if (current) current.abort();
      current = new AbortController();
      const signal = current.signal;
      if (!bounds) note.textContent = "Loading map…";
      try {
        const id = encodeURIComponent(session || sessions.value);
        const filter = encodeURIComponent(layer.value || kinds.join(","));
        const pointsURL = "/api/geo/points?session=" + id + "&kinds=" + filter + "&bbox=";
        const [markers, tracks, land] = await Promise.all([
          read(pointsURL + (bounds || world).join(","), signal),
          read("/api/geo/tracks?session=" + id, signal),
          geography || outline.boundedLoad(window.fetch.bind(window), "/api/maps/world-outline", {},
            8 * 1024 * 1024, signal).catch(() => null),
          session ? null : listSessions(signal)
        ]);
        if (signal.aborted) return;
        if (!geography && land) baseKey = null;
        geography = land;
        let data = markers;
        if (!bounds || follow) {
          const next = fit(raster, markers.bounds, tracks.tracks, follow, trail);
          if ((follow || markers.merged) && next.join() !== (bounds || world).join()) {
            data = await read(pointsURL + next.join(","), signal);
            if (signal.aborted) return;
          }
          bounds = next;
        }
        draw(data, tracks.tracks);
      } catch (error) {
        if (!signal.aborted) {
          overlay.replaceChildren();
          body.replaceChildren();
          note.textContent = "Map data not available. Refresh to try again.";
        }
      }
      if (options.follow && !signal.aborted) timer = setTimeout(syncVisibility, 2000);
    }

    function pause() {
      clearTimeout(timer);
      if (current) current.abort();
      viewer.cancel();
      baseKey = null;
    }

    function syncVisibility() {
      if (root.getClientRects && !root.getClientRects().length) pause();
      else refresh();
    }

    sessions.addEventListener("change", reset);
    layer.addEventListener("change", reset);
    provider.addEventListener("change", refresh);
    syncVisibility();
    return {
      refresh, syncVisibility, setTrail,
      clearTrail() { setTrail([]); },
      destroy() {
        destroyed = true;
        pause();
        panel.remove();
      }
    };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount, projection, fit };
  } else {
    const root = document.getElementById("geo-map-root");
    const panel = root && mount(root);
    window.CCGeoMap = { mount, syncVisibility() { if (panel) panel.syncVisibility(); } };
  }
})();
