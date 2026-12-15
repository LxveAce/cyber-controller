window.CCViews = window.CCViews || {};
window.CCViews["hunt-tail"] = function (ctx) {
  "use strict";
  const body = document.getElementById("tail-rows");
  const threshold = document.getElementById("tail-threshold");
  if (!body || !threshold) return;
  const value = document.getElementById("tail-value");
  const summary = document.getElementById("tail-summary");
  const ignored = new Set();
  let hits = null;
  let request = 0;

  function pageOnly() {
    document.getElementById("tail-scope").textContent =
      "Tab storage unavailable. The threshold and ignored devices may reset on reload.";
  }

  try {
    const saved = JSON.parse(window.sessionStorage.getItem("cc.tail"));
    if (saved && Number.isFinite(saved.threshold) && saved.threshold >= 0 && saved.threshold <= 1) {
      threshold.value = saved.threshold;
    }
    if (saved && Array.isArray(saved.ignored)) {
      for (const device of saved.ignored) {
        if (typeof device === "string" && device) ignored.add(device);
      }
    }
  } catch (_) { pageOnly(); }

  function save() {
    try {
      window.sessionStorage.setItem("cc.tail", JSON.stringify({
        threshold: Number(threshold.value), ignored: Array.from(ignored),
      }));
    } catch (_) { pageOnly(); }
  }

  function deviceButton(device, restore) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = restore ? "Restore " + device : "Ignore";
    button.addEventListener("click", function () {
      if (restore) ignored.delete(device);
      else ignored.add(device);
      save();
      renderIgnored();
      renderHits();
    });
    return button;
  }

  function renderIgnored() {
    document.getElementById("tail-ignored").hidden = !ignored.size;
    document.getElementById("tail-ignored-count").textContent = ignored.size;
    const restore = document.getElementById("tail-restore");
    restore.textContent = "";
    for (const device of ignored) restore.appendChild(deviceButton(device, true));
  }

  function renderHits() {
    if (!hits) return;
    const visible = hits.filter(h => !ignored.has(h.device));
    summary.textContent = visible.length
      ? visible.length + (visible.length === 1 ? " device shown" : " devices shown")
      : "No devices match these filters.";
    body.textContent = "";
    for (const hit of visible) {
      const row = body.insertRow();
      row.insertCell().textContent = hit.device;
      row.insertCell().textContent = hit.label || "—";
      const score = row.insertCell();
      score.className = "r field-warn";
      score.textContent = hit.persistence.toFixed(2);
      const windows = row.insertCell();
      windows.className = "r";
      windows.textContent = hit.windows;
      row.insertCell().appendChild(deviceButton(hit.device, false));
    }
  }

  function refreshTails() {
    const current = ++request;
    const minimum = Number(threshold.value).toFixed(2);
    value.textContent = minimum;
    if (!hits) summary.textContent = "Loading observations…";
    return ctx.getJSON("/api/tails?min_persistence=" + minimum).then(function (data) {
      if (current !== request) return;
      hits = data;
      renderHits();
    }).catch(function () {
      if (current !== request) return;
      hits = null;
      body.textContent = "";
      summary.textContent = "Device observations unavailable.";
    });
  }

  threshold.addEventListener("input", function () {
    value.textContent = Number(threshold.value).toFixed(2);
  });
  threshold.addEventListener("change", function () {
    save();
    hits = null;
    body.textContent = "";
    refreshTails();
  });
  renderIgnored();
  window.__ccRefreshTails = refreshTails;
  refreshTails();
};
