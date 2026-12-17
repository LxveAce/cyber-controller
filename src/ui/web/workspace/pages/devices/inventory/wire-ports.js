"use strict";

WorkspaceRoutes.registerExtension("inventory", "wire-ports", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const [scan, connect, disconnect, terminal] = initial.context === "grid"
    ? ["inventory.scanPorts", "inventory.connectPort", "inventory.disconnectPort", "inventory.terminalPort"]
    : ["inventory.scan", "inventory.connect", "inventory.disconnect", "inventory.terminal"];
  let context, grid, pending;
  let checking = false;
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
  const receipts = add("div", "", "inv-receipts");
  receipts.setAttribute("role", "log");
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
          checking ? "Refresh port owners to check the current state." :
          !selected ? "Select one port." :
          id === disconnect ? (selected.web_owned ? "" : "Web does not own this port.") :
          id === terminal ? (selected.connected ? "" : "Connect the port first.") :
          selected.busy ? "Port busy." : selected.connected ? "Already connected." : "");
      button.disabled = !!why;
      button.title = why || (id === connect ? "Open serial port " + selected.port + ". The board may restart." :
        id === disconnect ? "Release serial port " + selected.port + " for this app. Other owners may remain." : "");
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
      "device.owner": device.busy ? (device.reserved ? "Reserved" : "Busy") +
        (device.owner ? " · " + device.owner : "") :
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
    if (fleet && checking) notice.textContent = "";
    if (fleet || detail?.kind === "ports") checking = false;
    if (fleet && grid) {
      const registered = new Set(detail.devices.map(row => row.port));
      for (const [port, device] of devices) {
        if (!registered.has(port) && (device.connected || device.web_owned)) devices.delete(port);
      }
      for (const row of detail.devices) {
        const device = devices.get(row.port);
        if (!device) continue;
        device.device = row.id;
        device.connected = row.connected;
        device.web_owned = row.web_owned;
        device.reserved = row.reserved;
        device.owner = row.owners?.join(", ") || null;
        device.busy = row.reserved || !row.owners || row.owners.some(owner => owner !== "Web");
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
    add("div", CCInventory.result(detail.action, detail.port, detail), "inv-line", receipts);
    checking = true;
    controls();
    notice.textContent = "Refreshing port owners…";
    queueMicrotask(async () => {
      if (life.signal.aborted) return;
      const report = context.connected && !context.registry.reason("inventory.owners", context) &&
        await context.invoke("inventory.owners", {});
      if (life.signal.aborted) return;
      if (!report && checking) notice.textContent = "Port state unknown. Refresh port owners or scan again.";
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
      if (current === context && !life.signal.aborted && reply.state === "refused") {
        notice.textContent = id === scan ? "Scan failed. Try again." :
          "Port change cancelled or refused. Check the command message.";
        if (id === scan) show([]);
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
    if (next.connected && next.devices && grid) {
      controls();
      return;
    }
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
