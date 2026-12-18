"use strict";

WorkspaceRoutes.registerExtension("drive-report", "diagnostics", (root, initial) => {
  const id = "drive-report.diagnose";
  const doc = root.ownerDocument;
  const life = new AbortController();
  let state, loading, download;

  function add(parent, tag, text = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "drive-diagnostics";
  add(root, "style", `
    .drive-diagnostics, .drive-diagnostics section {
      display: grid; min-width: 0; gap: 8px; font-size: 13px;
    }
    .drive-diagnostics :where(p, h3) { margin: 0; }
    .drive-diagnostics h3 { background: var(--header); padding: 4px 8px; font-size: inherit; }
    .drive-diagnostics .line, .drive-diagnostics label {
      display: flex; align-items: center; flex-wrap: wrap; gap: 8px; min-width: 0;
    }
    .drive-diagnostics .line { gap: 8px 12px; }
    .drive-diagnostics select { max-width: 100%; min-width: 0; }
    .drive-diagnostics a { color: var(--focus); }
    .drive-diagnostics .issue { color: var(--warning); }
    .drive-diagnostics .note { color: var(--secondary); }
    .drive-diagnostics section:empty, .drive-diagnostics p:empty { display: none; }
  `);
  function line() {
    const row = add(root, "div");
    row.className = "line";
    return row;
  }

  const fields = {};
  function select(row, key, label, options) {
    const field = fields[key] = add(add(row, "label", label), "select");
    field.setAttribute("aria-label", label);
    for (const [value, text] of options) add(field, "option", text).value = value;
  }

  const surveys = line();
  select(surveys, "a", "Survey A", [["", "None"]]);
  select(surveys, "b", "Survey B", [["", "None"]]);
  select(surveys, "samples", "Synthetic rows", [[128, "128"], [1024, "1024"], [0, "Skip"]]);
  const hint = add(root, "p");
  hint.className = "note";
  add(root, "h3", "Reported port prerequisites");
  const checks = line();
  const requirements = [
    ["adapter", "Adapter", "available", "missing"],
    ["driver", "Host driver", "installed", "missing"],
    ["routing", "Route", "expansion", "other"],
    ["uart", "UART", "free", "occupied"],
    ["power", "Power", "sufficient", "insufficient"]
  ];
  for (const [key, label, yes, no] of requirements) {
    select(checks, key, label, ["unknown", yes, no].map(value =>
      [value, value[0].toUpperCase() + value.slice(1)]));
  }
  const actions = line();
  const button = add(actions, "button", "Check drive readiness");
  button.type = "button";
  const status = add(actions, "span");
  status.setAttribute("role", "status");
  const output = add(root, "section");
  output.setAttribute("aria-label", "Readiness report");
  output.setAttribute("aria-live", "polite");

  function clear() {
    if (download) URL.revokeObjectURL(download);
    download = null;
    output.replaceChildren();
  }

  function edit() {
    clear();
    const request = Object.fromEntries(Object.entries(fields).map(([key, field]) => [key, field.value]));
    request.samples = Number(request.samples);
    state.requests[id] = request;
    status.textContent = "Offline only. This check never probes ports or accessories.";
  }

  function rowCount(count) {
    return count === 1 ? "1 row" : count + " rows";
  }

  function timing(side) {
    if (!side.recorded) return "No rows";
    if (side.span_seconds == null) return "1 row · Interval unknown";
    return rowCount(side.rows) + " · " + side.span_seconds.toFixed(3) + " s span · " +
      side.mean_interval_ms.toFixed(2) + " ms mean interval";
  }

  function show(result) {
    const {app_inventory: app, prerequisites: port, saved, synthetic} = result;
    add(output, "h3", "Current app records");
    add(output, "p", `${app.registered} registered · ${app.linked} linked · ` +
      `${app.reserved} reserved ports · ${app.unsupported} unsupported app drivers`);
    add(output, "h3", "Reported prerequisites");
    const unmet = requirements.filter(([key]) => port.unmet.includes(key)).map(([, label]) => label);
    const summary = unmet.length ? "Unmet prerequisites · " + unmet.join(", ") :
      port.unknown.length ? "Incomplete report" : "Reported prerequisites met";
    add(output, "p", summary + ". Accessory presence unverified.").className =
      port.unmet.length || port.unknown.length ? "issue" : "";
    add(output, "p", requirements.map(([key, label]) => label + " " + port.reported[key]).join(" · "));
    if (saved.rows.length) {
      add(output, "h3", "Saved observations · A " + rowCount(saved.rows[0]) + " · B " + rowCount(saved.rows[1]));
      saved.sources.forEach(({family, baseline, comparison}, index) => {
        const row = add(output, "div");
        row.className = "line";
        const label = {host_ble: "Host BLE", host_wifi: "Host Wi-Fi", board: "Board"}[family];
        add(row, "strong", (index + 1) + ". " + (label || family.replaceAll("_", " ")));
        add(row, "span", "A · " + timing(baseline));
        add(row, "span", "B · " + timing(comparison));
      });
      add(output, "p", "Intervals use recorded sighting times. No rows means no saved evidence for that source.").className = "note";
    }
    if (synthetic) {
      add(output, "h3", "Synthetic " + synthetic.format + " parser trial");
      add(output, "p", `${synthetic.samples} samples · ${synthetic.bytes} bytes · ` +
        `${(synthetic.elapsed_ns / 1e6).toFixed(3)} ms total · ` +
        `${(synthetic.ns_per_sample / 1000).toFixed(3)} µs per sample`);
    } else {
      add(output, "p", "Parser trial skipped. Choose two surveys with saved data and a sample size.");
    }
    download = URL.createObjectURL(new Blob([JSON.stringify(result, null, 2)], {type: "application/json"}));
    const link = add(output, "a", "Save redacted report (JSON)");
    link.download = "drive-diagnostics.json";
    link.href = download;
  }

  async function load(signal) {
    try {
      const read = state.fetch || doc.defaultView.fetch.bind(doc.defaultView);
      let cursor = 0;
      while (!signal.aborted) {
        const response = await read("/api/drive/sessions?view=diagnostics&limit=500&cursor=" + cursor,
          {credentials: "same-origin", cache: "no-store", redirect: "error", signal});
        if (!response.ok) throw Error();
        const page = await response.json();
        if (signal.aborted) return;
        for (const item of page.rows) {
          for (const field of [fields.a, fields.b]) {
            add(field, "option", item.id + " · " + rowCount(item.rows)).value = item.id;
          }
        }
        if (page.rows.length < 500 || page.next_cursor <= cursor) break;
        cursor = page.next_cursor;
      }
      if (signal.aborted) return;
      fields.a.disabled = fields.b.disabled = fields.a.options.length < 3;
      hint.textContent = fields.a.disabled ? "Comparison needs two completed surveys. Readiness is available separately." :
        "Choose two saved surveys to compare, or leave both blank for readiness alone.";
    } catch {
      if (!signal.aborted) hint.textContent = "Saved surveys unavailable. Reopen Drive to retry.";
    }
  }

  function update(next) {
    loading?.abort();
    state = next;
    const reason = state.registry.reason(id, state);
    button.disabled = Boolean(reason);
    for (const field of Object.values(fields)) field.disabled = Boolean(reason);
    for (const field of [fields.a, fields.b]) {
      field.options.length = 1;
      field.disabled = true;
    }
    clear();
    delete state.requests[id];
    status.textContent = reason || "";
    hint.textContent = "";
    if (reason) return;
    edit();
    hint.textContent = "Loading saved surveys…";
    loading = new AbortController();
    load(loading.signal);
  }

  root.addEventListener("change", () => {
    state.emit("cancelConfirmation");
    edit();
  }, {signal: life.signal});
  button.addEventListener("click", async () => {
    clear();
    const request = state.requests[id] = {...state.requests[id]};
    status.textContent = "Checking records…";
    const result = await state.invoke(id, request);
    if (life.signal.aborted || request !== state.requests[id]) return;
    status.textContent = result ? "Report complete. No hardware probe." : "No report. Check the selection and try again.";
    if (result) show(result);
  }, {signal: life.signal});

  update(initial);
  return {update, unmount() {
    life.abort();
    loading?.abort();
    delete state.requests[id];
    clear();
    root.replaceChildren();
  }};
});
