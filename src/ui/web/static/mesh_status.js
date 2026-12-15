(function () {
  "use strict";

  var generation = 0;
  var wasVisible = false;
  var selectedPort = "";

  function el(id) { return document.getElementById(id); }

  function meshVisible() {
    return !!(document.querySelector && document.querySelector('.view.on .sub.on[data-sub="mesh"]'));
  }

  function readMesh(path, port) {
    return fetch(path + (port ? "?port=" + encodeURIComponent(port) : ""), {
      headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }, credentials: "same-origin",
    }).then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); });
  }

  // An unavailable provider tells us nothing about physical connectivity.
  var REASONS = {
    "no-mesh-node": "No Meshtastic node has been identified.",
    "port-required": "Choose a Meshtastic node to read.",
    "not-a-mesh-port": "The selected port no longer has an identified Meshtastic node.",
    "resync-required": "The app missed part of the report. Reconnect the node to read it again.",
    "settings-not-read": "The app could not read the node settings. Reconnect the node to try again.",
    "provider-absent": "No mesh observation reader is available.",
    "provider-error": "The mesh observation reader is unavailable right now.",
    "owner-not-admitted": "No owned mesh node is admitted for reading yet.",
    "inventory-not-ready": "The mesh node's inventory is not ready (syncing or resync required).",
    "transport-uncertain": "The mesh transport is uncertain; no current observation.",
    "transport-retired": "The mesh session was retired; no current observation.",
  };

  function batteryLabel(b) {
    if (!b || b.state === "unknown") return "Battery: unknown";
    var voltage = Number.isFinite(b.voltage) ? " (" + b.voltage + " V)" : " (voltage unknown)";
    if (b.state === "external") return "Power: external" + voltage;
    if (b.state !== "percent" || !Number.isFinite(b.percent)) return "Battery: unknown";
    return "Battery: " + b.percent + "%" + voltage;
  }

  function linkLabel(l) {
    if (!l) return "Link SNR: not measured for the node itself";
    if (l.state !== "known" || !Number.isFinite(l.snr_db)) return "Link SNR: unknown";
    return "Link SNR: " + l.snr_db + " dB";
  }

  function timestamp(epoch) {
    if (!Number.isFinite(epoch) || epoch < 0) return "unknown";
    var date = new Date(epoch * 1000);
    if (!Number.isFinite(date.getTime())) return "unknown";
    return date.toISOString().replace("T", " ").replace(".000Z", " UTC");
  }

  function freshnessLabel(f) {
    if (!f) return "Last heard: unknown";
    var age = f.age_s;
    if (age === undefined && f.last_word_epoch === undefined) {
      if (f.clock === "ambiguous") return "Last heard: time uncertain (node clock)";
      if (f.last_heard_epoch != null) age = f.last_heard_age_s;
    }
    return Number.isFinite(age) && age >= 0 ? "Last heard: " + age + " s ago" : "Last heard: unknown";
  }

  function viewModel(s) {
    if (!s || s.available !== true || !s.identity || !Number.isInteger(s.identity.num)) {
      var reason = (s && s.reason) || "unknown";
      return { state: "unavailable", reason: reason,
               ports: reason === "port-required" && Array.isArray(s.ports) ? s.ports : [],
               message: REASONS[reason] || "Mesh status is unavailable." };
    }
    var radio = s.radio || {};
    var mesh = s.mesh || {};
    return {
      state: "ready",
      num: s.identity.num,
      name: s.identity.name || "unknown",
      nodeId: s.identity.node_id || "unknown",
      hardware: s.identity.hardware || "unknown",
      port: s.port || "unknown",
      battery: batteryLabel(s.battery),
      link: linkLabel(s.link),
      freshness: freshnessLabel(s.freshness),
      lastWord: timestamp(s.freshness && s.freshness.last_word_epoch),
      region: radio.region || "unknown",
      preset: radio.custom === true ? "custom" : radio.preset || "unknown",
      known: mesh.nodes_known ?? "unknown",
      direct: mesh.heard_directly ?? "unknown",
      transport: (s.readiness && s.readiness.transport) || "unknown",
    };
  }

  function line(text) {
    var d = document.createElement("div");
    d.className = "card2";
    d.textContent = text;
    return d;
  }

  function paint(vm) {
    var stateEl = el("mesh-status-state");
    if (stateEl) stateEl.textContent = vm.state;
    var body = el("mesh-status-body");
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    if (vm.state === "loading") { body.appendChild(line("Reading mesh status…")); return; }
    if (vm.state === "unavailable") {
      body.appendChild(line(vm.message));
      vm.ports.forEach(function (port) {
        if (typeof port !== "string" || !port) return;
        var button = document.createElement("button");
        button.type = "button";
        button.textContent = port;
        button.addEventListener("click", function () { selectedPort = port; refresh(); });
        body.appendChild(button);
      });
      return;
    }
    if (vm.state === "failed") { body.appendChild(line("Could not read mesh status — try Refresh.")); return; }
    body.appendChild(line(vm.name + "  (node " + vm.num + ")"));
    body.appendChild(line("ID: " + vm.nodeId + " · Hardware: " + vm.hardware + " · Port: " + vm.port + " (" + vm.transport + ")"));
    body.appendChild(line(vm.battery));
    body.appendChild(line(vm.freshness + " · App clock: " + vm.lastWord));
    body.appendChild(line("Battery measurement age: unknown"));
    body.appendChild(line("Region: " + vm.region + " · Modem preset: " + vm.preset));
    body.appendChild(line("Peers known: " + vm.known + " · Heard directly: " + vm.direct));
    body.appendChild(line(vm.link));
  }

  async function refresh() {
    var mine = ++generation;
    var list = window.CCMeshList;
    var auto = el("mesh-status-auto");
    if (auto) auto.hidden = !selectedPort;
    paint({ state: "loading" });
    if (list) list.paint("loading");
    var status;
    try {
      status = await readMesh("/api/mesh/status", selectedPort);
    } catch {
      if (mine !== generation) return;
      paint({ state: "failed" });
      if (list) list.paint("unavailable");
      return;
    }
    if (mine !== generation) return;
    var vm = viewModel(status);
    paint(vm);
    if (!list) return;
    if (vm.state !== "ready") return list.paint("unavailable");
    try {
      var data = await readMesh("/api/mesh/nodes", status.port);
      if (mine !== generation) return;
      if (!data || data.available !== true || data.port !== status.port || data.my_node_num !== vm.num) {
        list.paint("unavailable");
      } else {
        list.paint("ready", data);
      }
    } catch {
      if (mine === generation) list.paint("failed");
    }
  }

  function syncVisibility() {
    var vis = meshVisible();
    if (vis && !wasVisible) { wasVisible = true; refresh(); }
    else if (!vis && wasVisible) { wasVisible = false; generation++; }
  }

  window.CCMeshStatus = { refresh: refresh, syncVisibility: syncVisibility, viewModel: viewModel,
                          batteryLabel: batteryLabel, timestamp: timestamp };

  if (typeof document !== "undefined" && document.addEventListener) {
    document.addEventListener("DOMContentLoaded", function () {
      var btn = el("mesh-status-refresh");
      if (btn) btn.addEventListener("click", refresh);
      var auto = el("mesh-status-auto");
      if (auto) auto.addEventListener("click", function () { selectedPort = ""; refresh(); });
      syncVisibility();
    });
  }
})();
