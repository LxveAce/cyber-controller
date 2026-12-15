(function () {
  "use strict";

  const width = 720, height = 480;
  const world = [-90, -180, 90, 180];
  const labels = { wifi: "Wi-Fi", ble: "BLE", bt: "Bluetooth", aircraft: "Aircraft", mesh: "Mesh", alert: "Alerts" };

  function gpsStatus(g) {
    if (!g) return "unavailable";
    if (g.stale) return "stale fix · " + g.age_s + " s old";
    if (!g.has_fix) return "no fix";
    const source = g.port + " · " + g.age_s + " s old";
    if (g.sure === true) return source + " · sure fix";
    return source + " · uncertain fix" + (g.why ? ". " + g.why : "");
  }

  function driveGps(position) {
    if (!position) return null;
    const { source, usable, reason, age_seconds, latitude, longitude, sure } = position;
    if (!usable || !position.valid) {
      return { has_fix: false, reason: [source, reason?.replaceAll("_", " ")].filter(Boolean).join(" · ") };
    }
    return {
      has_fix: true, port: source, sure,
      age_s: Math.round(age_seconds * 10) / 10, lat: latitude, lon: longitude
    };
  }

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
    let bounds, view, selected, current, baseKey, geography, timer, gpsTimer, destroyed = false;
    let preview = null;
    let trail = [];
    let follow = options.follow;

    function el(tag, text) {
      const node = document.createElement(tag);
      if (text != null) node.textContent = text;
      return node;
    }
    function svg(tag, className) {
      const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
      if (className) node.setAttribute("class", className);
      return node;
    }
    function line(x1, y1, x2, y2) {
      const node = svg("line");
      node.setAttribute("x1", x1);
      node.setAttribute("y1", y1);
      node.setAttribute("x2", x2);
      node.setAttribute("y2", y2);
      return node;
    }
    function circle([cx, cy], radius, className) {
      const node = svg("circle", className);
      node.setAttribute("cx", cx);
      node.setAttribute("cy", cy);
      node.setAttribute("r", radius);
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

    const canvas = svg("svg");
    canvas.setAttribute("viewBox", "0 0 720 480");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Session positions and GPS tracks");
    const base = svg("g"), tiles = svg("g"), overlay = svg("g"), scale = svg("g");
    const trailLayer = svg("g", "geo-trail");
    trailLayer.setAttribute("pointer-events", "none");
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
    const gps = options.liveGps ? el("div") : null;
    let source, center, gpsLabel, liveFix, liveMarker;
    if (gps) {
      gps.className = "field-row";
      source = select("Map GPS source");
      choice(source, "board", "Connected board");
      choice(source, "drive", "Drive GPS");
      choice(source, "off", "Off");
      source.addEventListener("change", refresh);
      center = button("Center on GPS", () => {
        if (!liveFix) return;
        bounds = fit(raster, null, [], true, [liveFix]);
        refresh();
      });
      center.disabled = true;
      gpsLabel = el("span", "GPS: checking…");
      gpsLabel.className = "field-state";
      const label = el("label", "Map GPS source ");
      label.appendChild(source);
      gps.append(label, center, gpsLabel);
      controls.appendChild(gps);
    }
    panel.append(controls, note, layout, credit);
    root.appendChild(panel);

    function onTile(tile, url) {
      const { left, top, size } = tile.px;
      const box = svg("foreignObject");
      box.setAttribute("x", left);
      box.setAttribute("y", top);
      box.setAttribute("width", size);
      box.setAttribute("height", size);
      const img = document.createElement("img");
      img.alt = "";
      img.src = url;
      box.appendChild(img);
      tiles.appendChild(box);
    }

    const viewer = raster.createViewer({ load: window.CCMapRasterLoader.createLoader().viewerLoad, onTile });

    function path(coords, xy, className) {
      let d = "", prev;
      for (const [lon, lat] of coords) {
        if (!Number.isFinite(lat) || !Number.isFinite(lon)) continue;
        const [x, y] = xy(lat, lon);
        d += (Math.abs(prev - lon) <= 180 ? "L" : "M") + x.toFixed(2) + " " + y.toFixed(2);
        prev = lon;
      }
      const node = svg("path", className);
      node.setAttribute("d", d);
      return node;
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
        base.appendChild(line(x, 0, x, height));
      }
      const first = Math.ceil(Math.max(s, -raster.MERC_LAT_LIMIT) / step);
      for (let lat = first * step; lat <= Math.min(n, raster.MERC_LAT_LIMIT); lat += step) {
        const y = xy(lat, 0)[1];
        base.appendChild(line(0, y, width, y));
      }
      for (const feature of geography?.features || []) {
        const g = feature.geometry;
        const polygons = g?.type === "Polygon" ? [g.coordinates] : g?.type === "MultiPolygon" ? g.coordinates : [];
        for (const polygon of polygons) {
          for (const ring of polygon) base.appendChild(path(ring, xy));
        }
      }
      const unit = Math.pow(10, Math.floor(Math.log10(meters * 110)));
      const distance = Math.floor(meters * 110 / unit) * unit;
      const text = svg("text");
      text.setAttribute("x", 16);
      text.setAttribute("y", 450);
      text.textContent = distance >= 1000 ? distance / 1000 + " km" : distance + " m";
      scale.append(text, line(16, 460, 16 + distance / meters, 460));
      credit.textContent = plan.attribution + (geography ? " · Natural Earth outline" : " · Outline unavailable");
      viewer.show(plan);
    }

    function drawTrail() {
      trailLayer.replaceChildren();
      if (!view || !trail.length) return;
      const coords = trail.map(p => [p.lon, p.lat]);
      trailLayer.appendChild(path(coords, view.xy));
      for (const { lat, lon, level } of trail) {
        trailLayer.appendChild(circle(view.xy(lat, lon), 3 + level));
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
        overlay.appendChild(path(coords, view.xy, "geo-track"));
        const last = route.points[route.points.length - 1];
        overlay.appendChild(circle(view.xy(last.lat, last.lon), 4, "geo-fix"));
        const row = el("tr");
        row.append(el("td", "GPS"), el("td", route.session), el("td", position(last)), el("td", route.total));
        body.appendChild(row);
      }
      for (const point of data.points) {
        const dot = circle(view.xy(point.lat, point.lon), point.count > 1 ? 7 : 5, "geo-dot");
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
      drawGps();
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

    function showPreview(data) {
      preview = data;
      sessions.hidden = layer.hidden = Boolean(data);
      if (gps) gps.hidden = Boolean(data);
      canvas.setAttribute("aria-label", data ? "Local survey and trail" : "Session positions and GPS tracks");
      overlay.replaceChildren();
      body.replaceChildren();
      reset();
    }

    async function read(url, signal) {
      const response = await window.fetch(url, { signal });
      if (!response.ok) throw new Error("Map data not available");
      return response.json();
    }

    async function listSessions(signal) {
      const rows = [];
      let cursor = 0;
      while (!signal.aborted) {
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

    function hidden() {
      return (gps && document.hidden) || (root.getClientRects && !root.getClientRects().length);
    }

    function drawGps() {
      liveMarker?.remove();
      if (!liveFix || !view) return;
      liveMarker = circle(view.xy(liveFix.lat, liveFix.lon), 8, "geo-fix");
      liveMarker.setAttribute("pointer-events", "none");
      liveMarker.appendChild(svg("title")).textContent = "Live GPS";
      overlay.appendChild(liveMarker);
    }

    function showGps(fix, status) {
      liveFix = fix?.has_fix && !fix.stale && fix.sure === true &&
        Number.isFinite(fix.lat) && Math.abs(fix.lat) <= 90 &&
        Number.isFinite(fix.lon) && Math.abs(fix.lon) <= 180 ? fix : null;
      center.disabled = !liveFix;
      gpsLabel.textContent = "GPS: " + status;
      drawGps();
    }

    async function refreshGps(signal) {
      if (signal.aborted || hidden()) return;
      const fix = await (source.value === "drive"
        ? read("/api/drive/state", signal).then(data => driveGps(data.position))
        : read("/api/gps", signal)).catch(() => null);
      if (signal.aborted || hidden()) return;
      showGps(fix, fix?.reason || gpsStatus(fix));
      gpsTimer = setTimeout(() => refreshGps(signal), 5000);
    }

    async function refresh() {
      if (destroyed) return;
      if (hidden()) return pause();
      clearTimeout(timer);
      clearTimeout(gpsTimer);
      if (current) current.abort();
      current = new AbortController();
      const signal = current.signal;
      if (gps) {
        const enabled = !preview && source.value !== "off";
        showGps(null, enabled ? "checking…" : "off");
        if (enabled) refreshGps(signal);
      }
      if (!bounds) note.textContent = "Loading map…";
      try {
        const id = encodeURIComponent(session || sessions.value);
        const filter = encodeURIComponent(layer.value || kinds.join(","));
        const pointsURL = "/api/geo/points?session=" + id + "&kinds=" + filter + "&bbox=";
        const [markers, tracks, land] = await Promise.all([
          preview ? null : read(pointsURL + (bounds || world).join(","), signal),
          preview ? null : read("/api/geo/tracks?session=" + id, signal),
          geography || outline.boundedLoad(window.fetch.bind(window), "/api/maps/world-outline", {},
            8 * 1024 * 1024, signal).catch(() => null),
          session || preview ? null : listSessions(signal)
        ]);
        if (signal.aborted) return;
        if (!geography && land) baseKey = null;
        geography = land;
        if (preview) {
          if (!bounds) bounds = fit(raster, null, preview.tracks, false, preview.points);
          const [s, w, n, e] = bounds;
          const points = preview.points.filter(p => p.lat >= s && p.lat <= n && p.lon >= w && p.lon <= e);
          draw({ points, merged: 0 }, preview.tracks);
          return;
        }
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
      clearTimeout(gpsTimer);
      if (current) current.abort();
      viewer.cancel();
      baseKey = null;
      if (gps) {
        showGps(null, "paused");
        selected = view = geography = null;
        for (const node of [base, tiles, overlay, scale, body]) node.replaceChildren();
      }
    }

    function syncVisibility() {
      if (hidden()) pause();
      else refresh();
    }

    if (gps) document.addEventListener("visibilitychange", syncVisibility);
    sessions.addEventListener("change", reset);
    layer.addEventListener("change", reset);
    provider.addEventListener("change", refresh);
    syncVisibility();
    return {
      refresh, syncVisibility, setTrail, showPreview,
      clearTrail() { setTrail([]); },
      destroy() {
        destroyed = true;
        pause();
        if (gps) document.removeEventListener("visibilitychange", syncVisibility);
        panel.remove();
      }
    };
  }

  if (typeof module === "object" && module.exports) {
    module.exports = { mount, projection, fit, gpsStatus };
  } else {
    const root = document.getElementById("geo-map-root");
    const panel = root && mount(root, { liveGps: true });
    function stopHiddenFollow() {
      const follow = document.getElementById("flock-follow");
      if (follow?.getAttribute("aria-pressed") === "true" &&
          (document.hidden || !follow.getClientRects().length)) follow.click();
    }
    document.addEventListener("visibilitychange", stopHiddenFollow);
    window.CCGeoMap = {
      mount, gpsStatus,
      syncVisibility() {
        stopHiddenFollow();
        if (panel) panel.syncVisibility();
      },
      preview(data) { if (panel) panel.showPreview(data); }
    };
  }
})();
