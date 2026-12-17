"use strict";

WorkspaceRoutes.registerExtension("ble", "wire-ble-reports", (root, initial) => {
  const read = "ble.liveReports", start = "ble.startSurvey", stop = "ble.stopSurvey";
  const life = new AbortController();
  const options = {signal: life.signal};
  let context, timer, running, waiting, pending, followed, startReason;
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
  const board = add(add(line, "label", "Board "), "select", "");
  board.setAttribute("aria-label", "Board");
  const begin = add(line, "button", "Start survey · TX · WRITES");
  begin.dataset.startCommand = start;
  add(line, "span", "The board sends scan requests to ask nearby devices for their names.");
  const storage = add(root, "p", "");
  const actions = add(root, "div", "", "ble-line");
  const select = add(add(actions, "label", "Running survey "), "select", "");
  const halt = add(actions, "button", "Stop survey");
  const refresh = add(actions, "button", "Refresh reports");
  const status = add(root, "p", "", "ble-notice");
  status.setAttribute("role", "status");
  const result = add(root, "p", "", "ble-notice");
  result.setAttribute("role", "status");

  function table(name, label, rowKey, columns) {
    let rows = [];
    const host = add(root, "div", "", "ble-grid");
    const grid = CCGrid.mount(host, {
      documentId: initial.documentId, revision: initial.revision, table: name,
      schemaVersion: 1, label, rowKey, outputOnly: true, emit: initial.selectedRows,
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
    return {show(next) { rows = next; grid.load(); }, destroy: () => grid.destroy()};
  }

  add(root, "p", "Hunt lists a device only when a board reports a device address. Reports combine all boards. " +
    "Hunt shows traces for up to six devices. Each trace shows the latest " +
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
    const busy = pending ? "Waiting for a reply." : "";
    disable(refresh, unavailable || busy || (waiting ? "Refreshing reports." : ""));
    disable(board, busy || (board.length < 2 ? "Connect a Marauder board in Inventory." : ""));
    disable(begin, context.registry.reason(start, context) || unavailable || busy || startReason || board.title ||
      (!running ? "Survey status unavailable." : !board.value ? "Choose a board." :
        running.some(run => run.port === board.value) ? "This board is already scanning." : ""));
    const why = !running ? "Survey status unavailable." :
      !running.length ? "No BLE survey is running." : "";
    disable(select, why || busy);
    disable(halt, context.registry.reason(stop, context) || select.title ||
      (select.value ? "" : "Choose a running survey."));
    if (begin.disabled) delete context.requests[start];
    else context.requests[start] = {port: board.value};
    if (halt.disabled) delete context.requests[stop];
    else context.requests[stop] = {runId: select.value};
    if (refresh.disabled) delete context.requests[read];
    else context.requests[read] = {};
    if (unavailable) status.textContent = unavailable;
  }

  function choices(control, items, placeholder) {
    if (control.length === items.length + 1 && control[0].textContent === placeholder &&
        items.every(([id, text], i) => control[i + 1].value === id && control[i + 1].textContent === text)) {
      return;
    }
    const before = control.value;
    control.replaceChildren();
    add(control, "option", placeholder).value = "";
    for (const [id, text] of items) add(control, "option", text).value = id;
    if (items.some(([id]) => id === before)) control.value = before;
  }

  function show(data) {
    startReason = data.startReason;
    storage.textContent = startReason || "Recon saves this survey to disk separately from BLE history.";
    choices(board, data.boards.map(port => [port, port]), data.boards.length ? "Choose a board" : "None");
    running = data.running;
    choices(select, (running || []).map(run => [run.runId, run.board]),
      running?.length ? "Choose a survey" : "None");
    const ended = data.latest.find(run => run.runId === followed);
    if (ended) {
      result.textContent = "Survey " + ended.state + " on " + ended.port + ". " + ended.message;
      followed = null;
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
    if (root.ownerDocument.querySelector("dialog[open]")) {
      timer = setTimeout(updateReports, 3000);
      return;
    }
    const current = context;
    const request = waiting = {};
    controls();
    const data = await current.invoke(read, {});
    if (request !== waiting || life.signal.aborted) return;
    waiting = false;
    if (data) show(data);
    else {
      devices.show([]);
      reports.show([]);
      board.replaceChildren();
      notice.textContent = "";
      status.textContent = "Refresh failed. Survey status may be out of date. Refresh reports to retry.";
    }
    controls();
    if (data) timer = setTimeout(updateReports, 3000);
  }

  function stopRequested(runId) {
    followed = runId;
    result.textContent = "Stop requested. Check the board for confirmation.";
  }

  function surveyResult({detail}) {
    if (!pending && detail?.state === "stopping" && running?.some(run => run.runId === detail.runId)) {
      stopRequested(detail.runId);
      waiting = null;
      controls();
      updateReports();
      return;
    }
    if (detail?.kind !== "bleStart") return;
    followed = detail.runId;
    select.prepend(new Option(detail.port, followed));
    select.value = followed;
    running = [{runId: followed, port: detail.port, board: detail.port}, ...(running || [])];
    result.textContent = "Survey requested on " + detail.port +
      ". Watch reports here. Use Stop survey to request a stop.";
    controls();
    if (!pending) updateReports();
  }

  async function act(id) {
    const current = context;
    const request = current.requests[id];
    if (!request || pending) return;
    clearTimeout(timer);
    waiting = null;
    pending = id;
    controls();
    const reply = await current.attempt(id, request);
    if (current !== context || life.signal.aborted) return;
    if (reply.state === "unknown") {
      result.textContent = "Outcome unknown. Check the running surveys before trying again.";
    } else if (reply.state === "refused") {
      result.textContent = root.ownerDocument.getElementById("command-announcement").textContent ||
        "Command cancelled.";
    } else if (id === stop) {
      stopRequested(request.runId);
    }
    pending = null;
    controls();
    if (reply.state !== "refused") updateReports();
    else timer = setTimeout(updateReports, 3000);
  }

  function reset() {
    pending = waiting = followed = null;
    board.replaceChildren();
    select.replaceChildren();
    running = undefined;
    storage.textContent = startReason = "";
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

  root.closest("#document").addEventListener("result", surveyResult, options);
  board.addEventListener("change", () => {
    select.value = running?.find(run => run.port === board.value)?.runId || "";
    controls();
  }, options);
  select.addEventListener("change", () => {
    const run = running?.find(run => run.runId === select.value);
    if (run) board.value = run.port || "";
    controls();
  }, options);
  refresh.addEventListener("click", updateReports, options);
  begin.addEventListener("click", () => act(start), options);
  halt.addEventListener("click", () => act(stop), options);
  update(initial);
  return {update, unmount() {
    life.abort();
    clearTimeout(timer);
    delete context.requests[read];
    delete context.requests[start];
    delete context.requests[stop];
    devices.destroy();
    reports.destroy();
  }};
});
