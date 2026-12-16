"use strict";

WorkspaceRoutes.registerExtension("inventory", "wire-ports", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const [scan, connect, disconnect, terminal] = initial.context === "grid"
    ? ["inventory.scanPorts", "inventory.connectPort", "inventory.disconnectPort", "inventory.terminalPort"]
    : ["inventory.scan", "inventory.connect", "inventory.disconnect", "inventory.terminal"];
  let context, grid, pending;
  let devices = new Map();
  const buttons = new Map();

  function add(tag, text, style, parent = root) {
    const node = doc.createElement(tag);
    node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "inventory";
  const bar = add("div", "", "inv-bar");
  for (const [id, label] of [[scan, "Scan Ports"], [connect, "Connect"], [disconnect, "Disconnect"],
    [terminal, "Terminal"]]) {
    const button = add("button", label, "", bar);
    button.type = "button";
    button.addEventListener("click", () => run(id), {signal: life.signal});
    buttons.set(id, button);
  }
  const firmware = add("a", "Firmware jobs", "", bar);
  firmware.hidden = true;
  add("div", "Opening a port can restart the board. If automatic identification is enabled, " +
    "a probe may count as a password attempt.", "inv-line");
  const notice = add("div", "", "inv-line");
  notice.setAttribute("role", "status");
  const table = add("div", "", "inv-grid");

  function controls() {
    const state = grid?.state();
    const selected = state?.actionable && state.keys.length === 1 && devices.get(state.keys[0]);
    // Firmware jobs for the selected board, which must be one the app has registered.
    firmware.hidden = !selected?.device;
    if (selected?.device) {
      firmware.href = "/work/devices/firmware?pane=jobs&device=" + encodeURIComponent(selected.device);
      firmware.title = "Back up, flash, restore or erase " + selected.port;
    } else firmware.removeAttribute("href");
    for (const [id, button] of buttons) {
      const why = pending ? "Waiting for a reply." : !context.connected ? "Offline." :
        context.registry.reason(id, context) || (id === scan ? "" :
          !selected ? "Select one port." :
          id === disconnect ? (selected.connected ? "" : "Already disconnected.") :
          id === terminal ? (selected.connected ? "" : "Connect the port first.") :
          selected.busy ? "Port busy." : selected.connected ? "Already connected." : "");
      button.disabled = !!why;
      button.title = why;
      if (why) delete context.requests[id];
      else context.requests[id] = id === scan ? {} : {port: selected.port};
    }
  }

  // The document query covers registered devices only. Sort and page the scan snapshot
  // locally so ports plugged in before startup can be selected without registering them.
  function page(_, {revision, cursor, limit, sort}) {
    const rows = Array.from(devices.values(), device => ({
      ...CCInventory.row(device),
      "device.description": device.description || null,
      "device.board": device.detected_chip || device.board_type || null,
      "device.owner": device.busy ? "Busy" + (device.owner ? " · " + device.owner : "") :
        device.owner || "Free"
    }));
    const order = sort[0];
    if (order) rows.sort((a, b) => String(a[order.id] ?? "").localeCompare(
      String(b[order.id] ?? ""), undefined, {numeric: true}) * (order.direction === "asc" ? 1 : -1));
    const start = cursor ?? 0;
    return {revision, valid: true, total: rows.length, matched: rows.length,
      page: rows.slice(start, start + limit)};
  }

  function show(devicesFound) {
    grid?.destroy();
    grid = null;
    devices = CCInventory.indexDevices(devicesFound);
    table.hidden = !devices.size;
    if (devices.size) {
      const fields = CCInventory.fields.filter(field => field.id !== "device.readiness")
        .map(field => ({...field, hidden: false}));
      fields.splice(3, 0, {id: "device.description", label: "Description", type: "string"});
      grid = CCGrid.mount(table, {
        documentId: context.documentId, revision: context.revision, table: "ports",
        schemaVersion: 1, label: "Serial ports", fields, rowKey: "device.port",
        post: page, emit(event) { if (event.type === "status") controls(); }
      });
      // The document's export and filter tools refer to the registered fleet.
      table.querySelector(".cg-bar").hidden = true;
    }
    controls();
  }

  function result({detail}) {
    const ours = detail?.kind === "ports" || detail?.kind === "portChange";
    const fleet = Array.isArray(detail?.devices) && Number.isFinite(detail.expires_s);
    if (fleet && grid) {
      for (const row of detail.devices) {
        const device = devices.get(row.port);
        if (!device) continue;
        device.connected = row.connected;
        device.owner = row.owners?.join(", ") || null;
        device.busy = !row.owners || row.owners.some(owner => owner !== "Web");
        device.firmware = row.firmware;
      }
      grid.load();
    }
    if (!ours) return;
    if (detail.kind === "ports") {
      show(detail.devices);
      notice.textContent = devices.size ? "Select one port to connect or disconnect." :
        "No ports found. Attach a board and scan again.";
      return;
    }
    const port = detail.port;
    const released = detail.status === "disconnected";
    notice.textContent = released && detail.connected
      ? "Released " + port + ". Another owner is still connected."
      : CCInventory.result(released ? "disconnect" : "connect", port, detail);
    const device = devices.get(port);
    if (device) {
      device.connected = detail.connected;
      device.owner = released ? null : "Web";
      device.busy = released && detail.connected;
      if (detail.firmware) device.firmware = detail.firmware;
      grid.load();
    }
    const current = context;
    queueMicrotask(() => {
      if (life.signal.aborted || current !== context || !current.connected ||
          current.registry.reason("inventory.owners", current)) return;
      current.invoke("inventory.owners", {});
    });
  }

  async function run(id) {
    const request = context.requests[id];
    if (!request || pending) return;
    if (id === terminal) return openTerminal(request);
    const current = context;
    pending = id;
    controls();
    notice.textContent = id === scan ? "Scanning ports…" : "Checking " + request.port + "…";
    try {
      const reply = await current.attempt(id, request);
      if (current === context && !life.signal.aborted && reply.state !== "done") {
        notice.textContent = id === scan ? "Scan failed. Try again." :
          "Check the command message and scan again to verify the connection.";
        show([]);
      }
    } finally {
      if (current === context && !life.signal.aborted) {
        pending = null;
        controls();
      }
    }
  }

  // The shell opens the dock's terminal on the board when the app says it can.
  async function openTerminal(request) {
    const current = context;
    pending = terminal;
    controls();
    notice.textContent = "Opening the terminal on " + request.port + "…";
    try {
      const reply = await current.attempt(terminal, request);
      if (current !== context || life.signal.aborted) return;
      notice.textContent = reply.state === "done" ? "Terminal open on " + request.port + "." :
        ("Terminal not opened. " + (doc.getElementById("command-announcement")?.textContent || "")
          .replace(/^Refused\.\s*/, "")).trim();
    } finally {
      if (current === context && !life.signal.aborted) {
        pending = null;
        controls();
      }
    }
  }

  function update(next) {
    context = next;
    pending = null;
    show([]);
    notice.textContent = next.connected ? "Choose Scan Ports to find boards." :
      "Offline. Reconnect to scan ports.";
  }

  host.addEventListener("result", result, {signal: life.signal});
  update(initial);
  return {update, unmount() {
    life.abort();
    grid?.destroy();
    for (const id of buttons.keys()) delete context.requests[id];
    root.replaceChildren();
  }};
});
