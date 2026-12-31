"use strict";

WorkspaceRoutes.registerExtension("drive", "wire-drive-live", (root, context) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const life = new AbortController();
  const requests = context.requests;
  let recording = "";
  let stoppedRecord = "";
  let said = "";
  let cursor = 0;
  let missed = 0;
  let timer;
  let generation = 0;
  let starting = false;
  let interrupted = false;
  let grid;
  let rows = [];

  function add(parent, tag, text = "") {
    const el = doc.createElement(tag);
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function button(parent, label, id) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.onclick = () => run(id);
    return node;
  }

  const inputs = add(root, "fieldset");
  add(inputs, "legend", "Record observations from a connected board");
  const board = add(add(inputs, "label", "Board "), "select");
  button(inputs, "Check drive inputs", "drive.preflight");
  const begin = button(inputs, "Start drive · TX · WRITES", "drive.begin");
  begin.className = "ws-danger";
  begin.disabled = true;
  add(inputs, "p", "Records the existing feed and GPS positions locally. Use only with permission.");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const notice = add(root, "p");
  notice.className = "ws-warning";
  const refresh = button(root, "Refresh drive", "drive.monitor");
  const stop = button(root, "Stop and save", "drive.finish");
  const halt = button(root, "End drive locally", "drive.halt");
  halt.hidden = stop.hidden = true;
  const live = add(root, "div");
  const saved = add(root, "fieldset");
  saved.hidden = true;
  add(saved, "legend", "Saved drives");
  const records = add(add(saved, "label", "Session "), "select");
  button(saved, "Open drive report", "drive.summary");
  const summary = add(saved, "p");

  function selectBoard() {
    requests["drive.preflight"] = {board: board.value};
    delete requests["drive.begin"];
    begin.disabled = true;
  }

  board.onchange = () => {
    selectBoard();
    run("drive.preflight");
  };
  records.onchange = () => {
    requests["drive.summary"] = {record: records.value};
    summary.textContent = "";
  };

  function poll(delay) {
    clearTimeout(timer);
    if (context.registry.reason("drive.monitor", context)) return;
    timer = setTimeout(() => {
      run("drive.monitor");
    }, delay);
  }

  async function run(id) {
    const ticket = generation;
    const starts = id === "drive.begin";
    const follows = id === "drive.monitor";
    if (starts) {
      starting = true;
      interrupted = false;
      inputs.disabled = true;
    }
    if (follows) refresh.disabled = true;
    const sent = context.attempt(id, requests[id] || {});
    if (id === "drive.summary") {
      host.dispatchEvent(new doc.defaultView.CustomEvent("driveReportAsked", {detail: sent}));
    }
    const outcome = await sent;
    if (life.signal.aborted || ticket !== generation) return;
    if (starts) {
      starting = false;
      inputs.disabled = false;
    }
    if (follows) refresh.disabled = false;
    if (outcome.state !== "done") {
      notice.textContent = outcome.state === "unknown" ? "Result unknown. Refresh drive status." :
        doc.getElementById("command-announcement").textContent || "Request cancelled.";
      if (follows && outcome.state === "refused") {
        halt.hidden = !!context.registry.reason("drive.halt", context);
      }
      if (recording || outcome.state === "unknown") poll(2000);
    }
  }

  function showCheck(result) {
    if (recording) return;
    board.replaceChildren();
    for (const port of result.boards) add(board, "option", port).value = port;
    if (result.boards.includes(result.board)) board.value = result.board;
    selectBoard();
    status.textContent = result.reason;
    if (result.ok) {
      requests["drive.begin"] = {board: result.board, check: result.check};
      begin.disabled = false;
      status.textContent = result.board + " is ready. Row policy " + result.policy +
        ". Free space " + Math.floor(result.free / 1048576) + " MiB.";
    }
  }

  function sources(data) {
    const gps = data.position;
    const confidence = !gps.usable ? gps.reason || "No fix" :
      gps.sure === true ? "Trusted" : gps.sure === false ? "Untrusted" : "Unknown";
    rows = data.sources.map(source => ({
      ...source, age: gps.age_seconds == null ? null : Number(gps.age_seconds.toFixed(2)),
      confidence, state: source.started === false ? "Unavailable" :
        source.stale ? "Silent" : source.started ? "Listening" : data.state
    }));
    if (grid) return grid.load();
    const columns = {port: "Source", state: "State", wifi: "Wi-Fi", ble: "BLE",
      bt: "Classic BT", age: "GPS age (s)", confidence: "Confidence", silent_s: "Silent (s)"};
    const fields = Object.entries(columns).map(([id, label]) => ({id, label, width: 112,
      type: ["port", "state", "confidence"].includes(id) ? "string" : "number",
      cardinality: "one", nullable: true}));
    grid = CCGrid.mount(live, {documentId: context.documentId, table: "driveSources",
      schemaVersion: 1, revision: context.revision, rowKey: "port", fields,
      label: "Drive sources", emit() {},
      async post(url, request) {
        const order = request.sort[0];
        const page = rows.slice();
        if (order) page.sort((a, b) => (order.direction === "asc" ? 1 : -1) *
          String(a[order.id]).localeCompare(String(b[order.id]), undefined, {numeric: true}));
        return {revision: request.revision, valid: true, page, matched: page.length,
          total: page.length, nextCursor: null};
      }});
  }

  function clearSources() {
    grid?.destroy();
    grid = null;
    live.replaceChildren();
    stop.hidden = true;
    delete requests["drive.finish"];
  }

  function showStatus(data) {
    const last = recording || stoppedRecord;
    stoppedRecord = "";
    recording = data.record;
    stop.hidden = !recording || data.auto;
    halt.hidden = !recording || !data.auto;
    inputs.hidden = !!recording;
    inputs.disabled = starting;
    if (recording !== last) missed = 0;
    cursor = data.next_cursor ?? 0;
    requests["drive.monitor"] = {record: recording, cursor};
    if (!recording) {
      clearSources();
      const pick = last || records.value;
      records.replaceChildren();
      for (const row of data.saved) add(records, "option", row.id + " " + row.name).value = row.id;
      saved.hidden = !data.saved.length;
      if (data.saved.some(row => row.id === pick)) records.value = pick;
      records.onchange();
      status.textContent = "Drive stopped.";
      if (data.said) notice.textContent = said = data.said;
      if (last && records.value === last) {
        run("drive.summary").then(() => {
          if (!life.signal.aborted && !recording && !starting) run("drive.preflight");
        });
      } else run("drive.preflight");
      return;
    }
    saved.hidden = true;
    said = "";
    requests["drive.finish"] = {record: recording};
    delete requests["drive.begin"];
    const counts = data.counts;
    missed += data.dropped;
    status.textContent = [recording, data.state === "waiting" ? "Waiting for GPS" : data.state,
      counts.stored + " stored", counts.pending + " pending", counts.placed + " placed",
      counts.unplaced + " unplaced", counts.dropped + " dropped", missed + " missed live",
      data.rows.length + " new observations"].join(" · ");
    notice.textContent = data.warnings.join(" ");
    sources(data);
    poll(1500);
  }

  function result({detail}) {
    if (!detail?.kind?.startsWith("drive")) return;
    notice.textContent = said;
    switch (detail.kind) {
      case "driveCheck": showCheck(detail); break;
      case "driveStatus": showStatus(detail); break;
      case "driveStarted":
        recording = detail.record;
        requests["drive.monitor"] = {record: recording, cursor: 0};
        if (interrupted) run("drive.halt");
        else poll(0);
        break;
      case "driveEnded":
      case "driveHalted":
        stoppedRecord = recording;
        recording = "";
        clearSources();
        notice.textContent = said = "";
        status.textContent = "Drive stopped.";
        poll(0);
        break;
      case "driveReport": {
        // Another drive may have been chosen while the report was read.
        if (detail.record !== requests["drive.summary"]?.record) break;
        const info = detail.overview;
        summary.textContent = [detail.record, detail.state, detail.message,
          info && detail.rows + (detail.rows === 1 ? " saved row" : " saved rows"),
          info && info.devices + (info.devices === 1 ? " device" : " devices"),
          info && info.wifi + " Wi-Fi", info && info.bluetooth + " Bluetooth",
          detail.damaged_rows && detail.damaged_rows + " damaged rows",
          detail.truncated && "Partial report"].filter(Boolean).join(" · ");
        break;
      }
    }
  }

  function update(next) {
    context = next;
    ++generation;
    clearTimeout(timer);
    starting = false;
    inputs.disabled = refresh.disabled = false;
    selectBoard();
    requests["drive.monitor"] = {record: recording, cursor};
    const why = context.registry.reason("drive.monitor", context);
    if (why) {
      clearSources();
      records.replaceChildren();
      board.replaceChildren();
      summary.textContent = notice.textContent = "";
      saved.hidden = true;
      halt.hidden = !!context.registry.reason("drive.halt", context);
      inputs.disabled = refresh.disabled = true;
      status.textContent = halt.hidden ? why :
        "Live status unavailable. End drive locally stops recording and keeps the files without uploading.";
    } else run("drive.monitor");
  }

  host.addEventListener("result", result, {signal: life.signal});
  doc.addEventListener("stopRequested", () => {
    interrupted = starting;
    clearTimeout(timer);
    run("drive.halt");
  }, {signal: life.signal});
  update(context);
  return {update, unmount() {
    life.abort();
    clearTimeout(timer);
    grid?.destroy();
    root.replaceChildren();
  }};
});
