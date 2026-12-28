/* A tile read stays on this origin.
 *
 * GET /api/map-tiles/<provider>/<z>/<x>/<y>.png reads the local cache
 * once. A cache miss leaves a blank square because reads stay offline.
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
  else root.CCMapRasterLoader = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  var MIN_ZOOM = 0, MAX_ZOOM = 19;
  var MAX_TILE_BYTES = 1024 * 1024;          // 1 MiB per-tile ceiling (matches the backend route)
  var DEFAULT_DEADLINE_MS = 15000;           // covers headers + body + decode; also the override ceiling
  // Keep IDs in sync with map_tiles.py. Reject unknown names before
  // building a URL even though the server would return 404.
  var KNOWN_PROVIDERS = ["carto-dark", "carto-light", "carto-voyager", "osm", "osm-de"];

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
      var ab = makeAbort();
      return new Promise(function (resolve) {
        var settled = false, t = null, decodeCtl = null, onAbort = null;
        function finalize(res) {
          if (settled) return; settled = true;
          if (t != null && untimer) untimer(t);
          if (onAbort && signal && signal.removeEventListener) { try { signal.removeEventListener("abort", onAbort); } catch (e) {} }
          if (decodeCtl && decodeCtl.cancel) { try { decodeCtl.cancel(); } catch (e) {} }
          resolve(res);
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
              decodeCtl.promise.then(function () { finalize({ status: "ok", url: url, mime: mime }); },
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
