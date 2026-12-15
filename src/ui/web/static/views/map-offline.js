window.CCViews = window.CCViews || {};
window.CCViews["map-offline"] = function (ctx) {
  "use strict";
  const { wireBtn } = ctx;

  // The Natural Earth outline ships with the app. Its first use costs
  // one same-origin request, so wait until the Offline maps tab opens.
  // The same geometry covers every area. Changing bounds needs no
  // network access or location reading.
  (function initMapOutline() {
    var svg = document.getElementById("mapo-svg");
    if (!svg || !window.CCMapOutline) return;
    var retry = document.getElementById("mapo-retry");
    var bboxIn = document.getElementById("mapo-bbox");
    var controls = [document.getElementById("mapo-area"), document.getElementById("mapo-reset"), bboxIn];
    var MAX_OUTLINE = 8 * 1024 * 1024;   // the bundled outline is ~245 KB; cap the body well above it
    var ctl = window.CCMapOutline.create({
      group: document.getElementById("mapo-paths"),
      status: document.getElementById("mapo-msg"),
      width: 1000, height: 380,
      load: function (signal) {
        return window.CCMapOutline.boundedLoad(fetch, "/api/maps/world-outline",
          { "X-CSRF-Token": window.CSRF_TOKEN || "" }, MAX_OUTLINE, signal);
      },
      setBusy: function (on) { svg.setAttribute("aria-busy", on ? "true" : "false"); },
      onState: function (state) {
        if (retry) retry.hidden = !(state === "error" || state === "unavailable");
        controls.forEach(function (el) { if (el) el.disabled = state === "loading"; });
      }
    });
    // Opening another map tab should not load the outline.
    var bar = document.querySelector('.view[data-view="map"] .subtabs');
    if (bar) bar.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (b && b.dataset.sub === "offline") ctl.open();
    });
    wireBtn("mapo-area", function () { ctl.area(window.CCMapOutline.parseBbox(bboxIn.value || "")); });
    wireBtn("mapo-reset", function () { bboxIn.value = ""; ctl.reset(); });
    wireBtn("mapo-retry", function () { ctl.retry(); });
  })();

  // ── MAP ▸ Offline maps ▸ Cached tiles mode ─────────────────────────────────
  // Show reads the local tile cache. Opening the tab or switching modes
  // needs no request, download or location fix. The renderer already
  // knows the providers. Only decoded images count as cache hits.
  // A 204 means a miss. HTTP, stream and decoding failures or a timeout
  // say nothing about whether the tile is cached. Stop, a mode change
  // or another Show cancels the current reads. Late results must leave
  // the next run's totals alone.
  (function initCachedTiles() {
    var view = document.getElementById("rt-view");
    if (!view) return;
    var R = window.CCMapRaster;
    var provSel = document.getElementById("rt-provider");
    var bboxIn = document.getElementById("rt-bbox");
    var msg = document.getElementById("rt-msg");
    var attr = document.getElementById("rt-attr");
    var coarseBtn = document.getElementById("mapo-mode-coarse");
    var rasterBtn = document.getElementById("mapo-mode-raster");
    var coarsePane = document.querySelector('.mapo-pane[data-mode="coarse"]');
    var rasterPane = document.querySelector('.mapo-pane[data-mode="raster"]');

    if (R && provSel && !provSel.options.length) {
      R.providerList().providers.forEach(function (p) {
        var o = document.createElement("option"); o.value = p.id; o.textContent = p.label; provSel.appendChild(o);
      });
      provSel.value = R.DEFAULT_PROVIDER;
    }

    var viewer = null, runToken = 0, tally = null, rasterLoader = null;
    var curLoad = function () { return Promise.resolve(null); };
    var lastShow = null, tileImgs = {}, refitting = false;   // stored plan + keyed images for resize refit

    // Wait for Show before binding the tile loader to the local route.
    // Changing the mode alone should never start a cache read.
    function loaderInstance() {
      if (rasterLoader) return rasterLoader;
      var L = window.CCMapRasterLoader;
      if (L && L.createLoader) rasterLoader = L.createLoader({});
      return rasterLoader;
    }

    function setMode(mode) {
      var raster = mode === "raster";
      if (rasterPane) rasterPane.hidden = !raster;
      if (coarsePane) coarsePane.hidden = raster;
      if (rasterBtn) { rasterBtn.classList.toggle("on", raster); rasterBtn.setAttribute("aria-pressed", raster ? "true" : "false"); }
      if (coarseBtn) { coarseBtn.classList.toggle("on", !raster); coarseBtn.setAttribute("aria-pressed", raster ? "false" : "true"); }
      if (!raster) stop();   // leaving the raster mode cancels any in-flight cache reads
    }
    wireBtn("mapo-mode-coarse", function () { setMode("coarse"); });
    wireBtn("mapo-mode-raster", function () { setMode("raster"); });   // only Show requests tiles

    function clearView() { while (view.firstChild) view.removeChild(view.firstChild); tileImgs = {}; }

    // Stop and mode changes can interrupt a cache read. In that case
    // replace the progress message so the pane won't still say it's
    // reading when the user returns. Preserve the totals of a completed
    // run, even if a cancelled request finishes late. When another Show
    // replaces the run, skip the stop message because the new request
    // supplies its own progress.
    function leaveStatus(t) {
      return (t && (t.cached + t.miss + t.error) < t.total) ? "Stopped." : null;
    }
    function stop(silent) {
      var m = leaveStatus(tally);
      runToken++;
      if (viewer) viewer.cancel();
      if (m && !silent) msg.textContent = m;
    }

    // Keep the area and zoom fixed on resize. That gives the same tile
    // keys, so the images already on screen can move without a fetch.
    // Before Show there is no plan to fit. A hidden pane measures zero,
    // which would distort the tiles on return. Wait for a visible size.
    // The images are absolutely positioned so moving them cannot resize
    // the observed container. The guard also prevents a nested refit
    // while the current one is adjusting the images.
    function refitGuard(show, w, h) { return !!(show && w > 0 && h > 0); }
    function refit() {
      var w = view.clientWidth, h = view.clientHeight;
      if (refitting || !R || !refitGuard(lastShow, w, h)) return;
      refitting = true;
      var plan = R.planView({ bbox: lastShow.bbox, viewport: { width: w, height: h }, provider: lastShow.provider, zoom: lastShow.zoom });
      if (plan && plan.ok) {
        for (var i = 0; i < plan.tiles.length; i++) {
          var t = plan.tiles[i], img = tileImgs[t.z + "/" + t.x + "/" + t.y];
          if (img) { img.style.left = t.px.left + "px"; img.style.top = t.px.top + "px"; img.style.width = t.px.size + "px"; img.style.height = t.px.size + "px"; }
        }
      }
      refitting = false;
    }
    if (typeof ResizeObserver !== "undefined") { try { new ResizeObserver(function () { refit(); }).observe(view); } catch (e) {} }

    function parseSWNE(text) {
      var parts = String(text || "").split(",");
      if (parts.length !== 4) return null;
      var nums = [];
      for (var i = 0; i < 4; i++) { var t = parts[i].trim(); if (!/^-?\d+(\.\d+)?$/.test(t)) return null; nums.push(Number(t)); }
      return nums;   // planView's validateBbox range/order-checks it
    }
    function planError(reason) {
      return reason === "invalid-bbox" ? "Enter S,W,N,E within range, with S<N and W<E."
        : reason === "too-many-tiles" ? "Area too large at this zoom — pick a smaller area."
        : reason === "unknown-provider" ? "Unknown provider."
        : "Cannot show this area (" + reason + ").";
    }

    // The viewer treats every missing URL as a blank square. Keep the
    // reason here so an unreadable tile doesn't count as a cache miss.
    // Only this run may change its totals. A stale completion can arrive
    // after a new Show has reset them, and a cancelled read tells us
    // nothing about the cache.
    function makeLoad(myRun) {
      var inst = loaderInstance();
      return function (provider, z, x, y, signal) {
        var call = (inst && inst.loadTile) ? inst.loadTile(provider, z, x, y, signal)
                                           : Promise.resolve({ status: "http-error", code: 0 });
        return Promise.resolve(call).then(function (res) {
          if (myRun !== runToken) return null;
          var s = res && res.status;
          if (s === "ok" && res.url) { tally.cached++; return res.url; }
          if (s === "aborted") return null;                               // cancellation, not miss/error
          if (s === "missing") tally.miss++; else tally.error++;          // http-error/too-large/decode/timeout/invalid
          return null;
        }, function () { if (myRun === runToken) tally.error++; return null; });   // defensive; loadTile shouldn't reject
      };
    }
    // Keep showing progress while any tile is outstanding. Only confirmed
    // misses can establish an empty cache for the area.
    function statusText(t) {
      var loaded = t.cached, total = t.total;
      if (total === 0) return "No tiles in this view.";
      var settled = t.cached + t.miss + t.error;
      if (settled < total) return "Reading cache… " + loaded + "/" + total + " so far.";   // still in progress
      if (loaded === total) return "Complete — all " + total + " tiles cached.";
      if (loaded > 0) {
        var extra = [];
        if (t.error) extra.push(t.error + " failed");
        if (t.miss) extra.push(t.miss + " not cached");
        return "Partial — " + loaded + " of " + total + " cached" + (extra.length ? " (" + extra.join(", ") + ")" : "") + ".";
      }
      if (t.error > 0) return "Could not load tiles (" + t.error + " failed) — press Show to retry.";
      return "No tiles cached for this area.";   // a genuine empty cache, distinct from all-error above
    }

    function show() {
      if (!R) { msg.textContent = "Offline raster map is unavailable."; return; }
      stop(true); clearView();
      var vp = { width: view.clientWidth || 800, height: view.clientHeight || 304 };
      var b = parseSWNE(bboxIn.value);
      var plan = R.planView({ bbox: b, viewport: vp, provider: provSel.value });
      if (!plan.ok) { msg.textContent = planError(plan.reason); attr.textContent = "—"; lastShow = null; return; }
      attr.textContent = plan.attribution + "  ·  z" + plan.zoom;
      lastShow = { bbox: b, provider: provSel.value, zoom: plan.zoom };   // remember area+zoom so a resize re-fits without fetching
      var myRun = ++runToken;
      tally = { cached: 0, miss: 0, error: 0, total: plan.tiles.length };
      curLoad = makeLoad(myRun);
      if (!viewer) viewer = R.createViewer({
        concurrency: 4,
        load: function (p, z, x, y, signal) { return curLoad(p, z, x, y, signal); },
        onTile: function (tile, url) {
          var img = document.createElement("img"); img.src = url; img.alt = "";
          img.style.left = tile.px.left + "px"; img.style.top = tile.px.top + "px";
          img.style.width = tile.px.size + "px"; img.style.height = tile.px.size + "px";
          view.appendChild(img);
          tileImgs[tile.z + "/" + tile.x + "/" + tile.y] = img;   // keyed so a resize can reposition it
          refit();   // the viewport may have changed while this tile was loading
        },
        onStatus: function () { msg.textContent = statusText(tally); }
      });
      msg.textContent = "Reading cache…";
      viewer.show(plan);
    }
    function reset() { stop(); clearView(); bboxIn.value = ""; msg.textContent = ""; attr.textContent = "—"; lastShow = null; }

    wireBtn("rt-show", show);
    wireBtn("rt-stop", function () { stop(); });   // stop() settles "Stopped." only if a load was in progress
    wireBtn("rt-reset", reset);
  })();
};
