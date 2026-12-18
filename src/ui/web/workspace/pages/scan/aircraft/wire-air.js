"use strict";

WorkspaceRoutes.registerExtension("aircraft", "wire-air", (root, context) => {
  const id = "aircraft.continuity";
  const life = new AbortController();
  const { signal } = life;

  function add(parent, tag, text) {
    const node = root.ownerDocument.createElement(tag);
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }

  root.classList.add("air-continuity");
  add(root, "style", `
    .air-continuity { display: grid; gap: 8px; font-size: 13px; min-width: 0; }
    .air-continuity form, .air-continuity label {
      display: flex; flex-wrap: wrap; gap: 8px; align-items: center; min-width: 0;
    }
    .air-continuity input { font: inherit; max-width: 100%; }
    .air-continuity input::file-selector-button {
      font: inherit; color: var(--text); background: var(--chrome);
      border: 1px solid var(--secondary); border-radius: 3px; min-height: var(--control);
    }
    .air-continuity p { color: var(--secondary); margin: 0; }
    .air-continuity [role=region] { overflow: auto; }
    .air-continuity h3 { margin: 8px 0; font-size: 15px; }
    .air-continuity table { border-collapse: collapse; font-variant-numeric: tabular-nums; }
    .air-continuity th { background: var(--header); height: 24px; }
    .air-continuity :is(td, th) {
      white-space: nowrap; padding: 4px 10px; text-align: right; border-bottom: 1px solid var(--divider);
    }
    .air-continuity :is(td, th):first-child { text-align: left; }
  `);
  const form = add(root, "form");
  const file = add(add(form, "label", "Aircraft file"), "input");
  file.type = "file";
  file.accept = ".jsonl,.ndjson";
  const check = add(form, "button", "Check aircraft continuity");
  add(root, "p", "Choose one saved aircraft.jsonl session up to 48,000 bytes. " +
    "Each line holds one aircraft record. Include receiver_s on every line to measure reception gaps.");
  const status = add(root, "div");
  status.setAttribute("role", "status");
  const report = add(root, "div");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Aircraft continuity");
  report.setAttribute("aria-live", "polite");

  function table(title, columns) {
    add(report, "h3", title);
    const grid = add(report, "table");
    grid.setAttribute("aria-label", title);
    const header = add(add(grid, "thead"), "tr");
    for (const column of columns) add(header, "th", column).scope = "col";
    const body = add(grid, "tbody");
    return (cells, warning) => {
      const row = add(body, "tr");
      if (warning) row.className = "ws-warning";
      for (const value of cells) add(row, "td", value);
    };
  }

  const utc = stamp => stamp === null ? "Unavailable" :
    new Date(stamp * 1000).toISOString().replace("T", " ").replace(/(\.000)?Z$/, "");

  function show({ detail }) {
    const result = detail?.continuity;
    if (!result || !context.requests[id]) return;
    report.replaceChildren();
    status.textContent = "";
    const received = result.time_basis === "receiver_s";
    add(report, "p", (received ? "Gaps use saved receiver times." :
      "Receiver times unavailable. Gaps use last_seen and cannot establish reception loss.") +
      " Times are UTC. Identifiers and coordinates withheld. Loss before saving is unknown.");
    const windowRow = table("Continuity by source", [
      "Source", "Start", "End", "Records", "Gap before", "Reason", "Clock conflicts"
    ]);
    for (const span of result.windows) {
      windowRow([span.source, utc(span.start_s), utc(span.end_s), span.observations,
        span.gap_before_s + " s", span.gap_reason?.replaceAll("_", " ") || "None",
        span.clock_conflicts], span.gap_reason || span.clock_conflicts);
    }
    add(report, "p", "A gap exceeds " + result.max_gap_s + " s. A position is stale after " +
      result.stale_after_s + " s at the " + (received ? "receiver" : "report") + " time.");
    const recordRow = table("Records in file order", [
      "Line", "Source", "Received", "Last seen", "Position time", "Position"
    ]);
    for (const row of result.records) {
      const quality = row.stale ? "Stale position" :
        row.stale === null && row.pos_time !== null ? "Age unknown" : row.position_quality;
      recordRow([row.line, row.source, utc(row.receiver_s), utc(row.last_seen),
        utc(row.pos_time), quality], row.stale !== false);
    }
    report.hidden = false;
  }

  function reset() {
    delete context.requests[id];
    check.disabled = true;
    report.hidden = true;
    report.replaceChildren();
    status.textContent = context.document.result?.continuity ? "Raw shows the previous file." : "";
  }

  file.addEventListener("change", async () => {
    context.emit("cancelConfirmation");
    reset();
    const selected = file.files[0];
    if (!selected) return;
    if (!selected.size || selected.size > 48000) {
      status.textContent = "Select a nonempty file up to 48,000 bytes. " + status.textContent;
      return;
    }
    try {
      const bytes = new Uint8Array(await selected.arrayBuffer());
      if (signal.aborted || selected !== file.files[0]) return;
      context.requests[id] = { content: btoa(String.fromCharCode(...bytes)) };
      check.disabled = false;
    } catch {
      if (!signal.aborted && selected === file.files[0]) status.textContent = "Could not read this file.";
    }
  }, { signal });

  form.addEventListener("submit", async event => {
    event.preventDefault();
    const request = context.requests[id];
    if (request) await context.invoke(id, request);
  }, { signal });
  root.closest("#document").addEventListener("result", show, { signal });

  function update(next) {
    context = next;
    reset();
    file.value = "";
    const reason = context.registry.reason(id, context);
    file.disabled = Boolean(reason);
    if (reason) status.textContent = reason;
  }

  update(context);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
