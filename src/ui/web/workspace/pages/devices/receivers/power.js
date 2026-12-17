"use strict";

WorkspaceRoutes.registerExtension("receivers", "power", (root, initial) => {
  const refresh = "receivers.refresh";
  const life = new AbortController();
  const host = root.closest("#document");
  const panel = add(root, "div", "", "receivers");
  panel.dataset.workspace = "";
  const bar = add(panel, "div", "", "rx-bar");
  const status = add(bar, "span");
  status.setAttribute("role", "status");
  const check = add(bar, "button", "Check power and readers");
  check.type = "button";
  const body = add(panel, "div", "", "rx-columns");
  body.setAttribute("role", "region");
  body.setAttribute("aria-label", "USB power report");
  let context, blocked, ticket = 0;

  function add(parent, tag, text, style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function fact(parent, label, text, warning = false) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", text, warning ? "ws-warning" : "");
  }

  function ma(value) {
    return Number.isFinite(value) && value >= 0 ? value + " mA" : "Unknown";
  }

  function headroom(hub) {
    if (hub?.stale !== false || !Number.isFinite(hub.age_s) || hub.age_s < 0 ||
        !Number.isFinite(hub.measured_ma) || hub.measured_ma < 0 ||
        !Number.isFinite(hub.budget_ma) || hub.budget_ma <= 0) return null;
    return hub.headroom_ma === hub.budget_ma - hub.measured_ma ? hub.headroom_ma : null;
  }

  function load(parent, hub) {
    const room = headroom(hub);
    const title = add(parent, "h2", hub.hub);
    const age = Number.isFinite(hub.age_s) && hub.age_s >= 0 ? Math.floor(hub.age_s) + " s old" : "Age unknown";
    add(title, "span", (hub.stale === false ? "" : "Stale · ") + age, "ws-secondary");
    fact(parent, "Hub supply", hub.self_powered === true ? "Self-powered" :
      hub.self_powered === false ? "Bus-powered" : "Unknown");
    fact(parent, "Measured load", ma(hub.measured_ma) + " · Budget " + ma(hub.budget_ma));
    fact(parent, "Estimated load", ma(hub.estimated_ma) + " upstream · For planning only");
    fact(parent, "Headroom", room === null ? "Unknown. No automatic change." :
      room < 0 ? ma(-room) + " over budget" : ma(room) + " remaining", room === null || room < 0);
  }

  function reader(parent, worker, power) {
    const name = worker.interface;
    const state = worker.power_state;
    if (state === "running") return;
    const labels = {
      pausing: "Pausing after this sweep", paused: "Paused to protect recording",
      resuming: "Resuming · Waiting for a successful sweep",
      verifying: "Sweep completed · Waiting for a new measurement",
      restored: "Resumed · Sweep and load confirmed"
    };
    fact(parent, name, labels[state] || "State unknown", state !== "restored");
    if (worker.power_reason) fact(parent, "Pause reason", worker.power_reason);
    if (worker.error) fact(parent, "Sweep error", worker.error, true);
    if (state !== "paused") return;
    const hub = power.hubs.find(item => item.hub === worker.hub);
    const room = headroom(hub);
    const cost = hub?.resume_ma?.[name];
    const fits = Number.isFinite(cost) && cost > 0 && room !== null && room >= cost;
    fact(parent, "Resume estimate", ma(cost));
    fact(parent, "Safe resume", fits ?
      "The guard resumes one reader at a time after two fresh readings confirm enough headroom." :
      "Reduce hub load. Automatic resume needs measured headroom and a known reader estimate.", !fits);
  }

  function boards(parent, ports) {
    add(parent, "h2", "Top board and shared ports");
    const device = context.devices?.find(row => (row.id || row.port) === context.currentDevice);
    const active = ports?.connections.filter(row => row.connected).map(row => row.port);
    fact(parent, "Connected now", active?.join(", ") || (ports ? "None" : "Unknown"));
    if (device) fact(parent, "Selected now", device.port);
    fact(parent, "Next start", ports?.next_start == null ? "Preference unconfirmed" :
      ports.next_start ? "Pending · " + ports.next_start : "No preference");
    for (const row of ports?.connections || []) {
      const shared = row.owners.length > 1;
      fact(parent, row.port, (shared ? "Shared by " : "") +
        (row.owners.join(" and ") || "No owner reported"), shared);
    }
    add(parent, "p", "Check owners before changing a shared connection. A startup preference leaves current connections alone.",
      "rx-result ws-secondary");
  }

  function deepScan(parent, radio) {
    add(parent, "h2", "Deep scan");
    const scan = radio.deepscan;
    const listeners = scan?.listeners || [];
    const records = radio.wifi.deep_records || [];
    const uncertain = radio.health?.restoration_uncertain;
    if (uncertain) fact(parent, "Restoration", "Uncertain. Check the adapter on this computer.", true);
    if (!listeners.length && !records.length) {
      fact(parent, "Readers", scan?.reason || (scan?.available ? "No listener records" : "Unavailable"));
    }
    for (const [index, row] of listeners.entries()) {
      const name = row.original || row.interface;
      const relief = radio.wifi.power.listeners?.[name];
      const limited = index === listeners.length - 1 && scan.cap < listeners.length;
      if (relief?.reason) {
        fact(parent, name, relief.state === "stopped" ?
          "Stopped to protect recording · Restoration unconfirmed" : "Stopping to protect recording", true);
        fact(parent, "Stop reason", relief.reason);
        if (row.error) fact(parent, "Reader error", row.error, true);
      } else {
        const reason = row.error || scan.error || (limited ? "CPU load limit · Pause requested" :
          scan.running ? "Assigned to deep scan" : "Restoration unconfirmed");
        fact(parent, name, reason, limited || !!row.error || !scan.running);
      }
      fact(parent, "At last report", row.frames + " frames · " + row.dropped + " dropped");
    }
    for (const row of records) {
      const confirmed = row.restored && !row.uncertain && !uncertain && !scan?.running;
      fact(parent, row.interface, row.reason + (confirmed ? " · Managed mode confirmed" :
        " · Restoration unconfirmed"), !confirmed);
      fact(parent, "Before stop", (row.frames ?? "Unknown") + " frames · " + (row.dropped ?? "Unknown") + " dropped");
    }
  }

  function show(radio) {
    body.replaceChildren();
    const wifi = radio?.wifi;
    if (!wifi?.power) {
      status.textContent = "Power report unavailable. Check again after reconnecting.";
      return;
    }
    const power = wifi.power;
    const left = add(body, "div", "");
    const right = add(body, "div", "");
    status.textContent = (power.enabled ? "Guard on" : "Guard off") +
      " · Last reported state. Check again for updates.";
    if (!power.hubs.length) {
      add(left, "h2", "USB load");
      fact(left, "Measured load", "Unknown. No hub report. No automatic change.", true);
      fact(left, "Estimated load", "Unknown");
    }
    for (const hub of power.hubs) load(left, hub);
    add(left, "h2", "Recording sources");
    fact(left, "Primary reader", power.primary ? power.primary + " · Protected from automatic pause" : "None reported");
    for (const worker of wifi.workers || []) reader(left, worker, power);
    boards(right, wifi.ports);
    deepScan(right, radio);
  }

  host?.addEventListener("result", ({ detail }) => {
    if (!blocked && detail?.hostradio) show(detail.hostradio);
  }, { signal: life.signal });

  check.addEventListener("click", async () => {
    const request = ++ticket;
    check.disabled = true;
    body.replaceChildren();
    status.textContent = "Reading the latest report…";
    try {
      const result = await context.invoke(refresh, {});
      if (request === ticket) show(result?.hostradio);
    } catch {
      if (request === ticket) show(null);
    } finally {
      if (request === ticket) check.disabled = false;
    }
  }, { signal: life.signal });

  function update(next) {
    ++ticket;
    context = next;
    panel.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Reconnect to check power." : next.registry.reason(refresh, next);
    body.replaceChildren();
    check.disabled = !!blocked;
    status.textContent = blocked || "Check the last report without probing hardware.";
  }

  update(initial);
  return { update, unmount() {
    ++ticket;
    life.abort();
    panel.remove();
  } };
});
