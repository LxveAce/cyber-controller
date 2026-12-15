window.CCViews = window.CCViews || {};
window.CCViews["hunt-ble"] = function (ctx) {
  "use strict";
  const { ageOf } = ctx;

  const reportRows = document.getElementById("ble-observation-rows");
  const reportRemovals = ctx.removalControls({
    body: reportRows, status: document.getElementById("ble-observation-removal"),
    path: "/api/ble-observations/", item: "BLE scan report", refresh: refreshBleObservations,
    clear: document.getElementById("ble-observation-clear"),
  });
  var bleReportCount = 0;
  var bleReports = window.CCBLEReports.create({
    onReports: function (data, event) {
      const focusedId = reportRemovals.focusedId();
      var reports = data.observations.slice().reverse();
      var placeholder = event.kind === "auth-loss" ? "Sign in again to load scan reports." :
        !data.available ? "Scan report collection is unavailable in this session." :
        "No scan reports yet. Start a BLE scan from a connected device.";
      reportRows.textContent = "";
      if (!reports.length) reportCell(reportRows.insertRow(), placeholder, "off").colSpan = 6;
      reports.forEach(function (r) {
        var provenance = r.format === "list" ? "List entry " + r.reported_index : "Live scan";
        var detail = "Connection " + r.connection_epoch + "; scan " + r.scan_epoch + "; " + r.observed_at;
        var row = reportRows.insertRow();
        reportCell(row, r.label + (r.label_truncated ? " … (truncated)" : ""));
        reportCell(row, r.rssi + " dBm", "r mono");
        reportCell(row, r.device_source, "mono");
        reportCell(row, provenance).title = detail;
        reportCell(row, ageOf(r.observed_at), "r").title = r.observed_at;
      });
      reportRemovals.render(reports.map(r => r.observation_id), focusedId);
      bleReportCount = reports.length;
      document.getElementById("ble-observation-count").textContent = bleReportCount;
    },
    onStatus: function (state) {
      document.getElementById("ble-observation-status").textContent =
        state === "loading" ? "Refreshing scan reports. Any rows shown are from the previous successful read." :
        state === "unavailable" ? "Scan report collection is unavailable in this session." :
        state === "unauthorized" ? "Sign in again to load scan reports." :
        state === "error" ? "Scan reports could not refresh. Any rows shown are from the last successful read. Use Refresh reports to retry." :
        bleReportCount ? "Newest first. Repeated reports are kept separately; address not reported separately by this firmware." :
        "No scan reports in the current session window.";
    },
  });
  function refreshBleObservations(replace) {
    return bleReports.refresh(replace);
  }
  document.getElementById("ble-observation-refresh").addEventListener("click", function () { refreshBleObservations(true); });
  window.addEventListener("pagehide", function () { bleReports.suspend(); });
  window.addEventListener("pageshow", function (event) { if (event.persisted) bleReports.resume(); });

  var bleHistoryLoaded = false;
  var historyPage = { count: 0 };
  var more = document.getElementById("ble-history-more");
  var checkNewer = document.getElementById("ble-history-check-newer");
  var refresh = document.getElementById("ble-history-refresh");
  var clear = document.getElementById("ble-history-clear");
  var BLE_HISTORY_KINDS = { ble_found: "found", ble_observation: "observation" };
  var BLE_HISTORY_REJECTIONS = {
    invalid: "malformed reports",
    queue_full: "reports arriving faster than they could be recorded",
    full_rejected: "reports received after the memory journal filled up",
    degraded_rejected: "reports while recording was degraded",
    closing_rejected: "reports arriving while the session was closing",
  };
  function reportCell(row, value, classes) {
    var cell = row.insertCell();
    cell.textContent = value;
    if (classes) cell.className = classes;
    return cell;
  }
  function renderHistory(rows) {
    var body = document.getElementById("ble-history-rows");
    body.replaceChildren();
    if (!rows.length) {
      reportCell(body.insertRow(), "No reports loaded.", "off").colSpan = 5;
      return;
    }
    rows.forEach(function (r) {
      var row = body.insertRow();
      reportCell(row, r.label || "Unnamed");
      reportCell(row, r.rssi === null ? "—" : r.rssi + " dBm", "r mono");
      reportCell(row, r.source_port + (r.source_firmware ? " (" + r.source_firmware + ")" : ""), "mono");
      reportCell(row, BLE_HISTORY_KINDS[r.kind] || r.kind);
      reportCell(row, ageOf(r.observed_at), "r").title = r.observed_at;
    });
  }
  var bleHistory = window.CCBLEHistory.create({
    onPage: function (rows, meta) {
      historyPage = meta;
      renderHistory(rows);
      document.getElementById("ble-history-count").textContent = meta.count;
      var trim = document.getElementById("ble-history-trim");
      trim.hidden = !meta.trimmed;
      if (meta.trimmed) {
        trim.textContent = "Showing the most recent " + rows.length +
          " loaded reports. The browser trimmed older rows from view only.";
      }
      var retained = document.getElementById("ble-history-retained");
      retained.hidden = !meta.evicted;
      if (meta.evicted) {
        retained.textContent = "The first report available on the server is #" + meta.retained_from + ".";
      }
      var full = document.getElementById("ble-history-full");
      full.hidden = !meta.full;
      if (meta.full) {
        full.textContent = "The memory journal is full. CC keeps existing reports and refuses new ones until you clear session history or restart CC.";
      }
      var rejected = document.getElementById("ble-history-rejected");
      rejected.hidden = !meta.rejected;
      if (meta.rejected) {
        var reasons = (meta.rejected_kinds || []).map(function (k) {
          return BLE_HISTORY_REJECTIONS[k];
        }).filter(Boolean);
        rejected.textContent = "Some reports were not recorded this session (" +
          reasons.join("; ") + ").";
      }
    },
    onStatus: function (state, detail) {
      var el = document.getElementById("ble-history-status");
      var pending = state === "loading" || state === "expired" || state === "clearing";
      more.disabled = state === "clearing" || !historyPage.has_more;
      checkNewer.disabled = state === "clearing" || historyPage.has_more || !historyPage.can_check_newer;
      refresh.disabled = state === "clearing";
      clear.disabled = state !== "fresh" || !historyPage.can_clear;
      more.setAttribute("aria-busy", pending ? "true" : "false");
      checkNewer.setAttribute("aria-busy", pending ? "true" : "false");
      clear.setAttribute("aria-busy", state === "clearing" ? "true" : "false");
      el.textContent =
        state === "clearing" ? "Clearing session history…" :
        state === "cleared" ? "Cleared " + detail.count + " report" + (detail.count === 1 ? "" : "s") + " from memory. Refresh to see new reports." :
        state === "clear-unavailable" ? "There is no memory journal to clear. Refresh to check session history." :
        state === "clear-error" ? "CC could not confirm that session history was cleared. Refresh before trying again." :
        state === "loading" ? "Loading session history. Any rows shown are from the last successful read." :
        state === "expired" ? "Session history changed. Reloading from the oldest available report." :
        state === "disabled" ? "Session history is off for this session." :
        state === "unavailable" ? "Session history is unavailable in this session." :
        state === "unauthorized" ? "Sign in again to load session history." :
        state === "stale" ? "Session history changed again. Refresh to load the oldest available reports." :
        state === "error" ? "Session history could not refresh. Any rows shown are from the last successful read. Use Refresh to retry." :
        state === "idle" ? "No session history loaded. Expand or use Refresh to load (oldest first)." :
        state === "empty" ? "No session history in the current run." :
        historyPage.count ? "Oldest first. " + historyPage.count + " report" + (historyPage.count === 1 ? "" : "s") +
          " loaded." + (checkNewer.disabled ? "" : " Caught up. Use Check for newer to look for new reports.") :
        "No session history in the current run.";
    },
  });
  var bleHistoryCard = document.getElementById("ble-history-card");
  bleHistoryCard.addEventListener("toggle", function () {
    if (bleHistoryCard.open && !bleHistoryLoaded) { bleHistoryLoaded = true; bleHistory.refresh(); }
  });
  clear.addEventListener("click", function () {
    if (!clear.disabled && window.confirm("Clear all BLE session history from memory, including reports you haven't loaded? This cannot be undone.")) {
      bleHistory.clear();
    }
  });
  refresh.addEventListener("click", function () {
    bleHistoryLoaded = true;
    bleHistory.refresh();
  });
  more.addEventListener("click", function (event) {
    bleHistory.loadMore();
    event.currentTarget.focus();   // keep focus on the button after appending newer rows
  });
  checkNewer.addEventListener("click", function (event) {
    bleHistory.checkNewer();
    event.currentTarget.focus();   // keep focus on the button after appending any newer rows
  });
  window.addEventListener("pagehide", function () { bleHistory.suspend(); });
  window.addEventListener("pageshow", function (event) {
    // A restored page already has its rows. Wake the reader even if
    // the card is closed so a later expand or refresh can start a read.
    // Reloading here would discard the restored view.
    if (event.persisted) bleHistory.wake();
  });

  Object.assign(ctx, { refreshBleObservations });
};
