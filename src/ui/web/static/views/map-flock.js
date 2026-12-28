window.CCViews = window.CCViews || {};
window.CCViews["map-flock"] = function (ctx) {
  "use strict";
  const { getJSON } = ctx;

  // Camera imports require a user action and are for awareness only.
  function initFlock() {
    var input = document.getElementById("flock-bbox");
    var btn = document.getElementById("flock-load");
    var msg = document.getElementById("flock-msg");
    var count = document.getElementById("flock-count");
    var attr = document.getElementById("flock-attr");
    var markers = document.getElementById("flock-markers");
    if (!btn || !markers) return;
    var SVGNS = "http://www.w3.org/2000/svg";
    // Moves on each time Follow GPS goes on or off. An answer asked for before that is not shown.
    var generation = 0;

    function render(cams, bbox, you) {
      while (markers.firstChild) markers.removeChild(markers.firstChild);
      var s = bbox[0], w = bbox[1], n = bbox[2], e = bbox[3];
      var lonSpan = (e - w) || 1e-6, latSpan = (n - s) || 1e-6;
      var toXY = function (lat, lon) { return [((lon - w) / lonSpan) * 1000, (1 - (lat - s) / latSpan) * 380]; };
      cams.forEach(function (c) {
        var p = toXY(c.lat, c.lon);
        var halo = document.createElementNS(SVGNS, "circle");
        halo.setAttribute("cx", p[0]); halo.setAttribute("cy", p[1]); halo.setAttribute("r", 14);
        halo.setAttribute("fill", "#f85149"); halo.setAttribute("opacity", "0.12");
        var dot = document.createElementNS(SVGNS, "circle");
        dot.setAttribute("cx", p[0]); dot.setAttribute("cy", p[1]); dot.setAttribute("r", 4.5);
        dot.setAttribute("fill", "#f85149");
        if (c.label) { var t = document.createElementNS(SVGNS, "title"); t.textContent = c.label; dot.appendChild(t); }
        markers.appendChild(halo); markers.appendChild(dot);
      });
      if (you) {   // the operator's own position (centered), drawn last so it sits on top
        var yp = toXY(you.lat, you.lon);
        var yr = document.createElementNS(SVGNS, "circle");
        yr.setAttribute("cx", yp[0]); yr.setAttribute("cy", yp[1]); yr.setAttribute("r", 16);
        yr.setAttribute("fill", "var(--acc)"); yr.setAttribute("opacity", "0.18");
        var yd = document.createElementNS(SVGNS, "circle");
        yd.setAttribute("cx", yp[0]); yd.setAttribute("cy", yp[1]); yd.setAttribute("r", 5);
        yd.setAttribute("fill", "var(--acc)"); yd.setAttribute("stroke", "#fff"); yd.setAttribute("stroke-width", "1.5");
        var yt = document.createElementNS(SVGNS, "title"); yt.textContent = "you"; yd.appendChild(yt);
        markers.appendChild(yr); markers.appendChild(yd);
      }
    }
    // 502 is the server's own failure to reach OpenStreetMap. A 400 with no words has no reason to show.
    function whyFailed(err) {
      if (typeof err === "string") return err;
      if (err === 401 || err === 403) return "Sign in again to import cameras.";
      if (typeof err === "number" && err !== 400 && err !== 502) return "import failed (HTTP " + err + ")";
      return "import failed (offline or rate-limited)";
    }
    function importFailed(err) {
      msg.style.color = "var(--red)";
      msg.textContent = whyFailed(err);
    }
    btn.addEventListener("click", function () {
      var raw = (input.value || "").trim();
      if (raw.split(",").length !== 4) { msg.textContent = "enter S,W,N,E"; msg.style.color = "var(--red)"; return; }
      msg.style.color = "var(--dim)"; msg.textContent = "importing from OpenStreetMap…";
      btn.disabled = true;
      var run = generation;
      getJSON("/api/flock?bbox=" + encodeURIComponent(raw)).then(function (d) {
        if (run !== generation) return;
        var bbox = raw.split(",").map(Number);
        render(d.cameras || [], bbox);
        if (count) count.textContent = d.count + " ALPR cameras";
        msg.textContent = d.count ? "" : "no ALPR cameras in that area";
        if (attr) attr.textContent = d.attribution || "";
      }).catch(function (err) { if (run === generation) importFailed(err); })
        .then(function () { if (run === generation) btn.disabled = false; });
    });

    // Follow the device GPS with a roughly 4 km window. Waiting for
    // about 800 m of travel avoids fetching again on small position
    // changes. Keep recent windows for the return trip and drop distant
    // ones so a long drive cannot grow the cache indefinitely.
    var followBtn = document.getElementById("flock-follow");
    var gpsLabel = document.getElementById("flock-gps");
    var FETCH_HALF = 0.02, VIEW_HALF = 0.009, REFETCH = 0.008, EVICT = 0.05, MAX_CACHE = 8;
    var following = false, pollTimer = null, cache = new Map(), lastFetch = null, curPos = null, fetching = false;
    var keyOf = function (lat, lon) { return lat.toFixed(3) + "," + lon.toFixed(3); };

    // Longitude 180 and -180 are one line. A place just over it is a few metres away, not 360 degrees.
    function beside(lon, other) {
      return other - lon > 180 ? other - 360 : lon - other > 180 ? other + 360 : other;
    }

    // The server takes a box only within 90 and 180 degrees, so one over the 180 line is two.
    function boxesAround(lat, lon) {
      var s = Math.max(lat - FETCH_HALF, -90), n = Math.min(lat + FETCH_HALF, 90);
      var w = lon - FETCH_HALF, e = lon + FETCH_HALF;
      if (w < -180) return [[s, w + 360, n, 180], [s, -180, n, e]];
      if (e > 180) return [[s, w, n, 180], [s, -180, n, e - 360]];
      return [[s, w, n, e]];
    }

    function evict(lat, lon) {   // cap the cache even if several windows are still nearby
      cache.forEach(function (v, k) {
        if (Math.abs(v.lat - lat) > EVICT || Math.abs(beside(lon, v.lon) - lon) > EVICT) cache.delete(k);
      });
      while (cache.size > MAX_CACHE) {
        var fk = null, fd = -1;
        cache.forEach(function (v, k) {
          var d = Math.abs(v.lat - lat) + Math.abs(beside(lon, v.lon) - lon);
          if (d > fd) { fd = d; fk = k; }
        });
        if (fk) cache.delete(fk); else break;
      }
    }

    function renderFollow() {
      if (!curPos) return;
      var lat = curPos.lat, lon = curPos.lon;
      var view = [lat - VIEW_HALF, lon - VIEW_HALF, lat + VIEW_HALF, lon + VIEW_HALF];
      var seen = {}, cams = [];
      cache.forEach(function (v) {
        v.cams.forEach(function (c) {
          var at = beside(lon, c.lon);
          if (c.lat >= view[0] && c.lat <= view[2] && at >= view[1] && at <= view[3]) {
            var k = c.lat.toFixed(6) + "," + at.toFixed(6);
            if (!seen[k]) { seen[k] = 1; cams.push({ lat: c.lat, lon: at, label: c.label }); }
          }
        });
      });
      render(cams, view, curPos);
      if (count) count.textContent = cams.length + " ALPR nearby";
      if (attr) attr.textContent = "";
    }

    function fetchAround(lat, lon) {
      var run = generation;
      if (fetching) return;
      fetching = true;
      Promise.all(boxesAround(lat, lon).map(function (box) {
        return getJSON("/api/flock?bbox=" + encodeURIComponent(box.join(",")));
      })).then(function (parts) {
        if (run !== generation) return;
        msg.textContent = "";
        var cams = [];
        parts.forEach(function (d) { cams = cams.concat(d.cameras || []); });
        cache.set(keyOf(lat, lon), { lat: lat, lon: lon, cams: cams });
        lastFetch = { lat: lat, lon: lon };
        evict(lat, lon);
        renderFollow();
      }).catch(function (err) { if (run === generation) importFailed(err); })
        .then(function () { if (run === generation) fetching = false; });
    }

    function gpsTick() {
      var run = generation;
      getJSON("/api/gps").then(function (g) {
        if (run !== generation) return;
        if (!g.has_fix) {
          gpsLabel.textContent = g.stale ? "GPS: fix lost" : "GPS: waiting for a fix…";
          return;
        }
        curPos = { lat: g.lat, lon: g.lon };
        gpsLabel.textContent = "GPS: " + g.lat.toFixed(4) + ", " + g.lon.toFixed(4) + " · " + (g.sats || 0) + " sat";
        var moved = !lastFetch || Math.abs(g.lat - lastFetch.lat) > REFETCH || Math.abs(beside(g.lon, lastFetch.lon) - g.lon) > REFETCH;
        if (moved) fetchAround(g.lat, g.lon); else { msg.textContent = ""; renderFollow(); }
      }).catch(function () {
        if (run !== generation) return;
        gpsLabel.textContent = "GPS: unavailable";
      });
    }

    if (followBtn) followBtn.addEventListener("click", function () {
      generation++;
      fetching = false;
      following = !following;
      followBtn.setAttribute("aria-pressed", String(following));
      followBtn.classList.toggle("acc", following);
      msg.textContent = "";
      if (following) {
        if (input) input.disabled = true;
        if (btn) btn.disabled = true;
        gpsTick();
        pollTimer = setInterval(gpsTick, 4000);
      } else {
        if (pollTimer) clearInterval(pollTimer);
        pollTimer = null; cache.clear(); lastFetch = null; curPos = null;
        if (input) input.disabled = false;
        if (btn) btn.disabled = false;
        gpsLabel.textContent = "GPS: no device";
      }
    });
  }
  initFlock();
};
