/* A tile read stays on this origin.
 *
 * GET /api/map-tiles/<provider>/<z>/<x>/<y>.png reads the local cache
 * once. Only the separate Download button asks the app to fill gaps.
 * The suffix is fixed even when the cached image is a JPEG.
 *
 * loadTile resolves with a status so callers can distinguish missing
 * tiles from failures even though both leave a blank square.
 *
 *   ok             A PNG or JPEG decoded. The result includes url and mime.
 *   missing        The cache returned 204.
 *   http-error     The code is the HTTP status, or 0 for transport failure.
 *   too-large      Keeping the next chunk would exceed the byte limit.
 *   read-error     The body stream failed during a read.
 *   decode-error   The bytes did not yield a usable image.
 *   timeout        The deadline covers headers, body and image decoding.
 *   aborted        The caller cancelled the read.
 *   invalid        Bad provider or coordinates. No request went out.
 *
 * The page allows data: images but blocks blob: URLs. Check the signature
 * before building the data URL and count a hit only after decoding it.
 *
 * readBoundedResp releases the reader even on abort or a failed read.
 * A read failure should reach the caller without waiting for the timeout.
 * The shared abort signal lets loadTile stop a pending read while it
 * clears the timer, removes the listener and cancels the decoder.
 * A response arriving after that still needs its body cancelled.
 *
 * maxBytes limits the encoded chunks we keep. The stream can hand us
 * a larger chunk, which we reject without appending it. Browser memory
 * also includes the joined buffer, the base64 URL (about a third larger
 * than the encoded image) and the decoded bitmap.
 *
 * Callers can shorten the deadline or lower the 1 MiB limit per tile.
 * The upper bounds are DEFAULT_DEADLINE_MS and MAX_TILE_BYTES. */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCMapRasterLoader = factory(root);
})(typeof globalThis !== "undefined" ? globalThis : this, function (root) {
  "use strict";

  var MIN_ZOOM = 0, MAX_ZOOM = 19;
  var MAX_TILE_BYTES = 1024 * 1024;          // 1 MiB per-tile ceiling (matches the backend route)
  var DEFAULT_DEADLINE_MS = 15000;           // covers headers + body + decode; also the override ceiling
  // Keep IDs in sync with map_tiles.py. Reject unknown names before
  // building a URL even though the server would return 404.
  var KNOWN_PROVIDERS = ["carto-dark", "carto-light", "carto-voyager", "osm", "osm-de"];
  var displayed = null;

  function bindDownloads(doc, raster) {
    const byId = id => doc.getElementById(id);
    const review = byId("rt-review"), download = byId("rt-download");
    if (!review || !download || !raster || !root.CCMapOutline) return;
    const view = byId("rt-view"), provider = byId("rt-provider"), area = byId("rt-bbox");
    const message = byId("rt-review-msg"), show = byId("rt-show");
    const coarse = doc.querySelector('.mapo-pane[data-mode="coarse"]');

    function clearReview() {
      displayed = null;
      review.disabled = true;
      download.hidden = download.disabled = true;
      message.textContent = "";
      byId("rt-result").textContent = "";
    }

    function showRaster() {
      clearReview();
      byId("rt-map").hidden = false;
      coarse.hidden = true;
    }

    area.addEventListener("input", clearReview);
    provider.addEventListener("change", clearReview);
    byId("rt-stop").addEventListener("click", clearReview);
    byId("rt-reset").addEventListener("click", showRaster);
    byId("mapo-mode-coarse").addEventListener("click", clearReview);
    byId("mapo-mode-raster").addEventListener("click", function () {
      if (byId("rt-map").hidden) coarse.hidden = false;
    });

    show.addEventListener("click", function prepareRasterView() {
      showRaster();
      const viewport = { width: view.clientWidth, height: view.clientHeight };
      const bbox = root.CCMapOutline.parseBbox(area.value);
      const plan = raster.planView({ bbox, viewport, provider: provider.value });
      if (!plan.ok || !plan.tiles.length) return;
      const visible = plan.tiles.filter(({ px }) => px.left < viewport.width && px.top < viewport.height &&
        px.left + px.size > 0 && px.top + px.size > 0);
      if (!visible.length) return;
      const first = visible[0], last = visible[visible.length - 1];
      const pending = new Set(visible.map(t => t.x + "/" + t.y));
      const missing = [];
      let loaded = 0, bytes = 0;
      displayed = {
        area: area.value, provider: plan.provider,
        request: { action: "review", provider: plan.provider, zoom: plan.zoom,
                   bounds: [first.x, first.y, last.x, last.y], missing },
        settle(p, z, x, y, result) {
          if (p !== plan.provider || z !== plan.zoom || !pending.delete(x + "/" + y)) return;
          if (result.status === "missing") missing.push([x, y]);
          if (result.status === "ok") { loaded++; bytes += result.bytes; }
          if (pending.size) return;
          if (!loaded) {
            byId("rt-map").hidden = true;
            coarse.hidden = false;
          }
          const label = raster.getProvider(plan.provider).label;
          message.textContent = label + " · " + Math.ceil(bytes / 1024) + " KiB in view · " +
            missing.length + " missing." + (loaded ? "" : " Showing the coarse overview below.");
          review.disabled = !missing.length || plan.tiles.length > raster.MAX_TILES_PER_VIEW;
        }
      };
    }, { capture: true });

    async function submit(confirm) {
      const current = displayed;
      if (!current || current.area !== area.value || current.provider !== provider.value) {
        clearReview();
        return;
      }
      const body = confirm ? current.confirmation : current.request;
      if (!body || (confirm ? download : review).disabled) return;
      review.disabled = download.disabled = true;
      message.textContent = confirm ? "Downloading this area once…" : "Saving the tile source…";
      try {
        const response = await root.fetch("/api/maps/tile-cache", {
          method: "POST", credentials: "same-origin", cache: "no-store", redirect: "error",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": root.CSRF_TOKEN || "" },
          body: JSON.stringify(body)
        });
        const data = response.status === 404 ? {} : await response.json();
        if (displayed !== current) return;
        if (!response.ok) {
          clearReview();
          message.textContent = data.error === "not_here" ? "Downloads require the local app on this computer."
            : data.error === "storage" ? "Only the app’s own map-tiles folder can receive downloads."
            : data.error === "settings" ? "Could not save the tile source in settings. Check storage and try again."
            : data.error === "stale" ? "The review expired or the source changed. Press Show to review again."
            : data.error === "busy" ? "A download is in progress. Press Show when it finishes."
            : "Tile downloads are unavailable. You can still use the offline map.";
          return;
        }
        if (confirm) {
          show.click();
          byId("rt-result").textContent = data.saved + " saved, " + data.cached + " already cached, " +
            data.failed + " not saved.";
          return;
        }
        if (data.provider !== current.provider || data.count !== body.missing.length ||
            data.count > raster.MAX_TILES_PER_VIEW || !data.review) throw new Error();
        current.confirmation = { action: "download", review: data.review, count: data.count, confirm: true };
        message.textContent = raster.getProvider(data.provider).label + " saved in settings · " + data.attribution +
          " · area " + current.area + " · z" + body.zoom + " · " + data.count + " of " + data.cap +
          " allowed · up to " + data.count + " MiB on disk.";
        download.textContent = "Download " + data.count + (data.count === 1 ? " tile" : " tiles") + " once";
        download.hidden = download.disabled = false;
      } catch {
        if (displayed !== current) return;
        clearReview();
        message.textContent = "No reply from the app. Press Show to check the cache.";
      }
    }
    review.addEventListener("click", () => submit(false));
    download.addEventListener("click", () => submit(true));
  }

  if (root && root.document) {
    root.document.addEventListener("DOMContentLoaded", () => bindDownloads(root.document, root.CCMapRaster));
  }

  function isInt(n) { return typeof n === "number" && isFinite(n) && Math.floor(n) === n; }
  function quiet(p) { if (p && p.then) p.then(null, function () {}); }   // Cleanup can fail after the load has settled.

  function tileUrl(provider, z, x, y) {
    return "/api/map-tiles/" + provider + "/" + z + "/" + x + "/" + y + ".png";
  }

  // The route uses .png for both supported image types.
  function magicMime(bytes) {
    if (bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e &&
        bytes[3] === 0x47 && bytes[4] === 0x0d && bytes[5] === 0x0a && bytes[6] === 0x1a &&
        bytes[7] === 0x0a) return "image/png";
    if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "image/jpeg";
    return null;
  }

  function bytesToDataUrl(bytes, mime) {
    var b64;
    if (typeof btoa !== "undefined") {
      var bin = "";
      for (var i = 0; i < bytes.length; i++) bin += String.fromCharCode(bytes[i]);
      b64 = btoa(bin);
    } else {
      b64 = Buffer.from(bytes).toString("base64");   // node fallback (tests)
    }
    return "data:" + mime + ";base64," + b64;
  }

  // Once a reader locks the body, only that reader can cancel the stream.
  // Release it on every exit, including an abort during a pending read.
  // Without a reader the size limit cannot be enforced, so report a
  // decode error. A stream failure after reading begins has its own
  // status so the caller can distinguish it from bad data.
  function readBoundedResp(resp, maxBytes, signal) {
    var len = resp.headers && resp.headers.get ? resp.headers.get("Content-Length") : null;
    if (len && isFinite(Number(len)) && Number(len) > maxBytes) {
      if (resp.body && resp.body.cancel) { try { quiet(resp.body.cancel()); } catch (e) {} }
      return Promise.resolve({ status: "too-large" });
    }
    if (!resp.body || !resp.body.getReader) return Promise.resolve({ status: "decode-error" });
    var reader = resp.body.getReader(), received = 0, chunks = [], done = false, onAbort = null;
    function release() { try { if (reader.releaseLock) reader.releaseLock(); } catch (e) {} }
    function cancelRelease() { try { quiet(reader.cancel()); } catch (e) {} release(); }
    return new Promise(function (resolve) {
      function fin(res, cleanup) {
        if (done) return; done = true;
        if (onAbort && signal && signal.removeEventListener) { try { signal.removeEventListener("abort", onAbort); } catch (e) {} }
        cleanup();
        resolve(res);
      }
      if (signal) {
        if (signal.aborted) { fin({ status: "aborted" }, cancelRelease); return; }
        onAbort = function () { fin({ status: "aborted" }, cancelRelease); };
        if (signal.addEventListener) signal.addEventListener("abort", onAbort);
      }
      function pump() {
        reader.read().then(function (r) {
          if (done) return;
          if (r.done) {
            var buf = new Uint8Array(received), off = 0;
            for (var i = 0; i < chunks.length; i++) { buf.set(chunks[i], off); off += chunks[i].length; }
            fin({ status: "ok", bytes: buf }, release);      // drained -> just release the lock
            return;
          }
          if (received + r.value.length > maxBytes) { fin({ status: "too-large" }, cancelRelease); return; }
          received += r.value.length; chunks.push(r.value);
          pump();
        }, function () { fin({ status: "read-error" }, cancelRelease); });   // interrupted -> cancel + release
      }
      pump();
    });
  }

  // A valid signature alone doesn't guarantee a usable image.
  // Keep a handle so timeout or abort can cancel decoding.
  function defaultDecode(dataUrl) {
    var cancelled = false, img = (typeof Image !== "undefined") ? new Image() : null;
    var promise = new Promise(function (resolve, reject) {
      if (!img) { reject(new Error("no Image")); return; }
      img.onload = function () { if (!cancelled) resolve(img); };
      img.onerror = function () { if (!cancelled) reject(new Error("decode")); };
      img.src = dataUrl;
      if (img.decode) img.decode().then(function () { if (!cancelled) resolve(img); }, function () {});
    });
    return { promise: promise, cancel: function () { cancelled = true; if (img) { img.onload = null; img.onerror = null; img.src = ""; } } };
  }

  // Overrides can only tighten the per-tile limits.
  function clampCeil(v, ceil) { return (typeof v === "number" && isFinite(v) && v > 0) ? Math.min(v, ceil) : ceil; }

  function createLoader(opts) {
    opts = opts || {};
    var fetchImpl = opts.fetch || (typeof fetch !== "undefined" ? fetch : null);
    var decode = opts.decode || defaultDecode;
    var deadlineMs = clampCeil(opts.deadlineMs, DEFAULT_DEADLINE_MS);
    var maxBytes = Math.floor(clampCeil(opts.maxBytes, MAX_TILE_BYTES));
    var providers = opts.providers || KNOWN_PROVIDERS;
    var maxZoom = isInt(opts.maxZoom) ? Math.max(MIN_ZOOM, Math.min(opts.maxZoom, MAX_ZOOM)) : MAX_ZOOM;
    var makeAbort = opts.abortController ||
      (typeof AbortController !== "undefined" ? function () { return new AbortController(); } : function () { return null; });
    var timer = opts.setTimeout || (typeof setTimeout !== "undefined" ? setTimeout : null);
    var untimer = opts.clearTimeout || (typeof clearTimeout !== "undefined" ? clearTimeout : null);

    function validCoord(provider, z, x, y) {
      if (providers.indexOf(provider) < 0) return false;
      if (!isInt(z) || z < MIN_ZOOM || z > maxZoom) return false;
      var n = Math.pow(2, z);
      return isInt(x) && isInt(y) && x >= 0 && x < n && y >= 0 && y < n;
    }

    function loadTile(provider, z, x, y, signal) {
      if (!validCoord(provider, z, x, y)) return Promise.resolve({ status: "invalid" });
      const shown = displayed;
      var ab = makeAbort();
      return new Promise(function (resolve) {
        var settled = false, t = null, decodeCtl = null, onAbort = null;
        function finalize(res, bytes) {
          if (settled) return; settled = true;
          if (t != null && untimer) untimer(t);
          if (onAbort && signal && signal.removeEventListener) { try { signal.removeEventListener("abort", onAbort); } catch (e) {} }
          if (decodeCtl && decodeCtl.cancel) { try { decodeCtl.cancel(); } catch (e) {} }
          resolve(res);
          if (shown && shown === displayed && res.status !== "aborted") {
            shown.settle(provider, z, x, y, { status: res.status, bytes });
          }
        }
        function abortFetch() { if (ab) { try { ab.abort(); } catch (e) {} } }        // -> readBoundedResp releases the reader
        function cancelBody(resp) { if (resp && resp.body && resp.body.cancel) { try { quiet(resp.body.cancel()); } catch (e) {} } }

        if (signal) {
          if (signal.aborted) { abortFetch(); finalize({ status: "aborted" }); return; }
          onAbort = function () { abortFetch(); finalize({ status: "aborted" }); };
          if (signal.addEventListener) signal.addEventListener("abort", onAbort);
        }
        if (timer) t = timer(function () { abortFetch(); finalize({ status: "timeout" }); }, deadlineMs);

        Promise.resolve().then(function () {
          return fetchImpl(tileUrl(provider, z, x, y), { credentials: "same-origin", cache: "no-store", signal: ab ? ab.signal : undefined });
        }).then(function (resp) {
          if (settled) { cancelBody(resp); return; }                 // late response after abort/timeout
          if (resp.status === 204) { finalize({ status: "missing" }); return; }
          if (!resp.ok) { cancelBody(resp); finalize({ status: "http-error", code: resp.status }); return; }
          return readBoundedResp(resp, maxBytes, ab ? ab.signal : undefined).then(function (rb) {
            if (settled) return;
            if (rb.status !== "ok") { finalize({ status: rb.status }); return; }   // too-large / read-error / aborted / decode-error
            var mime = magicMime(rb.bytes);
            if (!mime) { finalize({ status: "decode-error" }); return; }
            var url = bytesToDataUrl(rb.bytes, mime);
            try {
              decodeCtl = decode(url);
              decodeCtl.promise.then(function () { finalize({ status: "ok", url: url, mime: mime }, rb.bytes.length); },
                                     function () { finalize({ status: "decode-error" }); });
            } catch (e) {
              finalize({ status: "decode-error" });   // a synchronous decoder throw must not hang or go unhandled
            }
          });
        }, function () {
          finalize({ status: (ab && ab.signal && ab.signal.aborted) ? "aborted" : "http-error", code: 0 });
        });
      });
    }

    // The renderer only needs a URL or a blank square. The status display
    // uses loadTile directly so it can distinguish a cache miss from an
    // image that failed to load or decode.
    function viewerLoad(provider, z, x, y, signal) {
      return loadTile(provider, z, x, y, signal).then(function (r) { return r.status === "ok" ? r.url : null; });
    }

    return { loadTile: loadTile, viewerLoad: viewerLoad, validCoord: validCoord };
  }

  return {
    MIN_ZOOM: MIN_ZOOM, MAX_ZOOM: MAX_ZOOM, MAX_TILE_BYTES: MAX_TILE_BYTES,
    DEFAULT_DEADLINE_MS: DEFAULT_DEADLINE_MS, KNOWN_PROVIDERS: KNOWN_PROVIDERS,
    isInt: isInt, tileUrl: tileUrl, magicMime: magicMime, bytesToDataUrl: bytesToDataUrl,
    readBoundedResp: readBoundedResp, createLoader: createLoader
  };
});
