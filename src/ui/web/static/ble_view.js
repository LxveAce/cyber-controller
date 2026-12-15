(function (views) {
  "use strict";

  const mountReports = views["hunt-ble"];
  const by = {
    rssi: (a, b) => (b.rssi ?? -Infinity) - (a.rssi ?? -Infinity),
    recent: (a, b) => b.last_seen - a.last_seen,
    hits: (a, b) => b.hits - a.hits,
    name: (a, b) => Number(!a.name) - Number(!b.name) || a.name.localeCompare(b.name),
  };

  function drawSignal(cell, points, newest) {
    const canvas = document.createElement("canvas");
    canvas.width = 188;
    canvas.height = 56;
    canvas.setAttribute("aria-hidden", "true");
    cell.appendChild(canvas);
    const values = points.map(point => point[1]);
    const low = Math.min(...values), high = Math.max(...values);
    const summary = document.createElement("div");
    summary.textContent = points.length === 1 ? low + " dBm (one sample)" :
      low + " to " + high + " dBm (" + points.length + " samples)";
    cell.appendChild(summary);

    const pen = canvas.getContext("2d");
    if (!pen) return;
    pen.strokeStyle = "#4c357d";
    for (const y of [4, 28, 52]) pen.strokeRect(4, y, 180, 0);
    pen.fillStyle = pen.strokeStyle = "#c4b5fd";
    pen.lineWidth = 2;
    pen.beginPath();
    for (const [time, rssi] of points) {
      const x = 184 - (newest - time) * 3;
      const y = 4 + Math.max(0, Math.min(120, -rssi)) * 0.4;
      pen.lineTo(x, y);
      pen.fillRect(x - 2, y - 2, 4, 4);
    }
    pen.stroke();
  }

  views["hunt-ble"] = function (ctx) {
    mountReports(ctx);
    const refreshReports = ctx.refreshBleObservations;
    const body = document.getElementById("ble-signal-rows");
    const status = document.getElementById("ble-signal-status");
    const sort = document.getElementById("ble-signal-sort");
    const pause = document.getElementById("ble-signal-pause");
    const clear = document.getElementById("ble-signal-clear");
    let snapshot = null;
    let message = "Waiting for signal data.";
    let paused = false;
    let pending = null;
    let clearedThrough = -Infinity;

    function renderSignals() {
      const prefix = paused ? "Paused. " : "";
      body.textContent = "";
      if (!snapshot) {
        clear.disabled = true;
        status.textContent = prefix + message;
        return;
      }
      const series = new Map();
      let newest = clearedThrough;
      for (const [addr, samples] of Object.entries(snapshot.series)) {
        const points = samples.filter(([time, rssi]) =>
          Number.isFinite(time) && time > clearedThrough && Number.isFinite(rssi));
        if (!points.length) continue;
        series.set(addr, points);
        newest = Math.max(newest, points[points.length - 1][0]);
      }
      clear.disabled = !series.size;
      for (const device of snapshot.rows.slice().sort(by[sort.value])) {
        const row = body.insertRow();
        row.insertCell().textContent = device.name || "Unnamed";
        row.insertCell().textContent = device.addr;
        row.insertCell().textContent = device.hits;
        row.insertCell().textContent = Number.isFinite(device.rssi) ? device.rssi + " dBm" : "Unknown";
        const cell = row.insertCell();
        if (series.has(device.addr)) drawSignal(cell, series.get(device.addr), newest);
        else cell.textContent = "—";
      }
      status.textContent = prefix +
        (!snapshot.rows.length ? "No devices reported." :
          !series.size ? "Waiting for new signal samples." :
          "Plotting " + series.size + " of " + snapshot.rows.length + " devices.");
    }

    async function refreshSignals() {
      if (paused || pending || document.hidden) return;
      const request = pending = ctx.getJSON("/api/analyzers");
      try {
        const result = await request;
        if (request !== pending) return;
        snapshot = result.ble;
      } catch (error) {
        if (request !== pending) return;
        snapshot = null;
        message = error === 401 || error === 403 ?
          "Sign in again to see signal history." : "Signal history could not refresh.";
      } finally {
        if (request === pending) pending = null;
      }
      renderSignals();
    }

    sort.addEventListener("change", renderSignals);
    pause.addEventListener("click", function () {
      paused = !paused;
      pending = null;
      pause.textContent = paused ? "Resume plot" : "Pause plot";
      renderSignals();
      if (!paused) refreshSignals();
    });
    clear.addEventListener("click", function () {
      pending = null;
      for (const row of snapshot.rows) clearedThrough = Math.max(clearedThrough, row.last_seen);
      renderSignals();
    });
    window.addEventListener("pagehide", function () { pending = null; });
    ctx.refreshBleObservations = function (replace) {
      refreshSignals();
      return refreshReports(replace);
    };
  };
})(window.CCViews);
