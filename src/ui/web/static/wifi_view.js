(function () {
  "use strict";

  const hunt = document.getElementById("view-hunt");
  const wifi = document.getElementById("subpanel-hunt-wifi");
  const tiles = document.getElementById("hunt-wifi-tiles");
  if (!hunt || !wifi || !tiles) return;

  const poolStatus = wifi.querySelector("[data-target-status]");
  const sort = document.getElementById("wifi-sort");
  const pause = document.getElementById("wifi-pause");
  const status = document.getElementById("wifi-status");
  const summary = document.getElementById("wifi-summary");
  const channels = document.getElementById("wifi-channels");
  const body = document.getElementById("wifi-aps");
  const previous = document.getElementById("wifi-prev");
  const next = document.getElementById("wifi-next");
  const range = document.getElementById("wifi-range");
  const pageSize = 12;
  let page = 0;
  let snapshot = null;
  let paused = false;
  let pending = null;

  // Hunt renders both tables in snapshot order, including targets without a selection key.
  function showPoolPorts() {
    const pool = document.getElementById("hunt-targets-rows");
    const rows = document.getElementById("hunt-wifi-rows").rows;
    if (rows.length === 1 && rows[0].cells.length === 1) {
      rows[0].cells[0].colSpan = 8;
      return;
    }
    if (rows[0]?.cells.length !== 7) return;
    let index = 0;
    for (const target of pool.rows) {
      const type = target.cells[1]?.textContent;
      if (type !== "AP" && type !== "Client") continue;
      const row = rows[index++];
      if (!row) break;
      row.insertCell().textContent = row.dataset.targetKey === target.dataset.targetKey ?
        target.cells[7].textContent : "—";
    }
  }

  const grades = ["strong", "weak", "open", "unknown"];
  const order = {
    recent: (a, b) => b.last_seen - a.last_seen,
    channel: (a, b) => (a.channel ?? Infinity) - (b.channel ?? Infinity),
    clients: (a, b) => b.clients - a.clients,
    ssid: (a, b) => Number(!a.ssid) - Number(!b.ssid) || a.ssid.localeCompare(b.ssid) || a.bssid.localeCompare(b.bssid),
    grade: (a, b) => grades.indexOf(a.security_grade) - grades.indexOf(b.security_grade),
  };

  function showAccessPoints() {
    // The API supplies strongest first, also the tie breaker for the stable sorts.
    let rows = snapshot ? snapshot.rows : [];
    if (sort.value !== "rssi") rows = rows.slice().sort(order[sort.value]);
    page = Math.max(0, Math.min(page, Math.ceil(rows.length / pageSize) - 1));
    const start = page * pageSize;
    const end = Math.min(start + pageSize, rows.length);
    previous.disabled = page === 0;
    next.disabled = end === rows.length;
    const position = rows.length ? `${start + 1}–${end} of ${rows.length}` : "";
    if (range.textContent !== position) range.textContent = position;
    body.textContent = "";
    if (snapshot && !rows.length) {
      const empty = body.insertRow().insertCell();
      empty.colSpan = 7;
      empty.textContent = "No access points reported yet.";
    }
    for (const ap of rows.slice(start, end)) {
      const row = body.insertRow();
      for (const value of [ap.ssid || "(unnamed)", ap.bssid, ap.channel, ap.rssi,
                           ap.encryption || "—", ap.security_grade, ap.clients]) {
        row.insertCell().textContent = value ?? "—";
      }
    }
  }

  function showAnalyzer(data, message) {
    snapshot = data;
    if (status.textContent !== message) status.textContent = message;
    pause.disabled = !data;
    showAccessPoints();
    channels.textContent = "";
    summary.textContent = "";
    if (!data) return;
    const s = data.summary;
    summary.textContent = `${s.total} access points · ${s.fresh} heard in 30 s · ${s.clients} clients · ${s.open} open networks`;
    const peak = Math.max(1, ...data.channels.map(c => c.count));
    for (const { channel, count, strongest } of data.channels) {
      const label = document.createElement("label");
      label.textContent = `Ch ${channel} · ${count}` + (strongest == null ? "" : ` · ${strongest} dBm`);
      label.appendChild(document.createElement("br"));
      const bar = document.createElement("meter");
      bar.max = peak;
      bar.value = count;
      label.appendChild(bar);
      channels.appendChild(label);
    }
  }

  function cancelRead() {
    if (pending) pending.abort();
    pending = null;
  }

  function signedOut() {
    cancelRead();
    paused = false;
    pause.textContent = "Pause analyzer";
    showAnalyzer(null, "Sign in again to load the analyzer.");
  }

  async function refreshWifi() {
    if (paused || document.hidden || !hunt.classList.contains("on") || !wifi.classList.contains("on")) {
      cancelRead();
      return;
    }
    if (pending) return;
    const request = new AbortController();
    pending = request;
    const timeout = setTimeout(() => request.abort(), 10000);
    try {
      const response = await fetch("/api/analyzers", {
        signal: request.signal, cache: "no-store", redirect: "error", credentials: "same-origin",
      });
      if (pending !== request) return;
      if (response.status === 401 || response.status === 403) return signedOut();
      if (!response.ok) throw new Error();
      const { wifi: data } = await response.json();
      if (pending !== request) return;
      if (!Array.isArray(data.rows) || !Array.isArray(data.channels) ||
          data.summary?.total !== data.rows.length || data.rows.length > 4096 ||
          data.rows.some(ap => typeof ap.ssid !== "string" || typeof ap.bssid !== "string" ||
            !grades.includes(ap.security_grade)) ||
          data.channels.some(c => !Number.isSafeInteger(c.count) || c.count < 0)) throw new Error();
      showAnalyzer(data, "Live");
    } catch {
      if (pending === request) showAnalyzer(null, "Analyzer unavailable. Try Reset view.");
    } finally {
      clearTimeout(timeout);
      if (pending === request) pending = null;
    }
  }

  sort.addEventListener("change", () => {
    page = 0;
    showAccessPoints();
  });
  previous.addEventListener("click", () => { page--; showAccessPoints(); });
  next.addEventListener("click", () => { page++; showAccessPoints(); });
  pause.addEventListener("click", () => {
    paused = !paused;
    pause.textContent = paused ? "Resume analyzer" : "Pause analyzer";
    status.textContent = paused ? "Paused" : "Refreshing…";
    refreshWifi();
  });
  document.getElementById("wifi-reset").addEventListener("click", () => {
    cancelRead();
    sort.value = "rssi";
    paused = false;
    pause.textContent = "Pause analyzer";
    showAnalyzer(null, "Loading…");
    refreshWifi();
  });

  const observer = new MutationObserver(records => {
    if (records.some(record => record.target === tiles)) {
      showPoolPorts();
      // Hunt publishes an empty snapshot with a visible status on loss of access.
      if (!poolStatus.hidden) return signedOut();
    }
    refreshWifi();
  });
  observer.observe(tiles, { childList: true });
  observer.observe(hunt, { attributeFilter: ["class"] });
  observer.observe(wifi, { attributeFilter: ["class"] });
  document.addEventListener("visibilitychange", refreshWifi);
  window.addEventListener("pagehide", cancelRead);
  window.addEventListener("pageshow", event => { if (event.persisted) refreshWifi(); });
  refreshWifi();
})();
