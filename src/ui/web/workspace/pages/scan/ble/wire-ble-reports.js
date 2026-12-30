"use strict";

WorkspaceRoutes.registerExtension("ble", "wire-ble-reports", (root, initial) => {
  const read = "ble.liveReports", start = "ble.startSurvey", stop = "ble.stopSurvey",
    remove = "ble.removeReport", clear = "ble.clearLiveReports";
  const unavailable = "Live Bluetooth reports are unavailable.";
  // Columns the app has no order of their own for, and what a press on their heading sorts by.
  const sortedBy = {trace: "rssi", cut: "name"};
  const life = new AbortController();
  const options = {signal: life.signal};
  let context = initial, timer, running, waiting, pending, followed, startReason;
  let asked, available, picked, reported = [], boardsOf = new Map();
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

  const given = value => value ?? "not given";

  function table(host, name, label, rowKey, columns, post, emit = initial.selectedRows) {
    return CCGrid.mount(host, {
      documentId: initial.documentId, revision: initial.revision, table: name,
      schemaVersion: 1, label, rowKey, outputOnly: true, emit, post,
      fields: columns.map(([id, label, type = "string", width = 150]) => ({id, label, type, width}))
    });
  }

  // With the revision named the grid looks for each selected row in the new page, so a row that
  // went is no longer copied. With no value for it the grid does not scroll after its first row.
  const reload = grid => grid.load({revision: undefined});

  function reportPage(_, {revision, cursor, limit, sort}) {
    const order = sort[0];
    const values = order ? [...reported].sort((a, b) => {
      const left = a[order.id], right = b[order.id];
      if (left == null || right == null) return Number(left == null) - Number(right == null);
      const diff = typeof left === "number" ? left - right :
        left.localeCompare(right, undefined, {numeric: true});
      return order.direction === "desc" ? -diff : diff;
    }) : reported;
    const offset = Number(cursor) || 0;
    return {revision, valid: true, total: values.length, matched: values.length,
      page: values.slice(offset, offset + limit).map(row =>
        ({...row, scan_epoch: given(row.scan_epoch), reported_index: given(row.reported_index)}))};
  }

  const ageAt = (now, at) => Math.max(0, Math.floor(now - at));

  function boardsHeard({seenBy, boardsGone}, now) {
    const heard = seenBy.map(board => board.port + " (" + board.firmware + ") " +
      (board.rssi == null ? "signal not given" : board.rssi + " dBm") + ", " + ageAt(now, board.last) +
      " s ago, heard " + board.count + ", session " + board.session);
    if (boardsGone > 0) heard.push("Earlier board entries dropped: " + boardsGone);
    return heard;
  }

  function deviceCells(row, now) {
    const cut = [row.nameIncomplete && "name", row.labelIncomplete && "label"].filter(Boolean);
    return {
      addr: row.addr, name: row.name || (row.label && row.label + " (label)"),
      rssi: given(row.rssi), heardBy: boardsOf.get(row.addr).join("; "), vendor: row.vendor,
      first: ageAt(now, row.first_seen), last: ageAt(now, row.last_seen),
      cut: cut.length ? cut.join(" and ") + " incomplete" : "",
      trace: row.samples.map(({rssi}) =>
        "▁▂▃▄▅▆▇█"[Math.max(0, Math.min(7, Math.floor((rssi + 100) / 10)))]).join("")
    };
  }

  // Only the device grid asks for a read, so a scroll, a sort, a refresh and the timer each end
  // the read before them. The reports and the counts come from the same answer.
  async function devicePage(_, {revision, cursor, sort}) {
    clearTimeout(timer);
    const order = sort[0], current = context;
    const request = waiting = asked = {offset: Number(cursor) || 0,
      sort: order ? sortedBy[order.id] || order.id : "recent",
      down: order ? order.direction === "desc" : true};
    controls();
    const data = blocked() ? null : await current.invoke(read, request);
    if (request !== waiting || current !== context || life.signal.aborted) return {status: "stale"};
    waiting = null;
    show(data);
    controls();
    if (data && !pending) timer = setTimeout(updateReports, 3000);
    const {rows, total, next} = data?.devices || {rows: [], total: 0};
    boardsOf = new Map(rows.map(row => [row.addr, boardsHeard(row, data.now)]));
    return {revision, valid: true, total, matched: total, nextCursor: next?.fixed.offset,
      page: rows.map(row => deviceCells(row, data.now))};
  }

  add(root, "p", "Hunt lists a device only when a board reports a device address. Heard by gives each " +
    "board's own reading, the board that heard the device last first. Select a device to list them. " +
    "Each trace shows the latest 12 readings from the last minute, oldest first.");
  const deviceHost = add(root, "div", "", "ble-grid");
  // Eight boards do not fit in a cell, and only a mouse can ask a cell for its full text.
  const boardList = add(root, "ul", "");
  boardList.hidden = true;
  const deviceCount = add(root, "p", "");
  add(root, "p", "Scan reports · A board can print a name or an address in the same field. Labels cannot identify devices.");
  const notice = add(root, "p", "", "ble-notice");
  const erase = add(root, "div", "", "ble-line");
  const drop = add(erase, "button", "Remove report · ERASES");
  const empty = add(erase, "button", "Clear live reports · ERASES");
  const reportHost = add(root, "div", "", "ble-grid");
  const reportCount = add(root, "p", "");
  add(root, "p", "For feed losses, see Diagnostics, live store.");
  add(root, "p", "These controls affect only this live list. The older Hunt page (/reform) keeps its " +
    "own list until it is cleared there or the app closes.");

  // Calls *choose* with the one selected row's key, or with none.
  const choosing = choose => event => {
    if (event.type === "select") choose(event.keys.length === 1 && !event.hidden ? event.keys[0] : undefined);
    return initial.selectedRows(event);
  };

  function pickReport(key) {
    picked = key;
    controls();
  }

  function listBoards(addr) {
    const heard = boardsOf.get(addr);
    boardList.replaceChildren();
    boardList.hidden = !heard;
    boardList.setAttribute("aria-label", heard ? "Boards that heard " + addr : "");
    for (const entry of heard || []) add(boardList, "li", entry);
  }

  const reports = table(reportHost, "ble.observations", "BLE scan reports", "observation_id", [
    ["label", "Reported label"], ["cut", "Incomplete"], ["rssi", "Signal (dBm)", "number"],
    ["device_source", "Board"], ["observed_at", "Observed", "string", 272], ["format", "Format"],
    ["connection_epoch", "Connection"], ["scan_epoch", "List scan"],
    ["reported_index", "List number"]
  ], reportPage, choosing(pickReport));

  function blocked() {
    return context.connected ? context.registry.reason(read, context) : "Offline.";
  }

  function offer(id, control, request) {
    if (control.disabled) delete context.requests[id];
    else context.requests[id] = request;
  }

  function controls() {
    const closed = blocked();
    const busy = pending ? "Waiting for a reply." : "";
    disable(refresh, closed || busy);
    disable(board, busy || (board.length < 2 ? "Connect a Marauder board in Inventory." : ""));
    disable(begin, context.registry.reason(start, context) || closed || busy || startReason || board.title ||
      (!running ? "Survey status unavailable." : !board.value ? "Choose a board." :
        running.some(run => run.port === board.value) ? "This board is already scanning." : ""));
    const why = !running ? "Survey status unavailable." :
      !running.length ? "No BLE survey is running." : "";
    disable(select, why || busy);
    disable(halt, context.registry.reason(stop, context) || select.title ||
      (select.value ? "" : "Choose a running survey."));
    const missing = closed || busy || (available ? "" : unavailable);
    disable(drop, context.registry.reason(remove, context) || missing ||
      (picked ? "" : "Select one scan report."));
    disable(empty, context.registry.reason(clear, context) || missing ||
      (reported.length ? "" : "There are no live scan reports."));
    offer(start, begin, {port: board.value});
    offer(stop, halt, {runId: select.value});
    offer(read, refresh, asked);
    offer(remove, drop, {record: picked});
    offer(clear, empty, {});
    if (closed) status.textContent = closed;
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

  function tally(node, name, counts, removed) {
    node.textContent = !counts ? "" : name + " held " + counts.held + " of " + counts.cap +
      ". Dropped at capacity " + counts.dropped + "." +
      (removed ? " Removed " + counts.removed + "." : "");
  }

  function show(data) {
    available = data?.available;
    reported = (data?.reports.rows || []).map(row =>
      ({...row, cut: row.label_truncated ? "label incomplete" : ""}));
    reload(reports);
    // Nothing removes a device from the live table yet, so a zero would only raise the question.
    tally(deviceCount, "Devices", data?.deviceCounts, data?.deviceCounts?.removed);
    tally(reportCount, "Scan reports", data?.reportCounts, true);
    notice.textContent = data && !available ? unavailable : "";
    if (!data) {
      board.replaceChildren();
      status.textContent = "Refresh failed. Survey status may be out of date. Refresh reports to retry.";
      return;
    }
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
    status.textContent = running ? "" : "Survey status unavailable.";
  }

  function updateReports() {
    clearTimeout(timer);
    if (!pending) reload(devices);
  }

  function stopRequested(runId) {
    followed = runId;
    result.textContent = "Stop requested. Check the board for confirmation.";
  }

  function commandResult({detail}) {
    if (!pending && detail?.state === "stopping" && running?.some(run => run.runId === detail.runId)) {
      stopRequested(detail.runId);
      updateReports();
      return;
    }
    // The palette's own refresh or removal answers the shell. This page's reads also pass here,
    // and those are still waited for.
    if (!pending && (Number.isInteger(detail?.removed) || detail?.devices && !waiting)) updateReports();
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
    const survey = id === start || id === stop;
    if (reply.state === "unknown") {
      result.textContent = "Outcome unknown. Check the " + (survey ? "running surveys" : "scan reports") +
        " before trying again.";
    } else if (reply.state === "refused") {
      result.textContent = reply.reason || "Command cancelled.";
    } else if (id === stop) {
      stopRequested(request.runId);
    } else if (!survey) {
      const {removed} = reply.result;
      result.textContent = "Removed " + removed + (removed === 1 ? " scan report." : " scan reports.");
    }
    pending = null;
    controls();
    updateReports();
  }

  function update(next) {
    context = next;
    pending = waiting = followed = picked = available = null;
    board.replaceChildren();
    select.replaceChildren();
    running = undefined;
    reported = [];
    reload(reports);
    for (const node of [result, storage, notice, status, deviceCount, reportCount]) node.textContent = "";
    startReason = "";
    controls();
    updateReports();
  }

  root.closest("#document").addEventListener("result", commandResult, options);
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
  drop.addEventListener("click", () => act(remove), options);
  empty.addEventListener("click", () => act(clear), options);
  // Last, since the grid asks for its first page while it is mounted.
  const devices = table(deviceHost, "ble.devices", "BLE devices", "addr", [
    ["addr", "Address", "string", 182], ["name", "Name"], ["rssi", "Signal (dBm)", "number"],
    ["heardBy", "Heard by", "string", 460], ["trace", "Signal trace"], ["vendor", "Vendor"],
    ["first", "First seen (s ago)", "number"], ["last", "Last seen (s ago)", "number"],
    ["cut", "Incomplete", "string", 210]
  ], devicePage, choosing(listBoards));
  return {update, unmount() {
    life.abort();
    clearTimeout(timer);
    for (const id of [read, start, stop, remove, clear]) delete context.requests[id];
    devices.destroy();
    reports.destroy();
  }};
});
