/* /api/ble-history starts at the oldest retained page. Its opaque
 * cursor only moves forward, toward newer reports. The view keeps
 * at most domCap rows and drops the oldest on overflow.
 *
 * Clearing history or restarting CC starts a new run. A changed
 * run_id or an expired cursor (410) means we need a fresh first
 * page. Allow one automatic restart per user action.
 *
 * A history row is a passive report and cannot select a device. */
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
  const REJECTION_KEYS = ["invalid", "queue_full", "degraded_rejected", "closing_rejected", "full_rejected"];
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
          (row.rssi != null && (!Number.isInteger(row.rssi) || row.rssi < -128 || row.rssi > 127)) ||
          typeof row.kind !== "string" || !record(row.source) || !text(row.source.port, 512) ||
          !validTimestamp(row.observed_at) || typeof row.addressable !== "boolean") {
        throw new Error("Invalid BLE history row");
      }
      // The port hint comes from source_firmware. Ignore oversized or malformed
      // hints without rejecting the rest of the page. Never use this text
      // or the address from the report to select a device.
      const firmware = text(row.source.firmware, 512) ? row.source.firmware : "";
      return { seq: row.seq, label: row.label, rssi: row.rssi ?? null, kind: row.kind,
        source_port: row.source.port, source_firmware: firmware,
        observed_at: row.observed_at, addressable: row.addressable };
    });
    return { status: status, rows: rows, cursor: value.cursor, has_more: value.has_more,
      earliest_seq: value.earliest_seq, run_id: typeof status.run_id === "string" ? status.run_id : null };
  }

  // Cancellation can hang or reject. The original read must still
  // finish with its own result, so don't wait for cleanup.
  function retire(streamOrReader) {
    if (!streamOrReader) return;
    try { Promise.resolve(streamOrReader.cancel()).catch(function () {}); }
    catch (_) { /* some engines throw synchronously; ignore */ }
  }

  function transport(cursor, signal) {
    const query = cursor === null ? "?limit=50" : "?cursor=" + encodeURIComponent(cursor) + "&limit=50";
    return request("/api/ble-history" + query, "GET", signal);
  }

  async function request(url, method, signal) {
    if (signal.aborted) throw new Error("BLE history request retired");
    const response = await fetch(url, {
      method, signal, credentials: "same-origin", redirect: "error", cache: "no-store",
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
    let cursor = null, run = null, rows = [], hasMore = false, everTrimmed = false;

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
      const earliestSeq = run && run.earliestSeq;
      const evicted = Number.isInteger(earliestSeq) && earliestSeq > 1;
      const rejectedKinds = run ? run.rejectedKinds : [];
      try {
        deliver(rows.slice(), { has_more: hasMore, trimmed: everTrimmed, count: rows.length,
                                can_check_newer: cursor !== null,
                                can_clear: run !== null && run.mode === "memory",
                                full: run !== null && run.mode === "memory" && run.full,
                                evicted: evicted, retained_from: evicted ? earliestSeq : null,
                                rejected: rejectedKinds.length > 0, rejected_kinds: rejectedKinds.slice() });
      }
      catch (_) { /* a render observer cannot strand the read */ }
    }

    // If recovery fails, the old cursor and rows must already be gone.
    // Neither can be used to continue the new run.
    function clearView(token) {
      rows = []; cursor = null; hasMore = false; everTrimmed = false; run = null;
      present(token);
    }

    // append=false replaces (refresh from oldest); append=true adds the next (newer) page.
    function apply(page, append, token) {
      if (!append || !run || page.run_id !== run.id) { rows = []; everTrimmed = false; }
      run = { id: page.run_id, mode: page.status.effective_mode,
              earliestSeq: page.earliest_seq, full: page.status.full === true,
              rejectedKinds: rejectionKinds(page.status) };
      cursor = page.cursor;
      hasMore = page.has_more;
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
        if (view.status.effective_mode === "memory" || view.status.effective_mode === "persistent") {
          if (append && run && run.id !== null && view.run_id !== run.id) {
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

    function clearOutcome(result, token) {
      const body = result.body;
      if (result.httpStatus === 409) {
        notify("clear-unavailable", token);
        return false;
      }
      if (result.httpStatus !== 200 || !record(body) || body.status !== "cleared" ||
          !Number.isSafeInteger(body.count) || body.count < 0) {
        notify("clear-error", token);
        return false;
      }
      clearView(token);
      notify("cleared", token, { count: body.count });
      return true;
    }

    function start(action) {
      const clearing = action === "clear";
      // Only reads can supersede other reads. Cancelling a POST cannot undo a clear.
      if (suspended || (active && active.clearing) || (clearing && (active || !run))) {
        return Promise.resolve(false);
      }
      // Invalidate the read before cancelling it. Its finish() can run
      // during cancel and would otherwise report a replacement as an error.
      // Cancellation can also start a newer read or suspend this one,
      // so check the generation again before claiming the request slot.
      const token = ++generation;
      if (active) active.cancel();
      if (token !== generation || suspended) return Promise.resolve(false);
      const useCursor = action === "append" ? cursor : null;
      const abort = new AbortController(), deadline = now() + timeout;
      const op = { promise: null, cancel: null, clearing };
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
          if (ok && clearing) handled = clearOutcome(result, token);
          else if (ok) { const r = outcome(result, action === "append", token); handled = r.handled; recover = r.recover; }
          else if (result && (result.status === 401 || result.status === 403)) notify("unauthorized", token);
          else notify(clearing ? "clear-error" : "error", token);
        } catch (_) { notify(clearing ? "clear-error" : "error", token); }
        resolve(handled && token === generation && !suspended);
        if (recover && !suspended && token === generation) {
          if (action === "recover") notify("stale", token);
          else start("recover");
        }
      }
      op.cancel = function () { abort.abort(); finish(false, null); };
      active = op;
      notify(clearing ? "clearing" : action === "recover" ? "expired" : "loading", token);
      if (finished || token !== generation || suspended) return op.promise;
      if (now() >= deadline) { abort.abort(); finish(false, null); return op.promise; }
      timer = later(function () { abort.abort(); finish(false, null); }, Math.max(0, deadline - now()));
      Promise.resolve().then(function () {
        if (finished) return;
        if (clearing) return request("/api/ble-history/clear", "POST", abort.signal);
        return load(useCursor, abort.signal);
      }).then(value => finish(true, value), error => finish(false, error));
      return op.promise;
    }

    return {
      // Refresh starts at the oldest page even if we already have a cursor.
      refresh: function () { return start("refresh"); },
      clear: function () { return start("clear"); },
      // The cursor points toward newer reports.
      loadMore: function () {
        if (suspended || !hasMore || cursor === null) return Promise.resolve(false);
        return start("append");
      },
      // has_more describes the journal at the time of the last read.
      // Once caught up, the user can check the same cursor for later
      // reports without starting over. This only reads existing journal
      // data and never starts a scan or sends a device command. It shares
      // loadMore's request slot, expiry checks and cancellation.
      checkNewer: function () {
        if (suspended || cursor === null) return Promise.resolve(false);
        return start("append");
      },
      hasMore: function () { return hasMore; },
      suspend: function () {
        suspended = true; generation++;
        const previous = active; active = null;
        // After an interrupted POST, restoring the old cursor could present a cleared run as fresh.
        if (previous && previous.clearing) clearView(generation);
        if (previous) previous.cancel();
      },
      resume: function () { suspended = false; return start("refresh"); },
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

if (typeof document !== "undefined") {
  (function () {
    const mode = document.getElementById("ble-history-storage-mode");
    const ack = document.getElementById("ble-history-plaintext-ack");
    const save = document.getElementById("ble-history-storage-save");
    const message = document.getElementById("ble-history-storage-status");
    const segments = document.getElementById("ble-history-segments");
    if (!mode || !ack || !save || !message || !segments) return;

    async function refresh() {
      try {
        const response = await fetch("/api/ble-history/storage", { credentials: "same-origin", cache: "no-store" });
        if (!response.ok) throw new Error("storage unavailable");
        const body = await response.json();
        const status = body.status;
        if (["disabled", "memory", "persistent"].includes(status.requested_mode)) {
          mode.value = status.requested_mode;
        }
        ack.checked = status.requested_mode === "persistent";
        message.textContent = status.available
          ? (status.storage === "persistent" ? "Persistent history is active." : "Memory history is active.")
          : status.effective_mode === "disabled" ? "History is off." : "History storage is unavailable.";
        if (status.storage === "persistent" && status.full) {
          message.textContent = "Disk history is full. Delete an old named segment to allow new reports.";
        }
        segments.replaceChildren();
        if (!Array.isArray(body.segments)) return;
        body.segments.forEach(function (entry) {
          if (!entry || typeof entry.name !== "string") return;
          const line = document.createElement("p");
          const name = document.createElement("span");
          name.textContent = entry.name + (entry.active ? " (active) " : " ");
          line.append(name);
          if (!entry.active) {
            const remove = document.createElement("button");
            remove.type = "button";
            remove.className = "btn sm";
            remove.textContent = "Delete segment";
            remove.addEventListener("click", async function () {
              if (!window.confirm("Delete BLE history segment " + entry.name + "? This cannot be undone.")) return;
              try {
                const result = await fetch("/api/ble-history/segments", {
                  method: "DELETE", credentials: "same-origin",
                  headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
                  body: JSON.stringify({ name: entry.name }),
                });
                if (!result.ok) throw new Error("delete failed");
                await refresh();
              } catch (_) { message.textContent = "The segment could not be deleted."; }
            });
            line.append(remove);
          }
          segments.append(line);
        });
      } catch (_) { message.textContent = "Storage policy could not be loaded."; }
    }

    save.addEventListener("click", async function () {
      if (mode.value === "persistent" && !ack.checked) {
        message.textContent = "Acknowledge plaintext storage before saving persistent history.";
        return;
      }
      save.disabled = true;
      try {
        const response = await fetch("/api/ble-history/storage", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          body: JSON.stringify({ mode: mode.value, plaintext_ack: ack.checked }),
        });
        if (!response.ok) throw new Error("save failed");
        const body = await response.json();
        message.textContent = body.written
          ? "Storage choice saved. Restart CC to apply it."
          : "Storage choice holds for this run only. Settings could not be written.";
      } catch (_) { message.textContent = "Storage choice could not be saved."; }
      finally { save.disabled = false; }
    });
    refresh();
  })();
}
