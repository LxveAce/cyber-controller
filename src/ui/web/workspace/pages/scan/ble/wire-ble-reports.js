"use strict";

WorkspaceRoutes.registerExtension("ble", "wire-ble-reports", (root, initial) => {
  const read = "ble.liveReports", stop = "ble.stopSurvey";
  const life = new AbortController();
  const options = {signal: life.signal};
  let context, timer, running, waiting, stopping;
  root.className = "ble-page";

  function add(parent, tag, text, style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  function disable(control, reason) {
    control.disabled = !!reason;
    control.title = reason || "";
    control.setAttribute("aria-description", control.title);
  }

  const line = add(root, "div", "", "ble-line ble-heading");
  const start = add(line, "button", "Start");
  const reason = "Start unavailable. The Marauder BLE survey sends scan requests.";
  disable(start, reason);
  const select = add(add(line, "label", "Running survey "), "select", "");
  const halt = add(line, "button", "Stop survey");
  const refresh = add(line, "button", "Refresh reports");
  add(root, "p", reason + " Reports below combine all boards. Disk history requires separate consent.");
  const status = add(root, "p", "", "ble-notice");
  status.setAttribute("role", "status");
  const result = add(root, "p", "", "ble-notice");
  result.setAttribute("role", "status");

  function table(name, label, rowKey, columns) {
    let rows = [];
    const host = add(root, "div", "", "ble-grid");
    const grid = CCGrid.mount(host, {
      documentId: initial.documentId, revision: initial.revision, table: name,
      schemaVersion: 1, label, rowKey, emit() {},
      fields: columns.map(([id, label, type = "string", width = 150]) => ({id, label, type, width})),
      post(_, {revision, cursor, limit, sort}) {
        const order = sort[0];
        const values = order ? [...rows].sort((a, b) => {
          const left = a[order.id], right = b[order.id];
          if (left == null || right == null) return Number(left == null) - Number(right == null);
          const diff = typeof left === "number" ? left - right :
            left.localeCompare(right, undefined, {numeric: true});
          return order.direction === "desc" ? -diff : diff;
        }) : rows;
        const offset = Number(cursor) || 0;
        return {revision, valid: true, total: values.length, matched: values.length,
          page: values.slice(offset, offset + limit)};
      }
    });
    host.querySelector(".cg-bar").hidden = true;
    return {show(next) { rows = next; grid.load(); }, destroy: () => grid.destroy()};
  }

  add(root, "p", "Hunt shows traces for up to six devices. Each trace shows the latest " +
    "12 samples from the last minute, oldest first.");
  const devices = table("ble.devices", "BLE devices", "addr", [
    ["addr", "Address", "string", 182], ["name", "Name"], ["rssi", "Signal (dBm)", "number"],
    ["trace", "Signal trace"], ["vendor", "Vendor"],
    ["first", "First seen (s ago)", "number"], ["last", "Last seen (s ago)", "number"]
  ]);
  add(root, "p", "Scan reports · A board can print a name or an address in the same field. Labels cannot identify devices.");
  const notice = add(root, "p", "", "ble-notice");
  const reports = table("ble.observations", "BLE scan reports", "observation_id", [
    ["label", "Reported label"], ["rssi", "Signal (dBm)", "number"],
    ["device_source", "Board"], ["observed_at", "Observed", "string", 272], ["format", "Format"],
    ["connection_epoch", "Connection"], ["scan_epoch", "Scan"]
  ]);

  function controls() {
    const unavailable = context.connected ? context.registry.reason(read, context) : "Offline.";
    disable(refresh, unavailable || (waiting || stopping ? "Waiting for a reply." : ""));
    const why = !running ? "Survey status unavailable." :
      !running.length ? "No BLE survey is running." : "";
    disable(select, why || (stopping ? "Waiting for the stop reply." : ""));
    disable(halt, context.registry.reason(stop, context) || select.title ||
      (select.value ? "" : "Choose a running survey."));
    if (halt.disabled) delete context.requests[stop];
    else context.requests[stop] = {runId: select.value};
    if (refresh.disabled) delete context.requests[read];
    else context.requests[read] = {};
    if (unavailable) status.textContent = unavailable;
  }

  function show(data) {
    if (JSON.stringify(running) !== JSON.stringify(data.running)) {
      const before = select.value;
      running = data.running;
      select.replaceChildren();
      add(select, "option", running?.length ? "Choose a board" : "None").value = "";
      for (const run of running || []) add(select, "option", run.board).value = run.runId;
      if (running?.some(run => run.runId === before)) select.value = before;
    }
    devices.show(data.devices.map(row => ({
      ...row, name: row.name || null, vendor: row.vendor || null,
      first: Math.floor(data.now - row.first_seen), last: Math.floor(data.now - row.last_seen),
      trace: row.samples.slice(-12).map(([, value]) =>
        "▁▂▃▄▅▆▇█"[Math.max(0, Math.min(7, Math.floor((value + 100) / 10)))]).join("") || null
    })));
    reports.show(data.reports.observations.slice().reverse());
    notice.textContent = data.reports.available ? data.reports.message || "" :
      "Scan report collection is unavailable.";
    status.textContent = running ? "" : "Survey status unavailable.";
  }

  async function updateReports() {
    clearTimeout(timer);
    if (refresh.disabled) return;
    const current = context;
    const request = waiting = {};
    controls();
    const data = await current.invoke(read, {});
    if (request !== waiting || life.signal.aborted || stopping) return;
    waiting = false;
    if (data) show(data);
    else {
      reset();
      status.textContent = "Refresh failed. Check the command message and retry.";
    }
    controls();
    if (data) timer = setTimeout(updateReports, 3000);
  }

  async function requestStop() {
    const current = context;
    const request = current.requests[stop];
    if (!request) return;
    clearTimeout(timer);
    stopping = true;
    controls();
    const reply = await current.attempt(stop, request);
    if (current !== context || life.signal.aborted) return;
    result.textContent = reply.state === "done" ? "Stop requested. Check the board for confirmation." :
      reply.state === "unknown" ? "Stop status unknown. Check the board." :
      "Stop refused. Check the command message.";
    stopping = waiting = false;
    controls();
    if (reply.state !== "refused") updateReports();
    else timer = setTimeout(updateReports, 3000);
  }

  function reset() {
    stopping = waiting = false;
    select.replaceChildren();
    running = undefined;
    devices.show([]);
    reports.show([]);
    notice.textContent = status.textContent = "";
  }

  function update(next) {
    context = next;
    result.textContent = "";
    reset();
    controls();
    updateReports();
  }

  select.addEventListener("change", controls, options);
  refresh.addEventListener("click", updateReports, options);
  halt.addEventListener("click", requestStop, options);
  update(initial);
  return {update, unmount() {
    life.abort();
    clearTimeout(timer);
    delete context.requests[read];
    delete context.requests[stop];
    devices.destroy();
    reports.destroy();
  }};
});
