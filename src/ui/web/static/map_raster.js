/* XYZ tiles use Web Mercator. The equirectangular projection used for
 * the outline and Flock overlay would put them at the wrong latitudes.
 *
 * Keep world size, tile size, zoom limits and latitude clipping in sync
 * with src/core/map_tiles.py. The cache and this view must agree on
 * the tile covering a point, including at the edge of the world.
 *
 * Planning needs no tile data. The viewer asks its loader for cached
 * images only, with a shared limit on outstanding reads. */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCMapRaster = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  // Keep these units and limits in sync with map_tiles.py.
  var TILE_SIZE = 256;
  var WORLD_PX = 40075016.0;          // web-mercator world square edge in the shared world_px plane
  var MIN_ZOOM = 0, MAX_ZOOM = 19;
  var MERC_LAT_LIMIT = 85.05112878;   // northern and southern edges of the square tile grid
  var DEFAULT_PROVIDER = "carto-dark";
  var MAX_TILES_PER_VIEW = 64;        // upper bound even for a caller with a larger budget

  // Provider IDs and attribution match PROVIDERS in map_tiles.py.
  // Only the backend knows the upstream URLs.
  var CARTO_ATTR = "© OpenStreetMap contributors © CARTO";
  var OSM_ATTR = "© OpenStreetMap contributors";
  var PROVIDERS = {
    "carto-dark": { id: "carto-dark", label: "CARTO Dark Matter", attribution: CARTO_ATTR, max_zoom: 19 },
    "carto-light": { id: "carto-light", label: "CARTO Positron", attribution: CARTO_ATTR, max_zoom: 19 },
    "carto-voyager": { id: "carto-voyager", label: "CARTO Voyager", attribution: CARTO_ATTR, max_zoom: 19 },
    "osm": { id: "osm", label: "OpenStreetMap", attribution: OSM_ATTR, max_zoom: 19 },
    "osm-de": { id: "osm-de", label: "OpenStreetMap (DE)", attribution: OSM_ATTR, max_zoom: 19 }
  };

  function finiteNum(n) { return typeof n === "number" && isFinite(n); }
  function isInt(n) { return finiteNum(n) && Math.floor(n) === n; }

  // The route returns 404 for unknown providers. Falling back to the
  // default as map_tiles.get_provider does would show the wrong cache.
  function getProvider(id) {
    if (typeof id !== "string") return null;
    var p = PROVIDERS[id.trim().toLowerCase()];
    return p || null;
  }
  function providerList() {
    return { default: DEFAULT_PROVIDER, providers: Object.keys(PROVIDERS).map(function (k) {
      var p = PROVIDERS[k]; return { id: p.id, label: p.label, attribution: p.attribution, max_zoom: p.max_zoom };
    }) };
  }

  // Use the same world coordinates at every zoom.
  function clampZoom(z, maxZoom) {
    if (maxZoom == null) maxZoom = MAX_ZOOM;
    return Math.max(MIN_ZOOM, Math.min(Math.trunc(z), maxZoom));
  }
  function clampMercLat(lat) { return Math.max(-MERC_LAT_LIMIT, Math.min(MERC_LAT_LIMIT, lat)); }

  // Normalized web-mercator of (lat, lon) scaled into [0, WORLD_PX]. y grows south (north at top).
  function lonLatToWorld(lat, lon) {
    var la = clampMercLat(lat), latRad = la * Math.PI / 180;
    var nx = (lon + 180) / 360;
    var ny = (1 - Math.asinh(Math.tan(latRad)) / Math.PI) / 2;
    return [nx * WORLD_PX, ny * WORLD_PX];
  }
  // Fractional tile coords at zoom z (integer part = tile index). Same formula as lonlat_to_tile_frac.
  function lonLatToTileFrac(lat, lon, z) {
    z = clampZoom(z);
    var n = Math.pow(2, z), la = clampMercLat(lat), latRad = la * Math.PI / 180;
    return [(lon + 180) / 360 * n, (1 - Math.asinh(Math.tan(latRad)) / Math.PI) / 2 * n];
  }
  function tileXY(lat, lon, z) {
    z = clampZoom(z);
    var n = Math.pow(2, z), f = lonLatToTileFrac(lat, lon, z);
    return [Math.min(n - 1, Math.max(0, Math.floor(f[0]))), Math.min(n - 1, Math.max(0, Math.floor(f[1])))];
  }
  function tileWorldRect(x, y, z) {
    z = clampZoom(z);
    var size = WORLD_PX / Math.pow(2, z);
    return { wx: x * size, wy: y * size, size: size };
  }
  function zoomForWorldPerPx(worldPerPx, maxZoom) {
    if (maxZoom == null) maxZoom = MAX_ZOOM;
    if (!(worldPerPx > 0) || !isFinite(worldPerPx)) return clampZoom(maxZoom, maxZoom);
    return clampZoom(Math.round(Math.log2(WORLD_PX / (TILE_SIZE * worldPerPx))), maxZoom);
  }

  function clampIdx(i, n) { return Math.max(0, Math.min(n - 1, i)); }
  // Inclusive range so we can check the tile budget before allocating the list.
  function tileRange(wx0, wy0, wx1, wy1, z) {
    var n = Math.pow(2, z), size = WORLD_PX / n;
    var lox = Math.min(wx0, wx1), hix = Math.max(wx0, wx1);
    var loy = Math.min(wy0, wy1), hiy = Math.max(wy0, wy1);
    var x0 = clampIdx(Math.floor(lox / size), n), x1 = clampIdx(Math.floor(hix / size), n);
    var y0 = clampIdx(Math.floor(loy / size), n), y1 = clampIdx(Math.floor(hiy / size), n);
    return { x0: x0, x1: x1, y0: y0, y1: y1, nx: x1 - x0 + 1, ny: y1 - y0 + 1 };
  }

  // Bounds are geographic degrees in south, west, north, east order.
  // Reject wrapping boxes. Only the projection clips polar latitudes.
  function validateBbox(b) {
    if (!Array.isArray(b) || b.length !== 4 || !b.every(finiteNum)) return null;
    var s = b[0], w = b[1], n = b[2], e = b[3];
    if (s < -90 || n > 90 || w < -180 || e > 180) return null;
    if (!(s < n) || !(w < e)) return null;
    return [s, w, n, e];
  }

  // Count tiles before enumerating them. An explicit zoom is part of
  // the request, so an oversized plan must fail with "too-many-tiles".
  // With automatic zoom we can back off until the plan fits. Each tile
  // has an XYZ cache key and a pixel rectangle relative to the viewport.
  // The provider supplies the attribution for the whole plan.
  function planView(opts) {
    opts = opts || {};
    // Callers can lower the 64-tile limit. Reject fractional or empty
    // budgets so even the lowest zoom has room for a tile.
    var maxTiles = MAX_TILES_PER_VIEW;
    if (opts.maxTiles != null) {
      if (!isInt(opts.maxTiles) || opts.maxTiles < 1) return { ok: false, reason: "invalid-max-tiles" };
      maxTiles = Math.min(opts.maxTiles, MAX_TILES_PER_VIEW);
    }
    var prov = getProvider(opts.provider || DEFAULT_PROVIDER);
    if (!prov) return { ok: false, reason: "unknown-provider" };
    var vp = opts.viewport;
    if (!vp || !(vp.width > 0) || !(vp.height > 0) || !finiteNum(vp.width) || !finiteNum(vp.height)) {
      return { ok: false, reason: "invalid-viewport" };
    }
    var b = validateBbox(opts.bbox);
    if (!b) return { ok: false, reason: "invalid-bbox" };
    // The zoom ceiling is an integer, so a fractional maxZoom can never yield a fractional planned zoom.
    var maxZoom = Math.floor(Math.min(finiteNum(opts.maxZoom) ? opts.maxZoom : prov.max_zoom, prov.max_zoom));

    var sw = lonLatToWorld(b[0], b[1]), ne = lonLatToWorld(b[2], b[3]);
    var wx0 = Math.min(sw[0], ne[0]), wx1 = Math.max(sw[0], ne[0]);
    var wy0 = Math.min(sw[1], ne[1]), wy1 = Math.max(sw[1], ne[1]);
    var worldW = wx1 - wx0, worldH = wy1 - wy0;
    if (!(worldW > 0) || !(worldH > 0)) return { ok: false, reason: "degenerate-bbox" };

    var z;
    if (opts.zoom != null) {
      if (!isInt(opts.zoom) || opts.zoom < MIN_ZOOM || opts.zoom > maxZoom) return { ok: false, reason: "invalid-zoom" };
      z = opts.zoom;
      var r = tileRange(wx0, wy0, wx1, wy1, z);
      if (r.nx * r.ny > maxTiles) return { ok: false, reason: "too-many-tiles" };
    } else {
      var worldPerPx = Math.max(worldW / vp.width, worldH / vp.height);
      z = zoomForWorldPerPx(worldPerPx, maxZoom);
      while (z > MIN_ZOOM) {                       // count without allocating tiles at the higher zooms
        var rr = tileRange(wx0, wy0, wx1, wy1, z);
        if (rr.nx * rr.ny <= maxTiles) break;
        z--;
      }
    }

    // A single scale keeps tiles square. Fit the whole area to the
    // available space and split the spare room between opposite margins.
    var scale = Math.min(vp.width / worldW, vp.height / worldH);
    var offX = (vp.width - worldW * scale) / 2, offY = (vp.height - worldH * scale) / 2;
    var range = tileRange(wx0, wy0, wx1, wy1, z);
    var tiles = [];
    for (var x = range.x0; x <= range.x1; x++) {
      for (var y = range.y0; y <= range.y1; y++) {
        var t = tileWorldRect(x, y, z);
        tiles.push({ z: z, x: x, y: y, px: {
          left: round2(offX + (t.wx - wx0) * scale), top: round2(offY + (t.wy - wy0) * scale), size: round2(t.size * scale)
        } });
      }
    }
    // The selected area's pixel rectangle (for corner verification and the preview's area outline).
    var area = { left: round2(offX), top: round2(offY), width: round2(worldW * scale), height: round2(worldH * scale) };
    return { ok: true, provider: prov.id, attribution: prov.attribution, zoom: z,
             worldRect: { wx0: wx0, wy0: wy0, wx1: wx1, wy1: wy1 }, area: area, tiles: tiles };
  }
  function round2(v) { return Math.round(v * 100) / 100; }

  // A cache miss leaves a blank square. The viewer tries each tile once
  // and never downloads a replacement. The loader returns a URL or null.
  // The concurrency limit covers all runs of this viewer. Cancelling
  // resolves show() immediately, but the loader can take longer to stop.
  // Keep each slot occupied until its promise settles, even if a new
  // plan is already visible. Only the current run can draw tiles or
  // change the counts behind the final status. Empty, partial and
  // complete describe how many tiles the viewer could draw.
  function createViewer(opts) {
    var load = opts.load, cap = Math.max(1, Math.min(opts.concurrency || 4, 4));
    var onTile = opts.onTile || function () {}, onStatus = opts.onStatus || function () {};
    var makeAbort = opts.abortController ||
      (typeof AbortController !== "undefined" ? function () { return new AbortController(); }
                                              : function () { return { abort: function () {}, signal: undefined }; });
    var run = 0, current = null;
    var active = 0;      // includes cancelled loads still settling
    var inflight = [];   // one controller per occupied slot

    function emit(ctl, state) { onStatus({ state: state, total: ctl.total, loaded: ctl.loaded, missing: ctl.missing, pending: ctl.total - ctl.loaded - ctl.missing }); }
    function termState(ctl) { return ctl.loaded === 0 ? "empty" : (ctl.loaded < ctl.total ? "partial" : "complete"); }
    function drop(ab) { var k = inflight.indexOf(ab); if (k >= 0) inflight.splice(k, 1); active--; }

    function settle(ctl) {
      if (ctl.done) return;
      if (ctl.my !== run) { ctl.finish(false); return; }                 // superseded -> resolve cancelled
      if (ctl.loaded + ctl.missing === ctl.total) ctl.finish(true, termState(ctl));
    }
    function schedule() {                                                // a previous run may still hold slots
      var ctl = current;
      if (!ctl || ctl.done) return;
      while (active < cap && ctl.i < ctl.total) launch(ctl, ctl.tiles[ctl.i++]);
    }
    function launch(ctl, tile) {
      var ab = makeAbort(); inflight.push(ab); active++;
      var myRun = ctl.my;
      Promise.resolve().then(function () { return load(ctl.provider, tile.z, tile.x, tile.y, ab.signal); })
        .then(function (url) {
          drop(ab);
          if (myRun === run && !ctl.done) {
            if (url) { ctl.loaded++; onTile(tile, url); } else { ctl.missing++; }
            if (ctl.loaded + ctl.missing < ctl.total) emit(ctl, "partial");
          }
          settle(ctl); schedule();
        }, function () {
          drop(ab);
          if (myRun === run && !ctl.done) ctl.missing++;                 // failed/aborted load = blank; never retried
          settle(ctl); schedule();
        });
    }
    function supersede() {                                               // abort can outlive the show() promise
      if (current && !current.done) current.finish(false);
      for (var k = 0; k < inflight.length; k++) { try { inflight[k].abort(); } catch (e) {} }
    }

    function show(plan) {
      run++; supersede();
      var tiles = (plan && plan.ok && Array.isArray(plan.tiles)) ? plan.tiles : [];
      var ctl = { my: run, done: false, loaded: 0, missing: 0, i: 0, tiles: tiles, total: tiles.length, provider: plan && plan.provider };
      current = ctl;
      return new Promise(function (resolve) {
        ctl.finish = function (report, state) {                          // resolve exactly once; report=false => cancelled
          if (ctl.done) return; ctl.done = true;
          if (report) emit(ctl, state);
          resolve({ run: ctl.my, total: ctl.total, loaded: ctl.loaded, missing: ctl.missing, cancelled: !report });
        };
        if (ctl.total === 0) { ctl.finish(true, "empty"); return; }
        emit(ctl, "loading");
        schedule();
      });
    }
    function cancel() { run++; supersede(); }
    return { show: show, cancel: cancel, activeRun: function () { return run; }, outstanding: function () { return active; } };
  }

  return {
    TILE_SIZE: TILE_SIZE, WORLD_PX: WORLD_PX, MIN_ZOOM: MIN_ZOOM, MAX_ZOOM: MAX_ZOOM,
    MERC_LAT_LIMIT: MERC_LAT_LIMIT, DEFAULT_PROVIDER: DEFAULT_PROVIDER, MAX_TILES_PER_VIEW: MAX_TILES_PER_VIEW,
    getProvider: getProvider, providerList: providerList,
    clampZoom: clampZoom, lonLatToWorld: lonLatToWorld, lonLatToTileFrac: lonLatToTileFrac,
    tileXY: tileXY, tileWorldRect: tileWorldRect, zoomForWorldPerPx: zoomForWorldPerPx,
    tileRange: tileRange, validateBbox: validateBbox, planView: planView, createViewer: createViewer
  };
});
