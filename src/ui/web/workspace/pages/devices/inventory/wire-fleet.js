"use strict";

WorkspaceRoutes.registerExtension("inventory", "wire-fleet", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document") || root.parentElement;
  const life = new AbortController();
  const options = {signal: life.signal};
  const refreshId = "inventory.owners";
  const startId = initial.context === "grid" ? "inventory.passiveSelection" : "inventory.passive";
  let context = initial;
  let devices = new Map();
  let selected;
  let pending;
  let expiry;
  let expired = true;

  function add(parent, tag, text = "", className = "") {
    const element = doc.createElement(tag);
    element.textContent = text;
    element.className = className;
    parent.append(element);
    return element;
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "inventory";
  const bar = add(root, "div", "", "inv-bar");
  const refresh = add(bar, "button", "Refresh port owners");
  const start = add(bar, "button", "Start passive capture");
  start.dataset.startCommand = startId;
  const hint = add(root, "div", "", "inv-line");
  hint.setAttribute("role", "status");
  const table = add(add(root, "div", "", "table-scroll"), "table");
  table.setAttribute("role", "grid");
  table.setAttribute("aria-label", "Registered devices");
  const header = table.createTHead().insertRow();
  for (const name of ["Port", "Firmware", "Link", "Port owner", "Passive input"]) {
    add(header, "th", name).scope = "col";
  }
  const body = table.createTBody();
  const raw = host.querySelector(".work-results pre");
  const previousStyle = raw && {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  if (raw) {
    raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
    raw.style.overflow = "auto";
  }

  function controls(message) {
    const device = devices.get(selected);
    const reason = message || (expired && "Owner report expired. Refresh port owners.") ||
      (!devices.size && "No registered devices.") || (!device && "Select a device.") ||
      (device.reason && device.port + " · " + device.reason) ||
      context.registry.reason(startId, context);
    refresh.disabled = !!pending || !context.connected;
    start.disabled = !!pending || !!reason;
    start.title = reason || "";
    hint.textContent = reason || "Enter or double-click to start passive capture on " + device.port + ".";
    delete context.requests[startId];
    if (!start.disabled) {
      context.requests[startId] = startId === "inventory.passive"
        ? {port: device.port, mode: "passive"} : {device: device.id};
    }
  }

  function expire(message) {
    clearTimeout(expiry);
    expired = true;
    for (const row of body.rows) {
      row.cells[4].textContent = "Refresh required";
    }
    controls(message);
  }

  function select(id, focus) {
    selected = id;
    for (const row of body.rows) {
      const active = row.dataset.id === selected;
      row.setAttribute("aria-selected", String(active));
      row.tabIndex = active || (!selected && row === body.rows[0]) ? 0 : -1;
      if (active && focus) row.focus();
    }
    controls();
  }

  function render(report) {
    const focus = body.contains(doc.activeElement);
    devices = new Map(report.devices.map(device => [device.id, device]));
    body.replaceChildren();
    table.hidden = !devices.size;
    for (const device of devices.values()) {
      const row = body.insertRow();
      row.dataset.id = device.id;
      add(row, "th", device.port).scope = "row";
      add(row, "td", device.firmware || "Unknown");
      add(row, "td", device.connected ? "Connected" : "Disconnected");
      add(row, "td", [...(device.owners || []), ...(device.reserved ? ["Reserved"] : [])]
        .join(", ") || "No owner reported");
      add(row, "td", device.reason || "Available", device.reason ? "ws-warning" : "");
    }
    expired = false;
    clearTimeout(expiry);
    expiry = setTimeout(expire, report.expires_s * 1000);
    select(devices.has(selected) ? selected : undefined, focus);
  }

  function result({detail}) {
    if (Array.isArray(detail?.devices) && Number.isFinite(detail.expires_s)) {
      render(detail);
    } else if (Array.isArray(detail?.page)) {
      table.hidden = true;
      expire("Filtered rows shown above. Refresh port owners to select an input.");
    } else if (typeof detail?.running === "boolean" && "dropped" in detail) {
      expire(detail.reason || "Check the input result above. Refresh port owners.");
    }
  }

  async function invoke(id) {
    if (pending || life.signal.aborted || !context.connected) return;
    const request = context.requests[id];
    if (!request) return;
    const snapshot = context;
    pending = id;
    controls(id === startId ? "Requesting passive capture…" : "Reading port owners…");
    let reply;
    try {
      reply = await context.invoke(id, request);
    } finally {
      if (context === snapshot && !life.signal.aborted) {
        pending = null;
        if (!reply) {
          expire("Refresh port owners to check the current inputs.");
        } else if (id === startId) {
          expire(reply.reason || "Check the input result above. Refresh port owners.");
        } else {
          controls();
        }
      }
    }
  }

  host.addEventListener("result", result, options);
  refresh.addEventListener("click", () => invoke(refreshId), options);
  start.addEventListener("click", () => invoke(startId), options);
  body.addEventListener("click", event => {
    const row = event.target.closest("tr");
    if (row) select(row.dataset.id, true);
  }, options);
  body.addEventListener("dblclick", event => {
    if (event.target.closest("tr")?.dataset.id === selected) invoke(startId);
  }, options);
  body.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.isComposing) return;
    const row = event.target.closest("tr");
    if (!row) return;
    const moves = {ArrowDown: row.nextElementSibling, ArrowUp: row.previousElementSibling,
      Home: body.rows[0], End: body.rows[body.rows.length - 1], " ": row, Enter: row};
    if (!Object.hasOwn(moves, event.key)) return;
    event.preventDefault();
    select((moves[event.key] || row).dataset.id, true);
    if (event.key === "Enter" && !event.repeat) invoke(startId);
  }, options);

  function update(next) {
    const receivingFleet = context.devices !== next.devices;
    context = next;
    context.requests[refreshId] = {};
    pending = null;
    expire(next.connected ? "Refresh port owners." : "Offline. Reconnect to refresh devices.");
    if (next.connected && next.scope === "inventory" && !receivingFleet) {
      // The shell installs its new revision after all views have updated.
      queueMicrotask(() => { if (context === next) invoke(refreshId); });
    }
  }

  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      clearTimeout(expiry);
      delete context.requests[refreshId];
      delete context.requests[startId];
      if (raw) Object.assign(raw.style, previousStyle);
      root.replaceChildren();
    }
  };
});
