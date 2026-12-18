"use strict";

WorkspaceRoutes.registerExtension("ble", "wire-bluetooth", (root, context) => {
  const id = "ble.readControllerLog";
  const life = new AbortController();
  const {signal} = life;
  let selection = 0;

  function add(parent, tag, text = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "controller-log";
  add(root, "style", `
    .controller-log { display: grid; min-width: 0; gap: var(--ws-gap-sm);
      font-size: var(--ws-control-size); overflow-wrap: anywhere; }
    .controller-log .choices, .controller-log label { display: flex; flex-wrap: wrap;
      align-items: center; gap: var(--ws-gap-sm); min-width: 0; }
    .controller-log input { max-width: 100%; min-width: 0; font: inherit; }
    .controller-log input::file-selector-button { background: var(--ws-chrome);
      border: var(--ws-divider-width) solid var(--ws-secondary); color: var(--ws-text);
      border-radius: var(--ws-radius); min-height: var(--ws-control-height); font: inherit; }
    .controller-log h3 { background: var(--ws-header); padding: var(--ws-gap-xs) var(--ws-cell-inset);
      font-size: var(--ws-control-size); }
    .controller-log p { color: var(--ws-secondary); margin-block: var(--ws-gap-xs); }
    .controller-log [role=status]:empty { display: none; }
    .controller-log .warning { color: var(--ws-warning); }
    .controller-log .evidence { min-width: 0; }
    .controller-log pre, .controller-log .rows { max-height: var(--ws-pane-min);
      overflow: auto; background: var(--ws-canvas); font: var(--ws-data-size)/var(--ws-raw-line) var(--ws-font-data); }
    .controller-log pre { padding-inline: var(--ws-cell-inset); user-select: text; }
    .controller-log table { border-collapse: collapse; width: 100%; white-space: nowrap; }
    .controller-log :is(td, th) { text-align: left; padding: var(--ws-gap-xs) var(--ws-cell-inset);
      border-bottom: var(--ws-divider-width) solid var(--ws-row-line); }
    .controller-log th { position: sticky; top: 0; background: var(--ws-chrome); }
  `);
  const choices = add(root, "div");
  choices.className = "choices";
  const file = add(add(choices, "label", "H4 btsnoop file"), "input");
  file.type = "file";
  const button = add(choices, "button", "Read controller log");
  button.type = "button";
  add(root, "p", "Read only · Up to 48,000 bytes. Addresses and packet contents stay out of the results.");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const evidence = add(root, "div");
  evidence.className = "evidence";

  function table(title, columns, rows) {
    add(evidence, "h3", title);
    const scroll = add(evidence, "div");
    scroll.className = "rows";
    scroll.tabIndex = 0;
    const grid = add(scroll, "table");
    grid.setAttribute("aria-label", title);
    const head = add(add(grid, "thead"), "tr");
    for (const column of columns) add(head, "th", column).scope = "col";
    const body = add(grid, "tbody");
    for (const values of rows) {
      const row = add(body, "tr");
      for (const value of values) add(row, "td", value ?? "Unknown");
    }
  }

  function span(row) {
    const start = BigInt(row.start_ns);
    const fraction = (start % 1000000000n + 1000000000n) % 1000000000n;
    const date = new Date(Number((start - fraction) / 1000000n));
    const utc = Number.isNaN(date.getTime()) ? row.start_ns + " ns since epoch" :
      date.toISOString().slice(0, -5).replace("T", " ") + "." +
      (fraction / 1000n).toString().padStart(6, "0");
    return [utc, Number(BigInt(row.end_ns) - start) / 1000000];
  }

  function show({detail}) {
    if (detail?.kind !== "controllerLog" || detail.selection !== selection) return;
    const {capture, history} = detail;
    evidence.replaceChildren();
    status.textContent = "";
    add(evidence, "h3", "Raw output");
    const raw = add(evidence, "pre", JSON.stringify(detail, null, 2));
    raw.tabIndex = 0;
    raw.setAttribute("aria-label", "Controller log result");
    add(evidence, "p", capture.events.length + " events · " + capture.intervals.length +
      " intervals · " + capture.gaps.length + " gaps. Peer names apply only to this log.");
    if (capture.gaps.length) {
      table("Capture gaps", ["Start (UTC)", "Duration (ms)", "Reason", "Dropped records"],
        capture.gaps.map(g => [...span(g), g.reason, g.missing_records]));
    }
    const info = history.status;
    const storage = info?.available ? " · " + info.storage + " · " + history.rows.length +
      " reports checked" : "";
    add(evidence, "p", "Retained history · " + history.state + storage +
      (info?.reason ? " · " + info.reason : "")).className =
      history.state === "available" && !info?.full ? "" : "warning";
    if (history.state === "partial") {
      add(evidence, "p", "Incomplete counts. Some reports could not be checked.").className = "warning";
    }
    if (capture.intervals.length) {
      table("Session intervals", ["Peer", "Start (UTC)", "Duration (ms)", "Events", "Reports in interval"],
        capture.intervals.map(i => [i.alias, ...span(i), i.event_count, i.reports]));
      add(evidence, "p", "Reports overlap by time only. Clocks may differ. An overlap cannot identify a peer.");
    } else {
      add(evidence, "p", "No peer intervals in this log.");
    }
  }

  function reset() {
    ++selection;
    delete context.requests[id];
    button.disabled = true;
    evidence.replaceChildren();
    status.textContent = "";
  }

  async function select() {
    context.emit("cancelConfirmation");
    reset();
    const current = selection;
    const chosen = file.files[0];
    if (!chosen) return;
    if (!chosen.size || chosen.size > 48000) {
      status.textContent = "Choose a nonempty log up to 48,000 bytes.";
      return;
    }
    try {
      const bytes = new Uint8Array(await chosen.arrayBuffer());
      if (current !== selection) return;
      context.requests[id] = {content: btoa(String.fromCharCode(...bytes)), selection};
      button.disabled = false;
    } catch {
      if (current === selection) status.textContent = "Could not read the file. Choose it again.";
    }
  }

  async function read() {
    const request = context.requests[id];
    if (!request || button.disabled) return;
    button.disabled = true;
    status.textContent = "Reading controller log…";
    const result = await context.invoke(id, request);
    if (request !== context.requests[id]) return;
    button.disabled = false;
    if (!result) {
      status.textContent = root.ownerDocument.getElementById("command-announcement").textContent ||
        "No result returned. Try reading the file again.";
    }
  }

  function update(next) {
    reset();
    context = next;
    file.value = "";
    file.disabled = Boolean(context.registry.reason(id, context));
    if (file.disabled) status.textContent = "Open the local desktop workspace as an operator to read logs.";
  }

  root.closest("#document").addEventListener("result", show, {signal});
  file.addEventListener("change", select, {signal});
  button.addEventListener("click", read, {signal});
  update(context);
  return {update, unmount() {
    life.abort();
    reset();
    root.replaceChildren();
  }};
});
