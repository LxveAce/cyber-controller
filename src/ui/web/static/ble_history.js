/* Bounded, read-only reader of the memory-only BLE session-history window.
 *
 * The /api/ble-history journal is OLDEST-first with a forward opaque cursor: no cursor returns the
 * oldest retained page, and the returned cursor loads the NEXT (newer) page. This reader never
 * reverses the cursor or claims newest-page behaviour. Rows are passive reports with no target or
 * selection authority; the reader only reads. History is memory-only and cleared on restart, so a
 * run_id change or a 410 restarts from the oldest still-available page (at most one automatic
 * recovery per user action). It holds at most domCap rows, dropping the oldest when it overflows.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("./target_snapshots.js").validTimestamp);
  } else {
    root.CCBLEHistory = factory(root.CCTargetSnapshots.validTimestamp);
  }
})(typeof globalThis !== "undefined" ? globalThis : this, function (validTimestamp) {
  "use strict";
  const MAX_BYTES = 2 * 1024 * 1024, MAX_ROWS = 256;
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const text = (value, max) => typeof value === "string" && value.length <= max * 2 &&
    Array.from(value).length <= max;

  // Rejected on arrival, separate from server eviction or trimming the view.
  const REJECTION_KEYS = ["invalid", "queue_full", "degraded_rejected", "closing_rejected"];
  // Show which kinds of reports the journal rejected, without exact counts.
  // An absent or malformed counter tells us nothing about losses. Keep
  // the page usable without treating an empty list as proof of no loss.
  function rejectionKinds(status) {
    if (!record(status) || !record(status.counters)) return [];
    const counters = status.counters;
    return REJECTION_KEYS.filter(k => Number.isInteger(counters[k]) && counters[k] > 0);
  }

  // Keep only display fields. Carrying an address into the view
  // could make a historical report look like a selectable device.
  function validate(value) {
    if (!record(value) || !record(value.status) || !Array.isArray(value.rows) ||
        value.rows.length > MAX_ROWS || typeof value.has_more !== "boolean" ||
        !(value.cursor === null || typeof value.cursor === "string") ||
        !(value.earliest_seq === null || Number.isInteger(value.earliest_seq))) {
      throw new Error("Invalid BLE history page");
    }
    const status = value.status;
    if (typeof status.effective_mode !== "string" && status.effective_mode !== null) {
      throw new Error("Invalid BLE history status");
    }
    const rows = value.rows.map(function (row) {
      if (!record(row) || !Number.isInteger(row.seq) || row.seq < 0 || !text(row.label, 256) ||
          !row.label || !Number.isInteger(row.rssi) || row.rssi < -128 || row.rssi > 127 ||
          typeof row.kind !== "string" || !record(row.source) || !text(row.source.port, 512) ||
          !validTimestamp(row.observed_at) || typeof row.addressable !== "boolean") {
        throw new Error("Invalid BLE history row");
      }
      // The port hint comes from source_firmware. Ignore oversized or malformed
      // hints without rejecting the rest of the page. Never use this text
      // or the address from the report to select a device.
      const firmware = text(row.source.firmware, 512) ? row.source.firmware : "";
      return { seq: row.seq, label: row.label, rssi: row.rssi, kind: row.kind,
        source_port: row.source.port, source_firmware: firmware,
        observed_at: row.observed_at, addressable: row.addressable };
    });
    return { status: status, rows: rows, cursor: value.cursor, has_more: value.has_more,
      earliest_seq: value.earliest_seq, run_id: typeof status.run_id === "string" ? status.run_id : null };
  }

  // Default transport: a single bounded GET; reads the body on 200 AND on 400/410/503 (the route
  // returns a finite JSON body for each) so the controller can map the outcome to a state.
  // Cancellation can hang or reject. The original read must still
  // finish with its own result, so don't wait for cleanup.
  function retire(streamOrReader) {
    if (!streamOrReader) return;
    try { Promise.resolve(streamOrReader.cancel()).catch(function () {}); }
    catch (_) { /* some engines throw synchronously; ignore */ }
  }

  async function transport(cursor, signal) {
    if (signal.aborted) throw new Error("BLE history request retired");
    const query = cursor === null ? "?limit=50" : "?cursor=" + encodeURIComponent(cursor) + "&limit=50";
    const response = await fetch("/api/ble-history" + query, {
      signal, credentials: "same-origin", redirect: "error", cache: "no-store",
      headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" },
    });
    if (response.status === 401 || response.status === 403) {
      retire(response.body);
      const error = new Error("BLE history request unauthorized");
      error.status = response.status;
      throw error;
    }
    const reader = response.body && typeof response.body.getReader === "function"
      ? response.body.getReader() : null;
    if (!reader) { retire(response.body); throw new Error("Missing BLE history body"); }
    const decoder = new TextDecoder("utf-8", { fatal: true });
    let bytes = 0, decoded = "", complete = false;
    try {
      for (;;) {
        const part = await reader.read();   // a read failure or an abort rejects here
        if (part.done) break;
        bytes += part.value.byteLength;
        if (bytes > MAX_BYTES) throw new Error("BLE history response is too large");
        decoded += decoder.decode(part.value, { stream: true });   // fatal: invalid UTF-8 throws
      }
      const result = JSON.parse(decoded + decoder.decode());        // a malformed body throws
      complete = true;
      return { httpStatus: response.status, body: result };
    } finally {
      // Cancel before releasing the lock on an interrupted read. Otherwise
      // an oversized or invalid response can keep streaming after the caller
      // has given up. At EOF there is nothing left to cancel.
      if (!complete) retire(reader);
      try { reader.releaseLock(); } catch (_) { /* engines may defer during a pending read */ }
    }
  }

  function create(options) {
    const load = options.fetchPage || transport, deliver = options.onPage, status = options.onStatus;
    const later = options.setTimeout || setTimeout, cancelTimer = options.clearTimeout || clearTimeout;
    const now = options.now || function () { return performance.now(); };
    const timeout = options.timeoutMs === undefined ? 15000 : options.timeoutMs;
    const domCap = options.domCap === undefined ? 500 : options.domCap;
    if (!Number.isInteger(timeout) || timeout < 100 || timeout > 120000 ||
        !Number.isInteger(domCap) || domCap < 1 || domCap > 5000 ||
        typeof deliver !== "function" || typeof status !== "function") {
      throw new Error("Invalid BLE history reader options");
    }
    let generation = 0, active = null, suspended = false;
    let cursor = null, runId = null, rows = [], hasMore = false, recovered = false, everTrimmed = false;
    let earliestSeq = null;   // the server's earliest RETAINED seq for the loaded run (memory eviction)
    let rejectedKinds = [];   // admission-rejection categories seen (>0) on the last successful read

    function notify(state, token, extra) {
      if (token !== generation || suspended) return;
      try { status(state, extra || {}); } catch (_) { /* a status observer cannot strand the read */ }
    }
    function present(token) {
      if (token !== generation || suspended) return;
      // A later page can be empty even after the row limit forced us
      // to drop earlier reports. Keep the trim notice for this view.
      // A cursor still works after has_more becomes false. At that point
      // the UI can offer a check for arrivals since the last page without
      // starting over at the oldest retained report.
      // `evicted`/`retained_from` surface SERVER-side retention (the memory journal aged older
      // reports out of its window: earliest retained seq > 1), a distinct signal from the client-only
      // `trimmed` (this view dropped its own oldest loaded rows). retained_from is the earliest
      // retained seq itself — a window-start fact, never a lost-report count.
      const evicted = Number.isInteger(earliestSeq) && earliestSeq > 1;
      // `rejected`/`rejected_kinds` surface ADMISSION rejections (the journal declined to record some
      // reports: invalid / queue-full / degraded / closing) — a third, distinct signal from server
      // eviction (`evicted`) and client trim (`trimmed`), no cross-gating. Kinds only, never a count.
      try {
        deliver(rows.slice(), { has_more: hasMore, trimmed: everTrimmed, count: rows.length,
                                can_check_newer: cursor !== null,
                                evicted: evicted, retained_from: evicted ? earliestSeq : null,
                                rejected: rejectedKinds.length > 0, rejected_kinds: rejectedKinds.slice() });
      }
      catch (_) { /* a render observer cannot strand the read */ }
    }

    // If recovery fails, the old cursor and rows must already be gone.
    // Neither can be used to continue the new run.
    function clearView(token) {
      rows = []; cursor = null; hasMore = false; everTrimmed = false; earliestSeq = null;
      rejectedKinds = [];
      present(token);
    }

    // append=false replaces (refresh from oldest); append=true adds the next (newer) page.
    function apply(page, append, token) {
      if (!append || page.run_id !== runId) { rows = []; everTrimmed = false; }   // restart clears view
      runId = page.run_id;
      cursor = page.cursor;
      hasMore = page.has_more;
      earliestSeq = page.earliest_seq;   // server's earliest retained seq for this run (may advance)
      rejectedKinds = rejectionKinds(page.status);   // refreshed from THIS read's counters
      for (const row of page.rows) rows.push(row);
      if (rows.length > domCap) { rows = rows.slice(rows.length - domCap); everTrimmed = true; }
      present(token);
    }

    // A run change or expired cursor requires a restart at the oldest
    // retained page. Only finish() decides whether a retry remains.
    function outcome(result, append, token) {
      const body = result.body, http = result.httpStatus;
      if (http === 200) {
        const view = validate(body);
        if (view.status.effective_mode === "memory") {
          if (append && runId !== null && view.run_id !== runId) {   // restarted mid-session
            clearView(token);   // never mix rows from different runs
            return { handled: true, recover: true };
          }
          apply(view, append, token);
          notify(rows.length ? "fresh" : "empty", token, { earliest_seq: view.earliest_seq });
          return { handled: true, recover: false };
        }
        clearView(token);   // history is unavailable in this mode
        notify("disabled", token, { reason: view.status.reason || null });
        return { handled: true, recover: false };
      }
      if (http === 410) {   // retained window moved past our position: drop the stale view first
        clearView(token);
        return { handled: true, recover: true };
      }
      if (http === 503) { notify("unavailable", token, { reason: reasonOf(body) }); return { handled: true, recover: false }; }
      notify("error", token, { reason: reasonOf(body) });   // other errors require a manual retry
      return { handled: false, recover: false };
    }
    function reasonOf(body) {
      return record(body) && typeof body.reason === "string" ? body.reason
        : record(body) && record(body.status) && typeof body.status.reason === "string"
          ? body.status.reason : null;
    }

    // One single-flight fetch. fromOldest=true clears the cursor (refresh); otherwise load the next
    // page with the held cursor. A superseded call never overwrites a newer read's slot.
    function start(fromOldest, parentToken, userAction) {
      if (suspended) return Promise.resolve(false);
      // Invalidate the read before cancelling it. Its finish() can run
      // during cancel and would otherwise report a replacement as an error.
      // Cancellation can also start a newer read or suspend this one,
      // so check the generation again before claiming the request slot.
      const token = parentToken !== undefined ? parentToken : ++generation;
      if (active) active.cancel();
      if (token !== generation || suspended) return Promise.resolve(false);
      if (userAction) recovered = false;   // a fresh user action re-arms the single auto-recovery
      const useCursor = fromOldest ? null : cursor;
      const abort = new AbortController(), deadline = now() + timeout;
      const op = { promise: null, cancel: null };
      let finished = false, timer = null, resolve;
      op.promise = new Promise(done => { resolve = done; });
      function finish(ok, result) {
        if (finished) return;
        finished = true;
        if (timer !== null) cancelTimer(timer);
        if (active === op) active = null;
        if (token !== generation || suspended) { resolve(false); return; }
        if (now() >= deadline) { ok = false; result = null; abort.abort(); }
        let handled = false, recover = false;
        try {
          if (ok) { const r = outcome(result, !fromOldest, token); handled = r.handled; recover = r.recover; }
          else if (result && (result.status === 401 || result.status === 403)) notify("unauthorized", token);
          else notify("error", token, {});
        } catch (_) { notify("error", token, {}); }
        resolve(handled && token === generation && !suspended);
        // A 410 or a run change asks to recover from the oldest page, but at most ONCE per user
        // action (a fresh refresh/loadMore/resume re-arms it by clearing `recovered`). While the one
        // recovery is in flight, show the transient "expired" (reloading) state; once it is spent,
        // end in the terminal "stale" state (manual Refresh) — never implying an in-flight reload
        // that no longer exists. The view is already cleared (clearView), so neither state shows
        // stale rows or leaves an obsolete cursor usable.
        if (recover && !suspended && token === generation) {
          if (!recovered) {
            recovered = true;
            notify("expired", token);
            start(true, undefined, false);
          } else {
            notify("stale", token);
          }
        }
      }
      op.cancel = function () { abort.abort(); finish(false, null); };
      active = op;
      // A user-initiated read shows "loading"; the internal one automatic recovery does NOT,
      // so the "expired" (retained-window moved; reloading) state finish() set stays visible while
      // the recovery load is actually pending (it is a busy/pending state, not a fresh load).
      if (userAction) notify("loading", token);
      if (finished || token !== generation || suspended) return op.promise;
      if (now() >= deadline) { abort.abort(); finish(false, null); return op.promise; }
      timer = later(function () { abort.abort(); finish(false, null); }, Math.max(0, deadline - now()));
      Promise.resolve().then(function () {
        if (!finished) return load(useCursor, abort.signal);
      }).then(value => finish(true, value), error => finish(false, error));
      return op.promise;
    }

    return {
      // Refresh starts at the oldest page even if we already have a cursor.
      refresh: function () { if (suspended) return Promise.resolve(false); return start(true, undefined, true); },
      // The cursor points toward newer reports.
      loadMore: function () {
        if (suspended || !hasMore || cursor === null) return Promise.resolve(false);
        return start(false, undefined, true);
      },
      // has_more describes the journal at the time of the last read.
      // Once caught up, the user can check the same cursor for later
      // reports without starting over. This only reads existing journal
      // data and never starts a scan or sends a device command. It shares
      // loadMore's request slot, expiry checks and cancellation.
      checkNewer: function () {
        if (suspended || cursor === null) return Promise.resolve(false);
        return start(false, undefined, true);
      },
      hasMore: function () { return hasMore; },
      suspend: function () {
        suspended = true; generation++;
        const previous = active; active = null;
        if (previous) previous.cancel();
      },
      resume: function () { suspended = false; return start(true, undefined, true); },
      // A page restored from the back-forward cache already shows the
      // loaded rows. Keep their cursor and allow reads again without
      // fetching another page. Suspension may have interrupted a read
      // with the pane still marked busy. Show the retained rows as fresh
      // or an empty pane as idle. The next user request gets its own
      // chance to recover from an expired cursor.
      wake: function () {
        suspended = false;
        const token = generation;
        present(token);
        notify(rows.length ? "fresh" : "idle", token);
      },
    };
  }
  return { validate, transport, create, MAX_BYTES, MAX_ROWS };
});
