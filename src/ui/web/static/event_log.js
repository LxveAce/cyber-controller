(function () {
  "use strict";

  const panel = document.getElementById("subpanel-xcomm-hist");
  if (!panel) return;

  const refresh = document.getElementById("xc-events-refresh");
  const newer = document.getElementById("xc-events-newer");
  const older = document.getElementById("xc-events-older");
  const state = document.getElementById("xc-events-state");
  const retention = document.getElementById("xc-events-retention");
  const table = document.getElementById("xc-events");
  const rows = document.getElementById("xc-events-rows");
  const pageSize = 10;
  let records = [];
  let start = 0;

  const topics = {
    "target.added": "Target added",
    "target.updated": "Target updated",
    "target.removed": "Target removed",
    "target.cleared": "Target list cleared",
    "route.refused": "Rule refused",
    "route.fired": "Rule fired",
    "route.uncertain": "Rule outcome uncertain"
  };

  function describe(record) {
    const parts = [topics[record.topic] || "Event"];
    if (record.count != null) parts.push(record.count + " removed");
    if (record.words) {
      parts.push(record.words);
    } else {
      parts.push(record.rule, record.port, record.type, record.name, record.source);
    }
    if (record.rssi != null) parts.push(record.rssi + " dBm");
    parts.push(record.reason);
    return parts.filter(Boolean).join(" · ");
  }

  function showPage(offset) {
    start = offset;
    const end = Math.min(start + pageSize, records.length);
    newer.disabled = start === 0;
    older.disabled = end === records.length;
    table.hidden = records.length === 0;
    rows.textContent = "";
    for (let i = start; i < end; i++) {
      const record = records[records.length - 1 - i];
      const row = document.createElement("tr");
      const time = document.createElement("td");
      time.textContent = new Date(record.at * 1000).toLocaleString();
      const event = document.createElement("td");
      event.textContent = describe(record);
      row.append(time, event);
      rows.appendChild(row);
    }
    state.textContent = records.length
      ? `${start + 1}–${end} of ${records.length}, newest first`
      : "No target or rule events this session.";
  }

  async function loadEvents() {
    if (refresh.disabled) return;
    refresh.disabled = true;
    records = [];
    showPage(0);
    retention.textContent = "";
    state.textContent = "Loading events…";
    try {
      const response = await fetch("/api/event-log", { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (data.kept === false) {
        state.textContent = "Cross-Comm event history is unavailable.";
        return;
      }
      retention.textContent = data.message ||
        `The app keeps the latest ${data.targets.limit} target events and ${data.rules.limit} rule events.`;
      records = data.records;
      showPage(0);
    } catch {
      state.textContent = "Could not load events. Select Refresh to try again.";
    } finally {
      refresh.disabled = false;
    }
  }

  newer.addEventListener("click", () => showPage(start - pageSize));
  older.addEventListener("click", () => showPage(start + pageSize));
  refresh.addEventListener("click", loadEvents);
  function onSelection() {
    if (panel.classList.contains("on")) loadEvents();
  }
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(onSelection).observe(panel, { attributes: true, attributeFilter: ["class"] });
  }
  onSelection();
})();
