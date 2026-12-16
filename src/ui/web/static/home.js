(function () {
  "use strict";
  const byId = id => document.getElementById(id);
  if (!byId("home-card") || location.username || location.password) return;

  const banner = byId("home-fallback");
  const faults = byId("home-faults");
  const tabStages = new Map([["launch", "Workspace startup"], ["panel", "Panel failure"]]);
  const launcherStages = new Map([
    ["startup", "Application startup"], ["desktop", "Desktop window"],
    ["browser", "Browser launch"], ["shutdown", "Shutdown"]
  ]);
  const validFault = (row, stages) => stages.has(row?.stage) &&
    Number.isFinite(row.at) && row.at > 0 && Number.isFinite(new Date(row.at * 1000).getTime());
  const faultLimit = 20;
  let tabFaults = [];
  try {
    const saved = JSON.parse(sessionStorage.getItem("cc.home.faults"));
    if (Array.isArray(saved)) tabFaults = saved.slice(0, faultLimit).filter(row => validFault(row, tabStages))
      .map(({ at, stage }) => ({ at, stage }));
  } catch {}

  function showFaults(node, rows, stages) {
    if (!Array.isArray(rows) || !rows.every(row => validFault(row, stages))) {
      node.textContent = "History unavailable.";
      return;
    }
    node.textContent = rows.length ? "" : "No faults recorded.";
    for (const row of rows.slice(0, faultLimit)) {
      const entry = document.createElement("div");
      entry.textContent = new Date(row.at * 1000).toLocaleString() + " · " + stages.get(row.stage);
      node.appendChild(entry);
    }
    if (rows.length >= faultLimit) {
      const note = document.createElement("p");
      note.textContent = stages === tabStages ? "This tab recorded its first 20 faults." : "Showing the latest 20 faults.";
      node.appendChild(note);
    }
  }

  function panelFailed() {
    if (!banner.hidden) return;
    const stage = document.readyState === "loading" ? "launch" : "panel";
    if (tabFaults.length < faultLimit) {
      tabFaults.unshift({ at: Date.now() / 1000, stage });
      try { sessionStorage.setItem("cc.home.faults", JSON.stringify(tabFaults)); } catch {}
      showFaults(byId("home-tab-faults"), tabFaults, tabStages);
    }
    byId("home-problem").textContent = "A workspace panel failed.";
    byId("main").prepend(banner);
    banner.hidden = false;
    banner.scrollIntoView({ block: "nearest" });
  }
  window.addEventListener("error", panelFailed);
  window.addEventListener("unhandledrejection", panelFailed);

  function openPage(view, sub) {
    try {
      const opened = window.CCPalette.showPage(view, sub ? { [view]: sub } : {});
      if (opened && view === "settings") {
        byId("set-check-now").focus();
        byId("set-update-status").scrollIntoView({ block: "center" });
      }
    } catch {
      panelFailed();
    }
  }

  const device = byId("view-device"), dash = byId("subpanel-device-dash");
  const onHome = () => device.classList.contains("on") && dash.classList.contains("on");
  byId("home-return").addEventListener("click", () => {
    if (!onHome()) openPage("device", "dash");
    if (!onHome()) {
      byId("home-problem").textContent = "Home could not open. Try Device, then Dashboard.";
      return;
    }
    banner.hidden = true;
    byId("home-heading").focus();
  });
  byId("home-files").addEventListener("click", () => openPage("drive", "files"));
  const recovery = byId("home-recovery-panel");
  const recoveryTitle = byId("home-recovery-title");
  byId("home-dismiss").addEventListener("click", () => {
    recovery.open = false;
    recoveryTitle.focus();
  });

  function jobTile(view, sub) {
    const button = document.createElement("button");
    button.type = "button";
    button.hidden = true;
    button.addEventListener("click", () => openPage(view, sub));
    byId("home-work").appendChild(button);
    return label => {
      button.hidden = !label;
      button.textContent = label || "";
    };
  }
  const driveTile = jobTile("drive", "session"), osTile = jobTile("device", "sw");
  const updateTile = jobTile("settings"), decoderTile = jobTile("radio", "decoders");
  const spectrumTile = jobTile("radio", "spectrum"), receiverTile = jobTile("radio", "receivers");

  const openStates = ["waiting", "running", "stopping"];
  let lastOffer = "";

  async function showDrives(page, signal) {
    const rows = page?.rows;
    const states = [...openStates, "stopped", "incomplete", "discarded"];
    const summary = byId("home-recovery");
    const interrupted = byId("home-interrupted");
    interrupted.textContent = "";
    recoveryTitle.textContent = "Startup recovery";
    driveTile("");
    if (!Array.isArray(rows) || !rows.every(row => states.includes(row?.state))) {
      summary.textContent = "Saved drive history unavailable. Use Refresh to try again.";
      return false;
    }
    const recent = rows.slice(0, 20);
    const recovered = recent.filter(row => row.origin === "recovered").length;
    const incomplete = recent.filter(row => row.state === "incomplete").length;
    const open = recent.some(row => openStates.includes(row.state));
    const live = open ? await readStatus("/api/drive/state", signal) : null;
    if (signal.aborted) return;
    const activeId = live?.active === true ? live.session?.id : null;
    const known = !open || live?.active === false || (typeof activeId === "string" && activeId.length > 0);
    driveTile(open && live?.active !== false && "Check drive status");
    const scope = rows.length > 20 ? "Latest 20 drives" : "Saved drives";
    summary.textContent = rows.length ? scope + " · " + recovered + " recovered · " + incomplete + " incomplete." :
      "No saved drives.";
    if (!known) summary.textContent += " Live drive status unavailable. Check Drive before resuming.";
    const candidates = recent.filter(row =>
      ["live", "recovered"].includes(row.origin) && typeof row.id === "string" && row.id &&
      row.id !== activeId && (row.state === "incomplete" || (openStates.includes(row.state) && known)));
    if (candidates.length) {
      const ids = candidates.map(row => row.id).join(", ");
      recoveryTitle.textContent = "Startup recovery · " + candidates.length + " interrupted";
      interrupted.textContent = "Interrupted drives · " + ids +
        ". In Files, find the drive ID in the session library to review it or choose Resume.";
      if (ids !== lastOffer) recovery.open = true;
      lastOffer = ids;
    }
    return known;
  }

  async function readStatus(url, signal) {
    const controller = new AbortController();
    const cancel = () => controller.abort();
    const timer = setTimeout(cancel, 10000);
    signal.addEventListener("abort", cancel);
    try {
      const response = await fetch(url, { signal: controller.signal, cache: "no-store" });
      if (response.ok) return await response.json();
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
      signal.removeEventListener("abort", cancel);
    }
  }

  const accessories = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Accessories and connections";
  const readings = document.createElement("div");
  readings.setAttribute("role", "status");
  const hardware = document.createElement("button");
  hardware.type = "button";
  hardware.textContent = "View Drive hardware";
  hardware.addEventListener("click", () => openPage("drive", "sources"));
  accessories.append(summary, readings, hardware);
  faults.before(accessories);
  accessories.addEventListener("toggle", () => refreshAccessories());

  function reading(text) {
    const row = document.createElement("div");
    row.textContent = text;
    readings.appendChild(row);
  }

  function showPorts(devices, health, scanners) {
    const ports = new Map();
    function note(port, text) {
      if (typeof port !== "string" || !port || port.endsWith("(no port)")) return;
      if (!ports.has(port)) ports.set(port, []);
      ports.get(port).push(text);
    }
    for (const device of devices) {
      note(device?.port, device?.connected === false ? "Present, disconnected" :
        device?.connected !== true ? "Connection unknown" :
        device.port_state === "gated" ? "Waiting at prompt" :
        device.health === "no-reply" ? "Possible stall · no reply" : "Connected");
      if (device?.connected === true && typeof device.link?.vbus === "boolean") {
        note(device.port, device.link.vbus ? "Last reported USB power present" : "Last reported USB power absent");
      }
    }
    if (!Array.isArray(health?.busy_ports) || !Array.isArray(health?.held_ports)) {
      reading("Board port reservations unavailable.");
    } else {
      for (const port of health.busy_ports) note(port, "Held by a board job");
      for (const port of health.held_ports) note(port, "A board tool may still hold this port");
    }
    if (scanners?.available !== true || !Array.isArray(scanners.links) || !Array.isArray(scanners.nodes)) {
      reading("Scanner links unavailable.");
    } else {
      for (const link of scanners.links) note(link?.port, "Held by a scanner");
      if (Array.isArray(scanners.candidates)) {
        for (const candidate of scanners.candidates) {
          if (candidate?.in_use === true) note(candidate.port, "In use outside Scanners");
        }
      }
      for (const node of scanners.nodes) {
        if (node?.link_state !== "lost" || !Number.isFinite(node.last_heard_at) ||
            node.last_heard_at <= 0 || typeof node.id !== "string") continue;
        const link = scanners.links.find(item => item?.node_id === node.id);
        if (link) note(link.port, "Scanner link lost");
        else reading("Scanner " + node.id + " · link lost");
      }
    }
    for (const [port, states] of ports) reading(port + " · " + states.join(" · "));
  }

  function showReceivers(radio) {
    if (!radio?.owners || typeof radio.owners !== "object" || Array.isArray(radio.owners) ||
        !Array.isArray(radio.operations)) {
      reading("Receiver reservations unavailable.");
      return;
    }
    const receivers = new Map();
    for (const [id, owner] of Object.entries(radio.owners)) {
      if (typeof owner === "string" && owner) receivers.set(id, "Reserved by a radio job");
    }
    for (const op of radio.operations) {
      if (typeof op?.receiver_id !== "string" || !op.receiver_id) continue;
      const use = op.kind === "spectrum" ? "Held for a spectrum sweep" :
        op.kind === "calibrate" ? "Held for calibration" :
        op.kind === "check" ? "Held for a receiver check" : "Reserved by a radio job";
      receivers.set(op.receiver_id, use);
    }
    for (const [id, use] of receivers) reading("Receiver " + id + " · " + use);
  }

  function showHostRadios(host) {
    if (!host?.wifi || !host.ble || !host.deepscan) {
      reading("Could not read host radio status.");
      return;
    }
    const services = [["Wi-Fi", host.wifi], ["Bluetooth LE", host.ble], ["Deep scan", host.deepscan]];
    const status = services.map(([name, service]) => name + (service.available ? " available" : " unavailable"));
    reading("Host services · " + status.join(" · "));
    if (host.health?.restoration_uncertain) {
      reading("Adapter restoration unresolved. Check Host radios in Drive.");
    }
    if (host.ble.restarts > 0) {
      reading("Bluetooth LE · " + host.ble.restarts + " restarts · " + (host.ble.running ? "Running" : "Stopped"));
    }
    if (host.deepscan.requested && !host.deepscan.running) {
      reading("Deep scan requested but off. Check Host radios in Drive.");
    }
  }

  let accessoryRequest;
  async function refreshAccessories(radioStatus) {
    accessoryRequest?.abort();
    if (!accessories.open || document.hidden || !onHome()) return;
    accessoryRequest = new AbortController();
    const { signal } = accessoryRequest;
    readings.textContent = "Checking accessories…";
    const [inventory, health, scanners, radio, host] = await Promise.all([
      readStatus("/api/devices", signal), readStatus("/api/health", signal),
      readStatus("/api/scanners/state", signal), radioStatus || readStatus("/api/sdr/state", signal),
      readStatus("/api/hostradio/state?brief=1", signal)
    ]);
    if (signal.aborted || !accessories.open || document.hidden || !onHome()) return;
    readings.textContent = "";
    const devices = Array.isArray(inventory) ? inventory : [];
    if (!Array.isArray(inventory)) reading("Device status unavailable.");
    else if (!devices.length) reading("No devices detected.");
    showPorts(devices, health, scanners);
    showReceivers(radio);
    showHostRadios(host);
  }

  function showRadio(radio) {
    const operations = Array.isArray(radio?.operations) ? radio.operations : [];
    const decoders = radio?.available === true && Number.isSafeInteger(radio.active) && radio.active >= 0;
    decoderTile(decoders && radio.active && "Active decoders · " + radio.active);
    spectrumTile(operations.some(op => op?.kind === "spectrum") && "Spectrum sweep");
    receiverTile(operations.some(op => ["check", "calibrate"].includes(op?.kind)) && "Receiver check");
    return decoders && Array.isArray(radio.operations);
  }

  function showUpdates(update) {
    const known = ["idle", "downloading", "staged", "handed_over", "going_back", "failed"].includes(update?.phase);
    updateTile("");
    if (!known || !window.CCUpdatesCard) return false;
    updateTile(window.CCUpdatesCard.updateNotice(update));
    return true;
  }

  async function checkStage(name, response, render, signal) {
    const row = document.createElement("div");
    row.textContent = name + " · Checking…";
    byId("home-checks").appendChild(row);
    const data = await response;
    if (signal.aborted) return;
    let ready;
    try {
      ready = await render(data, signal);
    } catch {
      ready = false;
    }
    if (signal.aborted) return;
    row.textContent = name + (ready ? " · Ready" : " · Unavailable ");
    if (!ready) {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = "Open recovery";
      button.setAttribute("aria-controls", "home-recovery-panel");
      button.addEventListener("click", () => {
        recovery.open = true;
        recoveryTitle.focus();
      });
      row.appendChild(button);
    }
    return ready;
  }

  let request;
  async function refreshHome() {
    request?.abort();
    accessoryRequest?.abort();
    if (document.hidden || !onHome()) return;
    request = new AbortController();
    const { signal } = request;
    const status = byId("home-status");
    status.textContent = "Checking jobs…";
    byId("home-checks").textContent = "";
    const radioStatus = readStatus("/api/sdr/state", signal);
    refreshAccessories(radioStatus);
    const checks = await Promise.all([
      checkStage("Drive", readStatus("/api/drive/sessions?cursor=0&limit=21", signal), showDrives, signal),
      checkStage("Radio", radioStatus, showRadio, signal),
      checkStage("Updates", readStatus("/api/updates/install", signal), showUpdates, signal)
    ]);
    if (signal.aborted) return;
    osTile(byId("os-rescan")?.disabled && (!byId("os-retry").hidden ? "Check OS status" :
      !byId("os-preview").hidden ? "Review OS image" : "OS work in progress"));
    status.textContent = checks.includes(false) ? "Some jobs could not be checked." :
      byId("home-work").querySelector("button:not([hidden])") ? "" : "No active jobs reported.";
  }

  let launcherRequest;
  faults.addEventListener("toggle", async () => {
    launcherRequest?.abort();
    if (!faults.open) return;
    launcherRequest = new AbortController();
    const { signal } = launcherRequest;
    const launcher = byId("home-launcher-faults");
    launcher.textContent = "Checking launcher history…";
    const data = await readStatus("/api/logs", signal);
    if (!signal.aborted) showFaults(launcher, data?.launcher_faults, launcherStages);
  });

  document.addEventListener("DOMContentLoaded", () => {
    byId("home-stage").textContent = "Home ready";
    showFaults(byId("home-tab-faults"), tabFaults, tabStages);
    const observer = new MutationObserver(refreshHome);
    for (const node of [device, dash]) observer.observe(node, { attributeFilter: ["class"] });
    document.addEventListener("visibilitychange", refreshHome);
    byId("home-refresh").addEventListener("click", refreshHome);
    queueMicrotask(refreshHome);
  });
})();
