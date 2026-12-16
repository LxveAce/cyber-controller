"use strict";

WorkspaceRoutes.registerExtension("receivers", "wire-input-state", (root, initial) => {
  const id = "receivers.refresh";
  const host = root.closest("#document");
  const life = new AbortController();
  let context;
  let blocked;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "receivers";
  const bar = add(root, "div", "", "rx-bar");
  const status = add(bar, "span");
  status.setAttribute("role", "status");
  const refresh = add(bar, "button");
  refresh.type = "button";
  const report = add(root, "section", "", "rx-columns");
  report.setAttribute("aria-label", "Recorded receiver state");
  const raw = host.querySelector(".work-results pre");
  const prior = { maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow };
  raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
  raw.style.overflow = "auto";

  function fact(parent, label, value, warning = false) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", value, warning ? "ws-warning" : "");
  }

  function receiver(parent, row, index) {
    const kind = { rtlsdr: "RTL-SDR", hackrf: "HackRF" }[row.kind] || row.kind;
    const heading = add(parent, "h2", kind + " · " + (index + 1));
    add(heading, "span", row.in_inventory ? "Last inventory" : "Reader record", "ws-secondary");
    let lease = row.available == null ? "Owner unknown" :
      row.available ? "Lease available" : "Lease unavailable";
    if (row.owner) {
      lease = "In use by " + row.owner;
      if (row.leases > 1) lease += " · Shared reader · " + row.leases + " leases";
      if (row.cancel_requested) lease += " · Cancellation requested";
    }
    fact(parent, "Reader", lease, !row.available);
    for (const op of row.operations) fact(parent, op.kind, op.id);
    for (const job of row.jobs) {
      fact(parent, job.decoder, job.id + " · " + job.state + " · " +
        job.records + " records · " + job.dropped + " dropped", job.dropped > 0);
    }
  }

  function adapters(parent, radio) {
    add(parent, "h2", "Host adapters");
    if (radio.health.restoration_uncertain) {
      fact(parent, "Restoration", "Uncertain. Check the adapter on this computer.", true);
    }
    if (!radio.adapters.length) {
      const wifi = radio.wifi;
      fact(parent, "Wi-Fi", wifi.reason || (wifi.adapters_checked ?
        "No adapters in the last inventory." : "No inventory recorded."), true);
    }
    for (const adapter of radio.adapters) {
      const name = adapter.interface;
      const owner = radio.wifi.owners?.[name];
      const state = adapter.reason || CCReceivers.adapterStatus(radio, name);
      fact(parent, name, owner ? "In use by " + owner + " · " + state : state, !state.startsWith("Ready"));
    }
    const ble = radio.ble;
    fact(parent, "Bluetooth", ble.available ? (ble.running ? "Listening" : "Off") :
      ble.reason || "Unavailable", !ble.available);
    for (const listener of radio.deepscan.listeners || []) {
      fact(parent, listener.interface, listener.frames + " frames · " + listener.dropped +
        " dropped", listener.dropped > 0);
    }
  }

  function clear(message) {
    report.replaceChildren();
    status.textContent = message;
  }

  host.addEventListener("result", ({ detail }) => {
    if (blocked || !detail?.sdr || !detail.hostradio) return;
    const { sdr, hostradio } = detail;
    clear("Recorded state only. Refresh does not check hardware.");
    const inputs = add(report, "div");
    add(inputs, "h2", "Radio inputs");
    fact(inputs, "Active decoders", sdr.available ? sdr.active : "Service unavailable", !sdr.available);
    if (!sdr.receivers.length) add(inputs, "p", "No receiver records available.", "rx-result");
    sdr.receivers.forEach((row, index) => receiver(inputs, row, index));
    adapters(add(report, "div"), hostradio);
  }, { signal: life.signal });

  refresh.addEventListener("click", async () => {
    const snapshot = context;
    refresh.disabled = true;
    clear("Reading receiver state…");
    try {
      const result = await context.invoke(id, context.requests[id]);
      if (!result && snapshot === context) clear("State unknown. Refresh to try again.");
    } finally {
      if (snapshot === context) refresh.disabled = false;
    }
  }, { signal: life.signal });

  function update(next) {
    context = next;
    root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    const command = next.registry.commands.find(item => item.id === id);
    blocked = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Reconnect to refresh." : next.registry.reason(id, next);
    refresh.hidden = !command;
    refresh.textContent = command?.label || "";
    refresh.disabled = !!blocked;
    refresh.title = blocked || "";
    next.requests[id] = {};
    clear(blocked || "Refresh to see recorded inputs and reader leases.");
  }

  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[id];
      context = null;
      Object.assign(raw.style, prior);
      root.replaceChildren();
    }
  };
});
