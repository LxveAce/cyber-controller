window.CCViews = window.CCViews || {};
window.CCViews["hunt-sense"] = function (ctx) {
  "use strict";
  const { getJSON } = ctx;

  const rows = document.getElementById("sense-rows");
  if (!rows) return;
  const room = document.getElementById("sense-room");
  const badge = document.getElementById("sense-occupied");
  const summary = document.getElementById("sense-summary");
  const checked = document.getElementById("sense-checked");
  let snapshotTime = "";
  let request = 0;

  function cell(row, value, className) {
    const td = document.createElement("td");
    td.className = className;
    td.textContent = value;
    row.appendChild(td);
  }

  function validReading(node) {
    return node && typeof node.node_id === "string" && node.node_id.trim() &&
      typeof node.presence === "boolean" && typeof node.fresh === "boolean" &&
      node.occupied === (node.fresh && node.presence);
  }

  function snapshot(nodes) {
    snapshotTime = new Date().toLocaleString();
    checked.textContent = "Checked " + snapshotTime;
    rows.textContent = "";
    nodes.forEach(function (node) {
      const row = document.createElement("tr");
      cell(row, node.node_id, "mono");
      cell(row, node.fresh ? "Fresh" : "Stale", node.fresh ? "con" : "off");
      cell(row, node.presence ? "Present" : "None detected", "r");
      cell(row, Number.isFinite(node.motion) ? node.motion.toFixed(2) : "—", "r mono");
      cell(row, Number.isFinite(node.confidence) ? node.confidence.toFixed(2) : "—", "r mono");
      cell(row, node.tier || "—", "r dim");
      rows.appendChild(row);
    });
  }

  function rejections(items, dropped) {
    const reasons = document.getElementById("sense-reasons");
    reasons.textContent = "";
    items.forEach(function (item) {
      const li = document.createElement("li");
      const when = Number.isFinite(item.said_at) ? new Date(item.said_at * 1000).toLocaleString() : "Time unknown";
      li.textContent = when + " · " + item.port + " · " + item.words;
      reasons.appendChild(li);
    });
    document.getElementById("sense-dropped").textContent = dropped > 0 ? "Older entries omitted · " + dropped : "";
    document.getElementById("sense-rejections").hidden = !items.length && !(dropped > 0);
  }

  function render(data) {
    const nodes = data && data.supported !== false && Array.isArray(data.nodes) ? data.nodes : null;
    const rejected = data && Array.isArray(data.not_taken)
      ? data.not_taken.filter(item => item && typeof item.port === "string" && typeof item.words === "string") : [];
    rejections(rejected, data && data.not_taken_dropped);
    room.textContent = "—";
    badge.textContent = "Room unavailable";
    badge.className = "chip";
    summary.textContent = "No reliable occupancy reading.";
    if (!nodes || !nodes.length || !nodes.every(validReading)) {
      if (!nodes) summary.textContent = "Could not load sensing data.";
      else if (!nodes.length) summary.textContent = rejected.length
        ? "No accepted reading. See rejected readings below."
        : "No readings available. Connect a sensing node.";
      if (snapshotTime) checked.textContent = "Historical · checked " + snapshotTime;
      return;
    }

    snapshot(nodes);
    const fresh = nodes.filter(n => n.fresh);
    if (!fresh.length) {
      badge.textContent = "Room unknown";
      summary.textContent = "All readings are stale.";
      return;
    }
    const occupied = fresh.filter(n => n.presence).length;
    const s = data.summary;
    if (!s || s.any_occupied !== (occupied > 0) || s.fresh !== fresh.length ||
        s.total !== nodes.length || s.occupied !== occupied) return;
    room.textContent = "At last check";
    if (!occupied && fresh.length < nodes.length) {
      badge.textContent = "Room unknown";
      summary.textContent = fresh.length + "/" + nodes.length + " fresh. Other readings are stale.";
      return;
    }
    badge.textContent = occupied ? "● OCCUPIED" : "○ clear";
    badge.className = occupied ? "chip on" : "chip";
    summary.textContent = fresh.length + "/" + nodes.length + " fresh · " + occupied + " reporting presence";
  }

  function refresh() {
    const current = ++request;
    return getJSON("/api/sensing").then(function (data) {
      if (current === request) render(data);
    }).catch(function () {
      if (current === request) render(null);
    });
  }
  window.__ccRefreshSense = refresh;
  window.__ccRenderSense = render;
  refresh();
};
