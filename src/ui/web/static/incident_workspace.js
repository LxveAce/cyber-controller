/* Imports start only when the user chooses an AntiHunter incidents.jsonl file.
 *
 * The authenticated request sends the original bytes to /api/incidents/import
 * on this origin with a CSRF token. Keep only the server's redacted report
 * in memory. Don't persist identifiers or report data in browser storage.
 *
 * Filtering and paging affect the table alone. Coverage and clock uncertainty
 * refer to the whole file. Preview and Download both use the full response
 * text, so their contents agree even when the table hides some rows.
 *
 * Replacing a file or handling a failure must also clear the old digest,
 * preview and rows. Clear resets the controls as well. Leaving the tab
 * aborts a pending import but keeps a completed report for the return trip.
 * An aborted request can still resolve, so only the latest generation may
 * update the page.
 */
(function () {
  "use strict";

  var MAX_BYTES = 2 * 1024 * 1024;              // The server enforces its own 2 MiB limit.
  var PAGE_SIZE = 100;
  var MAX_QUERY_CHARS = 256;
  var CATEGORIES = ["EVILTWIN", "BEACON_FORGE", "DEAUTH_FORGE", "DEAUTH_FLOOD", "PROBE_FLOOD", "CSA_SPOOF",
                    "SSID_CONFUSION"];
  var STATUSES = ["admitted", "unsupported", "malformed"];
  var DOWNLOAD_NAME = "cc-incident-report.json";

  var generation = 0;          // bumped on every import / Clear / hide; a response paints only if still current
  var inflight = null;         // the live AbortController, or null
  var current = null;          // { text, report } for a completed import, or null
  var objectUrl = null;        // the outstanding download object URL, or null
  var filterStatus = "all", filterCategory = "all", filterText = "", pageIndex = 0;
  var wasVisible = false;

  function el(id) { return document.getElementById(id); }
  function win() { return (typeof window !== "undefined") ? window : {}; }

  function incidentsVisible() {
    return !!(document.querySelector && document.querySelector('.view.on .sub.on[data-sub="incidents"]'));
  }

  // The server groups events by status. Restore file order across
  // all three groups. Identical events on different lines represent
  // separate observations, so keep both.
  function rowsFromReport(report) {
    var rows = (report.events || []).map(function (e) {
      return { line: e.line, status: "admitted", category: e.category, ts: e.ts, epoch: e.epoch, reason: "" };
    });
    ["unsupported", "malformed"].forEach(function (st) {
      (report[st] || []).forEach(function (it) {
        rows.push({ line: it.line, status: st, category: "", ts: null, epoch: null, reason: it.reason });
      });
    });
    return rows.sort(function (a, b) { return a.line - b.line; });
  }

  function pageRows(rows, opts) {
    opts = opts || {};
    var text = typeof opts.text === "string" ? opts.text : "";
    if (text.length > 2 * MAX_QUERY_CHARS || Array.from(text).length > MAX_QUERY_CHARS) {
      return { rows: [], filteredCount: 0, page: 0, pages: 1, error: "query-too-long" };
    }
    var needle = text.trim().toLowerCase();
    var st = STATUSES.indexOf(opts.status) >= 0 ? opts.status : "all";
    var cat = CATEGORIES.indexOf(opts.category) >= 0 ? opts.category : "all";
    var selected = rows.filter(function (r) {
      if (st !== "all" && r.status !== st) return false;
      if (cat !== "all" && r.category !== cat) return false;
      return !needle || [r.status, r.category, r.reason].some(function (value) {
        return typeof value === "string" && value.toLowerCase().includes(needle);
      });
    });
    var pages = Math.max(1, Math.ceil(selected.length / PAGE_SIZE));
    var idx = Number.isInteger(opts.page) ? Math.min(Math.max(opts.page, 0), pages - 1) : 0;
    return { rows: selected.slice(idx * PAGE_SIZE, (idx + 1) * PAGE_SIZE),
             filteredCount: selected.length, page: idx, pages: pages };
  }

  // The digest and coverage always describe the file as a whole.
  function setState(word) { var s = el("incident-state"); if (s) s.textContent = word; }
  function setText(id, text) { var e = el(id); if (e) e.textContent = text; }

  function renderCoverage(report) {
    var c = report.coverage || {};
    var id = report.report_identity || {};
    setText("incident-digest", (id.file_sha256 || "unknown") + "  (" + (id.file_bytes || 0) + " bytes)");
    setText("incident-counts",
      "processed " + (c.total_lines || 0) + " lines — admitted " + (c.admitted || 0) + ", blank " +
      (c.blank || 0) + ", unsupported " + (c.unsupported || 0) + ", malformed " + (c.malformed || 0) +
      (c.truncated ? " — TRUNCATED: " + (c.truncation_reason || "") : ""));
    // Zero admitted events cannot establish that the file is safe.
    setText("incident-allclear-note",
      (c.admitted ? "" : "No admitted events — this is not an all-clear; review malformed/unsupported/coverage."));
    var u = report.clock_uncertainty || {};
    setText("incident-clock", "Clock: global ordering " + (u.global_chronology || "unsupported") +
      "; claimed ts/epoch are not verified times.");
  }

  function renderTable(report) {
    var body = el("incident-rows");
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    var all = rowsFromReport(report);
    var pg = pageRows(all, { status: filterStatus, category: filterCategory, text: filterText, page: pageIndex });
    pageIndex = pg.page;
    pg.rows.forEach(function (r) {
      var tr = document.createElement("tr");
      [String(r.line), r.status + (r.category ? " · " + r.category : ""),
       (r.ts == null ? "" : String(r.ts)), (r.epoch == null ? "" : String(r.epoch)), r.reason].forEach(function (v) {
        var td = document.createElement("td");
        td.textContent = v;               // Imported text may contain markup.
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
    // Filters affect only the table count.
    setText("incident-filtered-count", pg.error ? "Search is limited to " + MAX_QUERY_CHARS + " characters." :
      pg.filteredCount + " rows match filter (page " + (pg.page + 1) + " of " + pg.pages + ")");
  }

  function render() {
    if (!current) { renderEmptyView(); return; }
    renderCoverage(current.report);
    renderTable(current.report);
    var total = (current.report.coverage || {}).total_lines || 0;
    setState(total === 0 ? "empty" : "ready");
  }

  // A failed replacement must leave no trace of the prior report,
  // including the digest and any preview outside the table.
  function renderEmptyView() {
    setState("empty");
    ["incident-digest", "incident-counts", "incident-allclear-note", "incident-clock",
     "incident-filtered-count", "incident-message"].forEach(function (id) { setText(id, ""); });
    var body = el("incident-rows");
    if (body) while (body.firstChild) body.removeChild(body.firstChild);
    var preview = el("incident-preview");
    if (preview) preview.textContent = "";
  }

  // A download URL can keep the report alive after the table is empty.
  function discardReport() {
    current = null;
    revokeUrl();
    renderEmptyView();
  }

  function renderMessage(word, message) { setState(word); setText("incident-message", message || ""); }

  var ERRORS = {
    "unsupported-content-type": "That file could not be sent as raw bytes.",
    "length-required": "The upload had no valid length.",
    "payload-too-large": "That report is larger than the 2 MiB limit.",
    "incomplete-body": "The upload ended early; nothing was parsed.",
    "invalid-body": "The upload could not be read.",
  };

  // An abort alone cannot stop an already queued callback.
  function invalidateInflight() {
    if (inflight) { try { inflight.abort(); } catch (e) { /* already settled */ } inflight = null; }
    generation++;              // pending responses now belong to an obsolete import
  }

  function importFile(file) {
    invalidateInflight();      // even a cancelled selection supersedes a pending import
    var mine = generation;
    if (!file) return;
    discardReport();           // the replacement may fail before it reaches the server
    if (typeof file.size === "number" && file.size > MAX_BYTES) {
      renderMessage("failed", ERRORS["payload-too-large"]);   // reject locally to avoid sending an oversized file
      return;
    }
    setState("loading");
    var Ctrl = win().AbortController;
    var ctrl = Ctrl ? new Ctrl() : null;
    inflight = ctrl;
    return win().fetch("/api/incidents/import", {
      method: "POST", credentials: "same-origin", signal: ctrl ? ctrl.signal : undefined,
      headers: { "X-CSRF-Token": win().CSRF_TOKEN || "", "Content-Type": "application/octet-stream" },
      body: file,
    }).then(function (r) {
      return r.text().then(function (t) { return { ok: r.ok, status: r.status, text: t }; });
    }).then(function (res) {
      if (mine !== generation) return;      // superseded by a newer import / Clear / tab-leave
      inflight = null;
      applyResponse(res);
    }, function () {
      if (mine !== generation) return;      // aborted or failed after being superseded
      inflight = null;
      discardReport();                      // a failed import must not leave an older preview visible
      renderMessage("failed", "The import could not be completed.");
    });
  }

  function applyResponse(res) {
    discardReport();                        // a refusal also invalidates the last report
    if (!res.ok) {
      var code = "";
      try { code = (JSON.parse(res.text) || {}).error || ""; } catch (e) { code = ""; }
      renderMessage("failed", ERRORS[code] || "The import was rejected.");
      return;
    }
    var report;
    try { report = JSON.parse(res.text); } catch (e) { renderMessage("failed", "Malformed report."); return; }
    current = { text: res.text, report: report };   // preserve the response text without reserializing it
    pageIndex = 0;
    render();                               // preview requires a separate request
  }

  // Filters and pagination must never change the preview or download.
  function preview() {
    if (!current) return;
    var p = el("incident-preview");
    if (p) p.textContent = current.text;            // the report can contain untrusted text
  }

  function revokeUrl() {
    if (objectUrl && win().URL && win().URL.revokeObjectURL) {
      try { win().URL.revokeObjectURL(objectUrl); } catch (e) { /* ignore */ }
    }
    objectUrl = null;
  }

  function download() {
    if (!current) return;
    revokeUrl();                                     // only one download URL needs to stay live
    var blob = new (win().Blob)([current.text], { type: "application/json" });
    objectUrl = win().URL.createObjectURL(blob);
    var a = document.createElement("a");
    a.href = objectUrl;
    a.download = DOWNLOAD_NAME;
    if (a.click) a.click();                          // URL is revoked on the next download or on Clear
  }

  // Clear the file input along with the filters and message. Otherwise
  // choosing the same file again won't fire a change event.
  function clear() {
    invalidateInflight();
    discardReport();
    filterStatus = "all"; filterCategory = "all"; filterText = ""; pageIndex = 0;
    var sf = el("incident-filter-status"), cf = el("incident-filter-category");
    var tf = el("incident-filter-text"), chooser = el("incident-file");
    if (sf) sf.value = "all";
    if (cf) cf.value = "all";
    if (tf) tf.value = "";
    if (chooser) chooser.value = "";
  }

  function setFilter(status, category, text) {
    filterStatus = STATUSES.indexOf(status) >= 0 ? status : "all";
    filterCategory = CATEGORIES.indexOf(category) >= 0 ? category : "all";
    filterText = text || "";
    pageIndex = 0;
    if (current) renderTable(current.report);
  }

  function setPage(index) {
    if (!Number.isInteger(index)) return;
    pageIndex = index;
    if (current) renderTable(current.report);
  }

  /* reform.js calls this on both main and subtab navigation. Leaving cancels a
   * pending import and invalidates late replies. On return, show the completed
   * report or an empty pane. A cancelled import must not leave the pane busy,
   * and opening the tab alone must never send a file. */
  function syncVisibility() {
    var vis = incidentsVisible();
    if (vis && !wasVisible) { wasVisible = true; }
    else if (!vis && wasVisible) { wasVisible = false; invalidateInflight(); render(); }
  }

  window.CCIncidents = {
    rowsFromReport: rowsFromReport, pageRows: pageRows, importFile: importFile, applyResponse: applyResponse,
    preview: preview, download: download, clear: clear, setFilter: setFilter, setPage: setPage,
    syncVisibility: syncVisibility,
  };

  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("DOMContentLoaded", function () {
      var chooser = el("incident-file");
      if (chooser) chooser.addEventListener("change", function () {
        var f = chooser.files && chooser.files[0];
        if (f) importFile(f);
      });
      var wire = function (id, fn) { var b = el(id); if (b) b.addEventListener("click", fn); };
      wire("incident-clear", clear);
      wire("incident-preview-btn", preview);
      wire("incident-download-btn", download);
      wire("incident-prev", function () { setPage(pageIndex - 1); });
      wire("incident-next", function () { setPage(pageIndex + 1); });
      var sf = el("incident-filter-status"), cf = el("incident-filter-category"), tf = el("incident-filter-text");
      var onFilter = function () { setFilter(sf ? sf.value : "all", cf ? cf.value : "all", tf ? tf.value : ""); };
      if (sf) sf.addEventListener("change", onFilter);
      if (cf) cf.addEventListener("change", onFilter);
      if (tf) tf.addEventListener("input", onFilter);
    });
  }
})();
