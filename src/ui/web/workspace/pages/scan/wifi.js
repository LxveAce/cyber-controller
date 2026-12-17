"use strict";

globalThis.CCWifi = (() => {
  const fields = [
    ["kind", "Type", 112], ["name", "SSID", 174], ["address", "BSSID / station", 166],
    ["channel", "Channel", 94, "number"], ["rssi", "Signal (dBm)", 116, "number"],
    ["security", "Security (Hunt)", 142], ["port", "Board", 110], ["ap", "Station's AP", 166],
    ["first_seen", "First seen (UTC)", 238], ["last_seen", "Last seen (UTC)", 238]
  ].map(([id, label, width, type = "string"]) => ({id, label, width, type, nullable: true}));

  function page(rows, {revision, cursor, limit, sort}) {
    const order = sort[0];
    if (order) rows = rows.slice().sort((a, b) => {
      const x = a[order.id], y = b[order.id];
      if (x == null || y == null) return Number(x == null) - Number(y == null);
      const diff = typeof x === "number" ? x - y : x.localeCompare(y, undefined, {numeric: true});
      return order.direction === "asc" ? diff : -diff;
    });
    const start = Number(cursor) || 0;
    return {revision, valid: true, total: rows.length, matched: rows.length,
      page: rows.slice(start, start + limit)};
  }

  function mount(root, initial) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    const panel = add(root, "div", "", "wifi-survey");
    const bar = add(panel, "div", "", "wifi-controls");
    const board = add(add(bar, "label", "Board"), "select");
    board.setAttribute("aria-label", "Board");
    const start = add(bar, "button", "Start survey · WRITES", "wifi-start");
    start.dataset.startCommand = "wifi.start";
    const stop = add(bar, "button", "Stop survey", "wifi-stop");
    const refresh = add(bar, "button", "Refresh surveys");
    const hint = add(panel, "p", "", "wifi-note");
    const history = add(panel, "div", "", "wifi-history");
    const survey = add(add(history, "label", "Survey"), "select");
    survey.setAttribute("aria-label", "Survey");
    const state = add(history, "strong", "", "wifi-state");
    const message = add(panel, "p", "", "wifi-message");
    message.setAttribute("role", "status");
    const stale = add(panel, "p", "", "wifi-message");
    stale.setAttribute("role", "status");
    const warnings = add(panel, "p", "", "wifi-message");
    const counts = add(panel, "div", "", "wifi-channels");
    const table = add(panel, "div", "", "wifi-table");
    add(panel, "p", "Hunt shows live security only when a board reports encryption for an access point this session. " +
      "Earlier surveys show only what the app saved.", "wifi-note");

    let context, grid, timer, pending, selected, reading, stopping;
    let runs = [], rows = [];
    const current = () => runs.find(run => run.runId === selected);
    const active = run => run?.state === "running";

    function add(parent, tag, text, style) {
      const node = doc.createElement(tag);
      node.textContent = text;
      if (style) node.className = style;
      parent.append(node);
      return node;
    }

    function options(select, items, value) {
      if (items.length !== select.length || items.some(([id, text], index) =>
          select[index].value !== id || select[index].textContent !== text)) {
        select.replaceChildren();
        for (const [id, text] of items) add(select, "option", text).value = id;
      }
      select.value = value;
    }

    function control(button, id, request, reason) {
      const why = context.registry.reason(id, context) || reason || "";
      button.disabled = !!why;
      button.title = why;
      if (why) delete context.requests[id];
      else context.requests[id] = request;
      return why;
    }

    function controls() {
      const run = current();
      const waiting = pending && "Waiting for a reply.";
      const busy = runs.find(item => active(item) && item.port === board.value);
      board.disabled = !!pending || board.length < 2;
      survey.disabled = !!pending || !runs.length;
      const why = control(start, "wifi.start", {port: board.value}, waiting ||
        (!board.value && (board.length > 1 ? "Choose a board." : "Connect a Marauder board in Inventory.")) ||
        (busy && "This board is already scanning."));
      stop.textContent = active(run) ? "Stop survey on " + run.port : "Stop survey";
      state.textContent = run ? run.state + (run.saved === false ? " · not saved" : "") : "";
      if (active(run) && stopping !== selected) state.textContent += ". Use " + stop.textContent + " to finish.";
      control(stop, "wifi.stop", {runId: selected}, waiting || (!active(run) && "Select a running survey."));
      control(refresh, "wifi.refresh", {runId: selected}, waiting);
      hint.textContent = why || "A passive survey saves access points and stations to disk until you stop it.";
    }

    function showRows(report) {
      const missingSecurity = active(current()) ? null : "not recorded";
      rows = report.rows.map(row => ({...row, kind: row.kind === "ap" ? "Access point" : "Station",
        security: row.security ?? (row.kind === "ap" ? missingSecurity : null)}));
      grid.load();
      const aps = rows.filter(row => row.kind === "Access point").length;
      counts.replaceChildren();
      add(counts, "span", aps + " access points · " + (rows.length - aps) + " stations");
      for (const item of report.channels) {
        add(counts, "strong", "Ch " + item.channel + " · " + item.count);
      }
      warnings.textContent = [report.message, ...report.warnings,
        report.dropped && report.dropped + " older sightings dropped."].filter(Boolean).join(" ");
    }

    function select(runId) {
      selected = runId;
      survey.value = selected;
      grid?.destroy();
      rows = [];
      grid = CCGrid.mount(table, {documentId: context.documentId, revision: context.revision,
        table: "wifi", schemaVersion: 1, rowKey: "id", fields, density: context.density,
        label: "Access points and stations", post: (_, query) => page(rows, query), emit() {}});
      table.querySelector(".cg-bar").hidden = true;
      counts.textContent = runId ? "Loading sightings…" : "No survey selected.";
      warnings.textContent = "";
      stale.textContent = "";
      message.textContent = "";
      controls();
      read();
    }

    function schedule() {
      clearTimeout(timer);
      if (runs.some(active)) timer = setTimeout(read, 1500);
    }

    function result({detail}) {
      if (detail?.kind === "wifiStart") {
        runs.unshift({runId: detail.runId, port: detail.port, state: "running"});
        survey.prepend(new Option(detail.port + " · running", detail.runId));
        select(detail.runId);
      } else if (detail?.kind === "wifiStop") {
        stopping = detail.runId;
        message.textContent = "Stop requested. Waiting for the survey to end.";
        read();
      } else if (detail?.kind === "wifiSurvey" && detail.runId === selected) {
        stale.textContent = "";
        runs = detail.runs;
        const ports = detail.boards.map(port => [port, port]);
        options(board, [["", "Choose a board"], ...ports], detail.boards.includes(board.value)
          ? board.value : !board.value && ports.length === 1 ? ports[0][0] : "");
        const run = current() || runs.find(active) || runs[0];
        options(survey, runs.length ? runs.map(item => [item.runId,
          [item.port, item.startedAt, item.state].join(" · ")]) : [["", "No surveys yet"]], run?.runId || "");
        if (run && run.runId !== selected) return select(run.runId);
        if (run) showRows(detail);
        if (!active(run) && stopping === selected) {
          message.textContent = "";
          stopping = null;
        }
        controls();
        schedule();
      }
    }

    async function read() {
      clearTimeout(timer);
      if (life.signal.aborted) return;
      if (doc.querySelector("dialog[open]")) return schedule();
      const request = {runId: selected};
      reading = request;
      const reply = await context.attempt("wifi.refresh", request);
      if (life.signal.aborted || reading !== request || reply.state === "done") return;
      stale.textContent = "Refresh failed. Results may be out of date. Refresh surveys to retry.";
    }

    async function act(id) {
      const request = context.requests[id];
      if (!request || pending) return;
      clearTimeout(timer);
      reading = null;
      message.textContent = "";
      stopping = null;
      const before = context;
      pending = id;
      controls();
      const reply = await context.attempt(id, request);
      if (life.signal.aborted || context !== before) return;
      pending = null;
      if (reply.state !== "done") {
        message.textContent = reply.state === "unknown" ?
          "Outcome unknown. Check running surveys before trying again." :
          doc.getElementById("command-announcement").textContent || "Command cancelled.";
        if (reply.state === "unknown") read();
        else schedule();
      }
      controls();
    }

    function update(next) {
      context = next;
      pending = null;
      runs = [];
      board.replaceChildren();
      survey.replaceChildren();
      select("");
    }

    root.closest("#document").addEventListener("result", result, {signal: life.signal});
    board.onchange = controls;
    survey.onchange = () => select(survey.value);
    start.onclick = () => act("wifi.start");
    stop.onclick = () => act("wifi.stop");
    refresh.onclick = read;
    update(initial);
    return {update, destroy() {
      life.abort();
      clearTimeout(timer);
      grid.destroy();
      for (const id of ["wifi.start", "wifi.stop", "wifi.refresh"]) delete context.requests[id];
      panel.remove();
    }};
  }

  return {version: 1, mount};
})();
