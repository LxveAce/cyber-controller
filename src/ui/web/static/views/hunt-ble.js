window.CCViews = window.CCViews || {};
window.CCViews["hunt-ble"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { ageOf } = ctx;

  var bleReportCount = 0;
  var bleReports = window.CCBLEReports.create({
    onReports: function (data, event) {
      var reports = data.observations.slice().reverse();
      var placeholder = event.kind === "auth-loss" ? "Sign in again to load scan reports." :
        !data.available ? "Scan report collection is unavailable in this session." :
        "No scan reports yet. Start a BLE scan from a connected device.";
      var html = reports.length ? reports.map(function (r) {
        var provenance = r.format === "list" ? "List entry " + r.reported_index : "Live scan";
        var detail = "Connection " + r.connection_epoch + "; scan " + r.scan_epoch + "; " + r.observed_at;
        return '<tr><td>' + esc(r.label) + (r.label_truncated ? " … (truncated)" : "") +
          '</td><td class="r mono">' + esc(r.rssi) + ' dBm</td><td class="mono">' + esc(r.device_source) +
          '</td><td title="' + esc(detail) + '">' + esc(provenance) + '</td><td class="r" title="' +
          esc(r.observed_at) + '">' + esc(ageOf(r.observed_at)) + "</td></tr>";
      }).join("") : '<tr><td class="off" colspan="5">' + esc(placeholder) + '</td></tr>';
      document.getElementById("ble-observation-rows").innerHTML = html;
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

  // BLE session history (memory-only, OLDEST-first with a forward cursor). Read-only: a row is never
  // a Target or an action. Loads lazily on first expand of the collapsible card.
  var bleHistoryCount = 0, bleHistoryLoaded = false;
  var BLE_HISTORY_KINDS = { ble_found: "found", ble_observation: "observation" };
  // Per-category wording for admission rejections — each category is named accurately (only
  // queue-full is load/rate related), never a blanket "rate limit".
  var BLE_HISTORY_REJECTIONS = {
    invalid: "malformed reports",
    queue_full: "reports arriving faster than they could be recorded",
    degraded_rejected: "reports while recording was degraded",
    closing_rejected: "reports arriving while the session was closing",
  };
  var bleHistory = window.CCBLEHistory.create({
    onPage: function (rows, meta) {
      document.getElementById("ble-history-rows").innerHTML = rows.length ? rows.map(function (r) {
        return "<tr><td>" + esc(r.label) + '</td><td class="r mono">' + esc(r.rssi) +
          ' dBm</td><td class="mono" title="' + esc(r.source_firmware ? "firmware: " + r.source_firmware : "") +
          '">' + esc(r.source_port) + "</td><td>" +
          esc(BLE_HISTORY_KINDS[r.kind] || r.kind) + '</td><td class="r" title="' +
          esc(r.observed_at) + '">' + esc(ageOf(r.observed_at)) + "</td></tr>";
      }).join("") : '<tr><td class="off" colspan="5">No session history in this run.</td></tr>';
      bleHistoryCount = meta.count;
      document.getElementById("ble-history-count").textContent = bleHistoryCount;
      document.getElementById("ble-history-more").disabled = !meta.has_more;
      // "Check for newer" polls the held forward cursor; offer it once caught up (no more pages) when
      // a cursor exists, so newly-arrived reports are reachable without restarting from oldest.
      document.getElementById("ble-history-check-newer").disabled = meta.has_more || !meta.can_check_newer;
      var trim = document.getElementById("ble-history-trim");
      trim.hidden = !meta.trimmed;
      if (meta.trimmed) {
        trim.textContent = "Showing the most recent " + rows.length +
          " loaded reports; older rows were trimmed from view.";
      }
      // Server-side retention notice — distinct from the client trim above: the memory journal aged
      // older reports out of its window (earliest retained seq > 1). retained_from is the SERVER's
      // window start, NOT the displayed first row (older reports loaded earlier may still be shown
      // below it) and NOT a lost count.
      var retained = document.getElementById("ble-history-retained");
      retained.hidden = !meta.evicted;
      if (meta.evicted) {
        retained.textContent = "The server retains reports from #" + meta.retained_from +
          " onward; older reports have aged out of its window, though some may still be shown " +
          "here from an earlier load.";
      }
      // Admission-rejection notice — a THIRD distinct signal from the server-retention and client-trim
      // notices above: the recorder declined to record some reports for the named reasons. Categories
      // only, never an exact count; shown only when a rejection was actually counted (absent/unknown
      // counters show nothing, so no false zero-loss assurance).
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
    onStatus: function (state) {
      var el = document.getElementById("ble-history-status");
      var more = document.getElementById("ble-history-more");
      var checkNewer = document.getElementById("ble-history-check-newer");
      // "loading" (a user read) AND "expired" (the one automatic recovery reloading from oldest) are
      // both read-in-flight: keep the controls marked busy for either, so a pending reload is never
      // reported as settled. Every other state is finite and clears busy.
      var pending = state === "loading" || state === "expired";
      more.setAttribute("aria-busy", pending ? "true" : "false");
      checkNewer.setAttribute("aria-busy", pending ? "true" : "false");
      el.textContent =
        state === "loading" ? "Loading session history. Any rows shown are from the last successful read." :
        state === "expired" ? "The retained history window moved; reloading from the oldest still-available report." :
        state === "disabled" ? "Session history is off for this session." :
        state === "unavailable" ? "Session history is unavailable in this session." :
        state === "unauthorized" ? "Sign in again to load session history." :
        state === "stale" ? "The retained history window moved past the last reload. Use Refresh to load the current oldest page." :
        state === "error" ? "Session history could not refresh. Any rows shown are from the last successful read. Use Refresh to retry." :
        state === "idle" ? "No session history loaded. Expand or use Refresh to load (oldest first)." :
        state === "empty" ? "No session history in the current run." :
        bleHistoryCount ? "Oldest first. " + bleHistoryCount + " report" + (bleHistoryCount === 1 ? "" : "s") +
          " loaded." + (more.disabled ? " Caught up — use Check for newer to poll for new reports." : "") :
        "No session history in the current run.";
    },
  });
  var bleHistoryCard = document.getElementById("ble-history-card");
  bleHistoryCard.addEventListener("toggle", function () {
    if (bleHistoryCard.open && !bleHistoryLoaded) { bleHistoryLoaded = true; bleHistory.refresh(); }
  });
  document.getElementById("ble-history-refresh").addEventListener("click", function () {
    bleHistoryLoaded = true;
    // Do NOT pre-hide the trim/retained notices here: a refresh whose read then FAILS (503/error)
    // preserves the prior rows WITHOUT re-presenting, so pre-hiding would leave the notices gone
    // while the rows they describe stay shown. present() re-sets both on the next successful load,
    // keeping notice and rows consistent in every outcome.
    bleHistory.refresh();
  });
  document.getElementById("ble-history-more").addEventListener("click", function (event) {
    bleHistory.loadMore();
    event.currentTarget.focus();   // keep focus on the button after appending newer rows
  });
  document.getElementById("ble-history-check-newer").addEventListener("click", function (event) {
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
