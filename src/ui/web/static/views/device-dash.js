window.CCViews = window.CCViews || {};
window.CCViews["device-dash"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const {
    connectionText, refreshArmed, renderGatePanel, renderIdentifyPanel, refreshSafetyState,
    postJSON, connectMessage, gaugeColor, getJSON, invalidateSubscription,
    resubscribeSubscription, unbindTerminalEl, bindTerminal, wireBtn
  } = ctx;

  // Keyboard focus and the port chosen for an action can differ.
  var selectedPort = null;
  var lastDevices = [];
  var deviceInventory = { status: "loading", issued: 0, settled: 0 };
  function replacePickerRows(container, html) {
    if (container._ccPickerHtml === html) return;
    var active = document.activeElement;
    var key = container.contains(active) ? active.getAttribute("data-picker-port") : null;
    var restore = key !== null && container.getClientRects().length > 0;
    container.innerHTML = html;
    container._ccPickerHtml = html;
    if (restore) {
      var buttons = container.querySelectorAll("button[data-picker-port]");
      var next = null;
      buttons.forEach(function (button) {
        if (button.getAttribute("data-picker-port") === key) next = button;
      });
      // Moving focus after removal does not select another device or run an action.
      (next || buttons[0] || container).focus({ preventScroll: true });
    }
  }
  function devicePickerRow(d, port) {
    var selected = d.port === port;
    // A board registered on the port carries the name the app gives it, which a start sends.
    return '<tr data-port="' + esc(d.port) + '"' + (d.board ? ' data-board="' + esc(d.board) + '"' : "") +
      ' class="dev-row' + (selected ? " sel" : "") +
      '"><td class="' + (d.connected ? "con" : "off") + '"><button type="button" class="device-pick" data-picker-port="' +
      esc(d.port) + '" aria-pressed="' + selected + '"><span aria-hidden="true">' +
      (d.connected ? "●" : "○") + '</span><span>' + esc(d.port) + " — " +
      esc(d.name || d.firmware || "device") + '</span></button></td></tr>';
  }
  var devMsg = document.getElementById("dash-dev-msg");
  function setDevMsg(text, isErr) {
    if (!devMsg) return;
    devMsg.textContent = text || "";
    devMsg.style.color = isErr ? "var(--red)" : "var(--dim)";
  }
  // Connect and Disconnect follow the row the user picked. A disconnected
  // port can still be the intended target of Connect, so keep the choice
  // until the port disappears from inventory. The terminal needs a live
  // connection and can fall back to the first connected device while
  // the selection is offline. Changing the selection to match that
  // fallback would redirect the next action to the wrong port.
  function applySelectedDevice() {
    if (selectedPort && !lastDevices.some(function (d) { return d.port === selectedPort; })) {
      selectedPort = null;   // a disconnect alone preserves the selection
    }
    document.querySelectorAll("#dash-devices .dev-row").forEach(function (r) {
      r.classList.toggle("sel", r.dataset.port === selectedPort);
      var button = r.querySelector(".device-pick");
      if (button) button.setAttribute("aria-pressed", String(r.dataset.port === selectedPort));
    });
    var selDev = lastDevices.filter(function (d) { return d.port === selectedPort; })[0] || null;
    var streamDev = (selDev && selDev.connected)
      ? selDev
      : lastDevices.filter(function (d) { return d.connected; })[0] || null;
    updateSelectedPanel(selDev);
    subscribeSerial(streamDev ? streamDev.port : null, streamDev ? streamDev.firmware : null);
  }
  function reportedText(value) {
    return typeof value === "string" ? value.trim() : "";
  }
  var devTable = document.getElementById("dash-devices");
  function renderDevicePicker(devices) {
    if (!devTable) return;
    if (devices.length && devices.length === lastDevices.length && devices.every(function (d, i) {
      var prev = lastDevices[i];
      return d.port === prev.port && d.board === prev.board && d.connected === prev.connected &&
        d.name === prev.name && d.firmware === prev.firmware;
    })) return;

    var groups = new Map();
    devices.forEach(function (d) {
      var label = reportedText(d.firmware);
      if (!groups.has(label)) groups.set(label, []);
      groups.get(label).push(d);
    });

    var active = document.activeElement;
    var focused = devTable.contains(active) && devTable.getClientRects().length ? active.dataset.pickerPort : null;
    var rows = [];
    var first, next;
    function addRow(device) {
      var row = document.createElement("tr");
      if (device) {
        row.className = "dev-row";
        row.dataset.port = device.port;
      }
      rows.push(row);
      return row.appendChild(document.createElement("td"));
    }
    groups.forEach(function (group, label) {
      var heading = addRow().appendChild(document.createElement("h4"));
      heading.textContent = "Firmware: " + (label || "Unknown");
      group.forEach(function (d) {
        var cell = addRow(d);
        cell.className = d.connected ? "con" : "off";
        var button = cell.appendChild(document.createElement("button"));
        button.type = "button";
        button.className = "device-pick";
        button.dataset.pickerPort = d.port;
        if (d.board) button.dataset.board = d.board;
        button.setAttribute("aria-pressed", String(d.port === selectedPort));
        var dot = button.appendChild(document.createElement("span"));
        dot.setAttribute("aria-hidden", "true");
        dot.textContent = d.connected ? "●" : "○";
        var name = button.appendChild(document.createElement("span"));
        name.textContent = d.port + " — " + (d.name || label || "device");
        if (!first) first = button;
        if (d.port === focused) next = button;
      });
    });
    if (!devices.length) {
      var empty = addRow();
      empty.className = "off";
      empty.textContent = "○ no devices — press Scan Ports";
    }
    devTable.replaceChildren(...rows);
    if (focused) (next || first || devTable).focus({ preventScroll: true });
  }
  function reportedDetails(device) {
    var t = device.telemetry;
    if (!t || typeof t !== "object" || Array.isArray(t)) t = {};
    var parts = [];
    ["board", "chip", "fw", "ui"].forEach(function (key) {
      var value = reportedText(t[key]);
      if (value) parts.push(key + " " + value);
    });
    if (t.ops && typeof t.ops === "object" && !Array.isArray(t.ops)) {
      var counts = ["ready", "planned", "attachable_unavailable"].map(function (key) {
        var count = t.ops[key];
        return Number.isSafeInteger(count) && count >= 0 ? String(count) : "—";
      });
      if (counts.some(function (count) { return count !== "—"; })) parts.push("ops " + counts.join("/"));
    }
    if (Number.isSafeInteger(t.heap) && t.heap >= 0) parts.push("heap " + Math.floor(t.heap / 1024) + " KB");
    return parts.join("  ·  ");
  }
  function readinessText(device) {
    var report = device.readiness;
    return report && report.label && report.summary ?
      report.label + " · " + report.summary : "Readiness unavailable";
  }
  function renderDeviceHealth(devices) {
    var rows = document.getElementById("dash-health-rows");
    if (!rows) return;
    rows.textContent = "";
    function fullRow(text) {
      var cell = rows.insertRow().insertCell();
      cell.colSpan = 4;
      cell.textContent = text;
    }
    if (!devices) return fullRow("Device health unavailable");
    if (!devices.length) return fullRow("no devices attached");
    devices.forEach(function (d) {
      var row = rows.insertRow();
      var port = row.insertCell();
      port.className = d.connected ? "mono con" : "mono off";
      port.textContent = d.port;
      var firmware = row.insertCell();
      if (!d.connected) firmware.className = "off";
      firmware.textContent = d.firmware || "—";
      for (var i = 0; i < 2; i++) {
        var cell = row.insertCell();
        cell.className = "r off";
        cell.textContent = "--";
      }
      fullRow(readinessText(d));
    });
  }
  function updateSelectedPanel(selDev) {
    var selTitle = document.getElementById("sel-title");
    if (!selTitle) return;
    var status = deviceInventory.status;
    var messages = {
      loading: "Loading device inventory…",
      ready: "",
      stale: "Device inventory could not refresh; showing the last successful read.",
      unavailable: "Device inventory is unavailable. Try Scan Ports again.",
      unauthorized: "Sign in again to load device details.",
    };
    var notice = document.getElementById("sel-inventory-status");
    notice.textContent = messages[status];
    notice.hidden = !messages[status];
    var show = !!(selectedPort && selDev && status !== "unauthorized");
    document.getElementById("sel-body").hidden = !show;
    document.getElementById("sel-empty").hidden = show;
    document.getElementById("sel-empty").textContent = status === "unauthorized" ?
      "Selected device details are unavailable." : "Select a device to view its reported details.";
    var fw = show ? reportedText(selDev.firmware) || reportedText(selDev.name) : "";
    selTitle.textContent = status === "unauthorized" ? "sign-in required" : !show ? "none selected" :
      selectedPort + " · " + (selDev.connected ? fw || "device" : "disconnected");
    var connection = document.getElementById("sel-connection");
    connection.textContent = "";
    connection.classList.toggle("on", !!(show && selDev.connected && status === "ready"));
    if (show) connection.textContent = (ctx.connectionLine || connectionText)(selDev);
    var arrivalNote = document.getElementById("sel-arrival-note");
    if (arrivalNote) arrivalNote.textContent = show ? (selDev.arrival_note || "") : "";
    document.getElementById("sel-readiness").textContent = show && status === "ready" ? readinessText(selDev) : "";
    var detected = document.getElementById("sel-detected-chip");
    var detectedChip = show ? reportedText(selDev.detected_chip) : "";
    detected.hidden = !detectedChip;
    detected.textContent = detectedChip ? "Detected chip · " + detectedChip : "";
    document.getElementById("sel-cap-label").textContent = show && !selDev.connected ?
      "Previously reported capabilities" : "Reported capabilities";
    var caps = document.getElementById("sel-capabilities");
    caps.textContent = "";
    if (show) {
      var reported = Array.isArray(selDev.runtime_capabilities) ? selDev.runtime_capabilities : [];
      var labels = Array.from(new Set(reported.map(reportedText).filter(Boolean).map(function (s) { return s.toUpperCase(); }))).sort();
      labels.forEach(function (label) {
        var chip = document.createElement("span");
        chip.className = "chip cap";
        chip.textContent = label;
        caps.appendChild(chip);
      });
      if (!labels.length) caps.textContent = "No capabilities reported";
    }
    document.getElementById("sel-detail-label").textContent = show && !selDev.connected ?
      "Previously reported details" : "Last reported details";
    document.getElementById("sel-detail").textContent = show ? reportedDetails(selDev) || "No details reported" : "";
    refreshArmed();
    renderGatePanel();
    renderIdentifyPanel(show ? selDev : null);
    refreshSafetyState();   // rides the device poll, so a board that reboots into its prompt shows up
  }
  // The device list can flag a gate before the safety state explains it.
  function renderConnection() {
    var selDev = lastDevices.filter(function (d) { return d.port === selectedPort; })[0];
    var connection = document.getElementById("sel-connection");
    if (connection && selDev && connection.textContent) {
      connection.textContent = (ctx.connectionLine || connectionText)(selDev);
    }
  }
  if (devTable) {
    devTable.addEventListener("click", function (e) {
      var row = e.target.closest("tr.dev-row");
      if (!row || !row.dataset.port) return;
      selectedPort = row.dataset.port;
      setDevMsg("selected " + selectedPort);
      applySelectedDevice();
    });
  }
  wireBtn("dash-connect", function () {
    if (!selectedPort) { setDevMsg("select a device first", true); return; }
    var port = selectedPort;
    if (!window.confirm("Connect to " + port + "?\n\nOpening the port can restart the board. " +
        "An optional probe may count as a password attempt.")) return;
    setDevMsg("connecting " + port + "…");
    postJSON("/api/connect", { port: port })
      .then(function (r) {
        // Connect normally listens without writing. An optional probe can change
        // that. A Dead Man's Switch prompt calls for Unlock instead of Identify.
        setDevMsg(connectMessage(port, r));
        refreshDevices();
      })
      .catch(function (err) { setDevMsg("connect failed: " + err, true); });
  });
  wireBtn("dash-disconnect", function () {
    if (!selectedPort) { setDevMsg("select a device first", true); return; }
    setDevMsg("disconnecting " + selectedPort + "…");
    postJSON("/api/disconnect", { port: selectedPort })
      .then(function () { setDevMsg("disconnected " + selectedPort); refreshDevices(); })
      .catch(function (err) { setDevMsg("disconnect failed: " + err, true); });
  });
  wireBtn("dash-scan", function () {
    setDevMsg("scanning ports…");
    // Clear when the scan actually returns, not on a fixed timer that can blank a slow scan's result.
    refreshDevices().then(function () { setDevMsg(""); }).catch(function () { setDevMsg(""); });
  });

  // Clearing the shared pool affects this user's results. A later scan can refill it.
  wireBtn("pool-refresh", function () { ctx.refreshTargets(true); });
  wireBtn("pool-clear", function () {
    if (!window.confirm("Clear the shared target pool?\n\nThis removes the current scan results (re-scanning repopulates them).")) return;
    postJSON("/api/targets/clear", {}).then(function () { ctx.refreshTargets(true); }).catch(function () {});
  });

  function setGauge(metric, v, num, det, invert) {
    var g = document.querySelector('.gauge[data-metric="' + metric + '"]');
    if (!g) return;
    if (v == null) {
      g.style.setProperty("--v", 0);
      g.style.setProperty("--c", "var(--dim)");
      g.querySelector(".num").textContent = "--";
      g.querySelector(".det").textContent = det || "n/a";
      return;
    }
    g.style.setProperty("--v", v);
    g.style.setProperty("--c", gaugeColor(v, invert));
    g.querySelector(".num").textContent = num;
    g.querySelector(".det").textContent = det;
  }

  function renderGps(fix) {
    var gps = document.getElementById("dash-gps");
    if (!gps) return;
    var sure = fix && fix.has_fix && !fix.stale && fix.sure === true;
    gps.className = sure ? "con" : "dim";
    gps.textContent = (sure ? "● " : "○ ") + window.CCGeoMap.gpsStatus(fix);
  }

  var healthRequest = 0;
  function refreshHealth() {
    var request = ++healthRequest;
    return getJSON("/api/system-health").then(function (s) {
      if (request !== healthRequest) return;
      // A stale sample must not look like a current CPU reading.
      if (s.cpu_stale) {
        setGauge("cpu", 0, 0, "stale");
      } else {
        setGauge("cpu", Math.round(s.cpu_percent), Math.round(s.cpu_percent), s.cpu_percent.toFixed(1) + "%");
      }
      setGauge("ram", Math.round(s.memory_percent), Math.round(s.memory_percent),
        (s.memory_used_mb / 1024).toFixed(1) + "/" + Math.round(s.memory_total_mb / 1024) + " GB");
      setGauge("disk", Math.round(s.disk_percent), Math.round(s.disk_percent),
        s.disk_used_gb + "/" + s.disk_total_gb + " GB");
      if (s.battery_percent == null) {
        setGauge("batt", null, null, "no battery");
      } else {
        setGauge("batt", Math.round(s.battery_percent), Math.round(s.battery_percent), Math.round(s.battery_percent) + "%", true);
      }
      renderGps(s.gps);
    }).catch(function () {
      if (request === healthRequest) renderGps(null);
    });
  }

  function refreshDevices() {
    var request = ++deviceInventory.issued;
    return getJSON("/api/devices").then(function (devs) {
      if (!Array.isArray(devs)) throw new Error("Invalid device inventory");
      var ports = new Set();
      devs.forEach(function (d) {
        if (!d || typeof d !== "object" || Array.isArray(d) ||
            typeof d.port !== "string" || !d.port.trim() || ports.has(d.port) || typeof d.connected !== "boolean") {
          throw new Error("Invalid device inventory");
        }
        ["name", "firmware"].forEach(function (key) {
          if (d[key] != null && typeof d[key] !== "string") throw new Error("Invalid device label");
        });
        ports.add(d.port);
      });
      return devs;
    }).then(function (devs) {
      if (request < deviceInventory.settled) return;
      deviceInventory.settled = request;
      deviceInventory.status = "ready";
      // A device returning on the same port has a new serial connection.
      // Discard its subscription on disconnect and restore it on return,
      // including when the port disappears between inventory reads.
      var wasConnected = Object.create(null);
      lastDevices.forEach(function (d) { wasConnected[d.port] = d.connected; });
      devs.forEach(function (d) {
        if (wasConnected[d.port] === true && !d.connected) invalidateSubscription(d.port);
        if (wasConnected[d.port] === false && d.connected) resubscribeSubscription(d.port);
      });
      Object.keys(wasConnected).forEach(function (p) {
        if (wasConnected[p] && !devs.some(function (d) { return d.port === p; })) invalidateSubscription(p);
      });
      renderDevicePicker(devs);
      renderDeviceHealth(devs);

      var count = devs.length;
      var rc = document.getElementById("rail-device-count");
      if (rc) rc.textContent = count;

      lastDevices = devs;
      applySelectedDevice();
      if (ctx.huntSelection) ctx.huntSelection.control.setDevices(devs);
      if (window.__opSyncDevices) window.__opSyncDevices(devs);
      if (window.__fwSyncPorts) window.__fwSyncPorts(devs);
      if (window.__termSyncDevices) window.__termSyncDevices(devs);
      if (window.__macroSyncDevices) window.__macroSyncDevices(devs);
      if (window.__rulesSyncDevices) window.__rulesSyncDevices(devs);
      if (window.__bcSyncDevices) window.__bcSyncDevices(devs);
    }, function (error) {
      if (request < deviceInventory.settled) return;
      deviceInventory.settled = request;
      if (error === 401 || error === 403) deviceInventory.status = "unauthorized";
      else if (deviceInventory.status !== "unauthorized") {
        deviceInventory.status = deviceInventory.status === "ready" || deviceInventory.status === "stale" ? "stale" : "unavailable";
      }
      renderDeviceHealth(null);
      updateSelectedPanel(lastDevices.filter(function (d) { return d.port === selectedPort; })[0] || null);
    });
  }

  // The terminal can follow a different port while the selection is offline.
  var dashTerm = document.getElementById("dash-term");
  function subscribeSerial(port, fw) {
    // Only the terminal header follows the stream. updateSelectedPanel
    // keeps the action target visible even when it's disconnected.
    var title = document.getElementById("term-title");
    if (!port) {
      if (title) title.textContent = "no device";
      unbindTerminalEl(dashTerm);
      ctx.dashBoundPort = null;
      return;
    }
    if (title) title.textContent = port + " — " + (fw || "device");
    if (ctx.dashBoundPort === port) return;
    unbindTerminalEl(dashTerm);   // release the old port before binding the new one
    ctx.dashBoundPort = port;
    bindTerminal(port, dashTerm, "[Connected to " + port + "]");
  }

  Object.assign(ctx, { setDevMsg, refreshHealth, refreshDevices, replacePickerRows, devicePickerRow, renderConnection });
  Object.defineProperties(ctx, {
    selectedPort: { get: function () { return selectedPort; } },
    lastDevices: { get: function () { return lastDevices; } }
  });
};
