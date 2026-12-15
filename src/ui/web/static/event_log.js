(function () {
  "use strict";

  const panel = document.getElementById("subpanel-xcomm-hist");
  if (!panel) return;

  const refresh = document.getElementById("xc-events-refresh");
  const pageSize = 10;

  const stream = document.getElementById("xc-stream");
  if (stream && stream.parentNode) {
    const clear = document.createElement("button");
    clear.type = "button";
    clear.id = "xc-stream-clear";
    clear.textContent = "Clear live events";
    clear.setAttribute("aria-controls", "xc-stream");
    clear.addEventListener("click", () => {
      stream.textContent = "";
      if (stream._ccPane) stream._ccPane.clearEvicted();
    });
    stream.parentNode.insertBefore(clear, stream);
  }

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

  function historyView(id, empty, columns) {
    const table = document.getElementById(id);
    const rows = document.getElementById(id + "-rows");
    const newer = document.getElementById(id + "-newer");
    const older = document.getElementById(id + "-older");
    const clear = document.getElementById(id + "-clear");
    const state = document.getElementById(id + "-state");
    const retention = document.getElementById(id + "-retention");
    let records = [];
    let start = 0;
    let latest = 0;
    let clearedThrough = 0;

    function showPage(offset) {
      start = offset;
      const end = Math.min(start + pageSize, records.length);
      newer.disabled = start === 0;
      older.disabled = end === records.length;
      clear.disabled = table.hidden = records.length === 0;
      rows.textContent = "";
      for (let i = start; i < end; i++) {
        const record = records[records.length - 1 - i];
        const row = document.createElement("tr");
        const time = new Date(record.at * 1000).toLocaleString();
        for (const value of [time, ...columns(record)]) {
          const cell = document.createElement("td");
          cell.textContent = value || "—";
          row.appendChild(cell);
        }
        rows.appendChild(row);
      }
      state.textContent = records.length
        ? `${start + 1}–${end} of ${records.length}, newest first`
        : clearedThrough ? "No new entries since you cleared this view." : empty;
    }

    newer.addEventListener("click", () => showPage(start - pageSize));
    older.addEventListener("click", () => showPage(start + pageSize));
    clear.addEventListener("click", () => {
      clearedThrough = latest;
      records = [];
      showPage(0);
    });

    return {
      message(text) {
        records = [];
        showPage(0);
        retention.textContent = "";
        state.textContent = text;
      },
      update(data, note) {
        latest = data.latest;
        if (latest < clearedThrough) clearedThrough = 0;
        records = data.records.filter(record => record.sequence > clearedThrough);
        retention.textContent = note;
        showPage(0);
      }
    };
  }

  const events = historyView("xc-events", "No target or rule events this session.", r => [describe(r)]);
  const actions = historyView("xc-actions", "No actions this session.",
    r => [r.action, r.target, r.port, r.status]);

  async function loadEvents() {
    if (refresh.disabled) return;
    refresh.disabled = true;
    events.message("Loading events…");
    actions.message("Loading actions…");
    try {
      const response = await fetch("/api/event-log?actions=1", { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (data.kept === false) {
        events.message("Cross-Comm event history is unavailable.");
        actions.message("Action history is unavailable.");
        return;
      }
      events.update(data, data.message ||
        `The app keeps the latest ${data.targets.limit} target events and ${data.rules.limit} rule events.`);
      const log = data.actions;
      actions.update(log, `The app keeps the latest ${log.limit} actions.` +
        (log.dropped ? ` Older entries removed from memory: ${log.dropped}.` : ""));
    } catch {
      events.message("Could not load events. Select Refresh to try again.");
      actions.message("Could not load actions. Select Refresh to try again.");
    } finally {
      refresh.disabled = false;
    }
  }

  refresh.addEventListener("click", loadEvents);
  function onSelection() {
    if (panel.classList.contains("on")) loadEvents();
  }
  if (typeof MutationObserver !== "undefined") {
    new MutationObserver(onSelection).observe(panel, { attributes: true, attributeFilter: ["class"] });
  }
  onSelection();
})();
