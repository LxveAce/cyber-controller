"use strict";

WorkspaceRoutes.registerExtension("receivers", "throttle", (root, initial) => {
  const id = "receivers.refresh";
  const life = new AbortController();
  const panel = add(root, "div", "", "receivers");
  panel.dataset.workspace = "";
  const bar = add(panel, "div", "", "rx-bar");
  const status = add(bar, "span");
  status.setAttribute("role", "status");
  const button = add(bar, "button", "Check reader recovery");
  button.type = "button";
  const report = add(panel, "section", "", "rx-columns");
  report.setAttribute("aria-label", "Reader recovery report");
  let context, revision = 0;

  function add(parent, tag, text = "", style = "") {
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

  function when(check) {
    return Number.isFinite(check.at) ? new Date(check.at * 1000).toLocaleString() : "Time unknown";
  }

  function bluetooth(parent, ble) {
    add(parent, "h2", "Bluetooth LE");
    fact(parent, "Reader", ble.running ? "Listening" : ble.available ? "Stopped" : "Unavailable");
    if (ble.attempts != null) fact(parent, "Attempts", ble.attempts + " of " + (ble.retry_limit + 1));
    if (ble.reason) fact(parent, "Reason", ble.reason, true);
    if (ble.exhausted) fact(parent, "Next step", "Retries ended. Check the adapter and Bluetooth service.", true);
  }

  function usb(parent, wifi) {
    add(parent, "h2", "USB readers");
    const hubs = wifi.power?.hubs || [];
    if (!hubs.length) fact(parent, "Load", "No hub report", true);
    for (const hub of hubs) {
      const known = hub.stale === false && Number.isFinite(hub.measured_ma) && hub.budget_ma > 0;
      fact(parent, hub.hub, known ? hub.measured_ma + " mA of " + hub.budget_ma + " mA" :
        hub.stale ? "Stale reading" : "Load unknown", !known || hub.measured_ma > hub.budget_ma);
    }
    const states = {
      running: "Running", pausing: "Pausing after this sweep", paused: "Paused",
      resuming: "Checking a trial sweep", verifying: "Waiting for a new load reading",
      restored: "Resumed after a sweep and load check"
    };
    for (const row of wifi.workers || []) {
      fact(parent, row.interface, states[row.power_state] || "Unknown",
        !["running", "restored"].includes(row.power_state));
      if (row.power_reason) fact(parent, "Pause reason", row.power_reason);
      if (row.error) fact(parent, "Sweep error", row.error, true);
    }
  }

  function scan(parent, radio) {
    const deep = radio.deepscan;
    add(parent, "h2", "Deep scan");
    fact(parent, "Active readers", deep.active ?? "Unknown");
    if (deep.cap != null) fact(parent, "Next start limit", deep.cap + (deep.cap === 1 ? " reader" : " readers"));
    const capacity = deep.capacity_check;
    if (capacity) fact(parent, "Last capacity check", when(capacity) + " · " +
      capacity.samples + " low CPU readings. Limit restored to " + capacity.cap + ".");
    if (deep.reason) fact(parent, "Status", deep.reason, true);
    for (const row of [...(deep.listeners || []), ...(deep.released || []), ...(deep.completed || [])]) {
      const name = row.interface;
      const guard = radio.wifi.power?.listeners?.[name];
      const record = radio.wifi.deep_records?.find(item => item.interface === name);
      const stopped = row.running == null;
      const state = stopped ? "Last job" : row.running ? "Running" :
        guard?.state === "stopping" ? "Stopping" : row.check || guard?.state === "stopped" ? "Stopped" : "Inactive";
      add(parent, "h2", name + " · " + state);
      fact(parent, "Last CPU reading", Number.isFinite(row.cpu) ? row.cpu + "%" : "Unknown");
      const reason = row.relief || (stopped ? record?.reason : guard?.reason) || row.error;
      if (reason) fact(parent, "Reason", reason);
      fact(parent, "Prior mode", row.prior_mode || "Unknown");
      if (row.running) continue;
      const check = row.check;
      if (check) fact(parent, "Last check", when(check));
      fact(parent, "Restoration", check?.verified === true ? "Verified · Managed mode" :
        "Unresolved · " + (check?.reason || "No completed check"), check?.verified !== true);
    }
  }

  function clear(message) {
    report.replaceChildren();
    status.textContent = message;
  }

  button.addEventListener("click", async () => {
    const current = ++revision;
    button.disabled = true;
    clear("Reading recovery records…");
    try {
      const result = await context.invoke(id, {});
      if (current !== revision) return;
      const radio = result?.hostradio;
      if (!radio?.wifi || !radio.ble || !radio.deepscan) {
        clear("Recovery report unavailable. Refresh to try again.");
        return;
      }
      status.textContent = "Last reported state. No hardware probe.";
      const left = add(report, "div");
      usb(left, radio.wifi);
      bluetooth(left, radio.ble);
      scan(add(report, "div"), radio);
    } catch {
      if (current === revision) clear("Recovery report unavailable. Refresh to try again.");
    } finally {
      if (current === revision) button.disabled = false;
    }
  }, {signal: life.signal});

  function update(next) {
    ++revision;
    context = next;
    panel.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    const reason = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Reconnect to check recovery." : next.registry.reason(id, next);
    button.disabled = !!reason;
    clear(reason || "Read the last load and recovery checks without probing hardware.");
  }

  update(initial);
  return {update, unmount() {
    ++revision;
    life.abort();
    panel.remove();
  }};
});
