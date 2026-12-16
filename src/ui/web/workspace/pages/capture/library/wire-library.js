"use strict";

WorkspaceRoutes.registerExtension("library", "wire-library", (root, context) => {
  const id = "library.index";
  const command = context.registry.commands.find(item => item.id === id);
  const host = root.closest("#document");
  if (!command || !host) return {update() {}, unmount() {}};

  const raw = host.querySelector(".work-results pre");
  const originalStyle = raw.style.cssText;
  const panel = add(root, "div", "", "capture-library");
  panel.dataset.workspace = "";
  const body = add(panel, "div", "", "lib-panel");
  const line = add(body, "div", "", "lib-line");
  const saved = add(add(line, "label", "Saved survey"), "select");
  saved.setAttribute("aria-label", "Saved survey");
  const file = add(add(line, "label", "Local survey"), "input");
  file.setAttribute("aria-label", "Local survey");
  file.type = "file";
  file.accept = ".csv,.json";
  const open = add(line, "button", command.label);
  const status = add(body, "p");
  status.setAttribute("role", "status");
  const output = add(body, "div", "", "lib-body");
  let selection = 0;
  let shown;

  function add(parent, tag, text, style) {
    const el = root.ownerDocument.createElement(tag);
    if (text != null) el.textContent = text;
    if (style) el.className = style;
    parent.append(el);
    return el;
  }

  function table(title, fields, rows) {
    const grid = add(add(output, "div", "", "table-scroll"), "table");
    add(grid, "caption", title);
    const head = add(add(grid, "thead"), "tr");
    for (const field of fields) add(head, "th", field).scope = "col";
    const list = add(grid, "tbody");
    for (const values of rows) {
      const row = add(list, "tr");
      for (const value of values) add(row, "td", value ?? "Unknown");
    }
    if (!rows.length) add(add(list, "tr"), "td", "No entries reported").colSpan = fields.length;
  }

  function reset() {
    ++selection;
    if (shown && context.document.result === shown) raw.textContent = "";
    raw.style.cssText = originalStyle;
    shown = null;
    output.replaceChildren();
    delete context.requests[id];
  }

  function selectSaved() {
    reset();
    file.value = "";
    context.requests[id] = {selection, source: saved.value, name: "", data: ""};
    const reason = context.registry.reason(id, context);
    open.disabled = file.disabled = saved.disabled = !!reason;
    status.className = reason ? "warning" : "";
    status.textContent = reason || "Read only. Choose a saved survey or preview a local CSV or JSON file up to 45 KiB.";
  }

  async function chooseFile() {
    const item = file.files[0];
    if (!item) return selectSaved();
    saved.value = "";
    reset();
    const current = selection;
    open.disabled = true;
    status.className = "warning";
    if (!item.size || item.size > 45 * 1024 || !/\.(csv|json)$/i.test(item.name)) {
      status.textContent = "Choose a nonempty CSV or JSON file up to 45 KiB.";
      return;
    }
    status.textContent = "Reading selection…";
    try {
      const bytes = new Uint8Array(await item.arrayBuffer());
      if (selection !== current) return;
      context.requests[id] = {selection, source: "", name: item.name,
        data: btoa(String.fromCharCode(...bytes))};
      open.disabled = false;
      status.className = "";
      status.textContent = item.name + " ready for a read-only preview.";
    } catch {
      if (selection === current) status.textContent = "Could not read the selection. Choose another file.";
    }
  }

  function warn(text) {
    add(output, "p", text, "warning");
  }

  function showSurvey(survey) {
    if (!survey) return add(output, "p", "No saved survey found. Choose a local CSV or JSON file.");
    const summary = add(output, "div", "", "lib-line");
    add(summary, "h3", survey.name);
    if (survey.error) return warn(survey.error);
    add(summary, "span", survey.header_version + " · " + survey.source);
    add(summary, "strong", survey.accepted + " accepted");
    add(summary, "strong", survey.rejectedCount + " rejected", survey.rejectedCount ? "warning" : "");
    if (survey.sd) {
      add(output, "p", survey.sd.storage_evidence);
    } else {
      for (const row of survey.rejected) {
        warn("Row " + row.row_number + " · " + row.reason.replaceAll("_", " "));
      }
      const more = survey.rejectedOmitted;
      if (more) warn(more + " more rejected rows. Only the first " + survey.rejected.length + " reasons are shown.");
      if (survey.acceptedOmitted) warn(survey.acceptedOmitted + " accepted rows are outside this preview.");
      if (survey.rows.length) {
        const provenance = add(output, "details");
        add(provenance, "summary", "Source rows · " + survey.rows.length + " of " + survey.accepted);
        for (const row of survey.rows) {
          add(provenance, "p", "Row " + row.row_number + " · " + row.source + " · " +
            (row.gps_status === "fix" ? "GPS fix" : "No GPS fix"));
        }
      }
    }
  }

  function render(result) {
    if (result?.kind !== "library") {
      raw.style.cssText = originalStyle;
      shown = null;
      output.replaceChildren();
      status.textContent = "Index local files again to see the selected survey.";
      return;
    }
    if (result.selection !== selection) {
      raw.textContent = "";
      return;
    }
    if (shown === result) return;
    shown = result;
    Object.assign(raw.style, {maxHeight: "144px", overflow: "auto", margin: "0"});
    raw.scrollTop = 0;
    output.replaceChildren();
    saved.replaceChildren();
    add(saved, "option", "First available survey").value = "";
    for (const item of result.files) {
      if (item.ref) add(saved, "option", item.name + " · " + item.session).value = item.ref;
    }
    saved.value = context.requests[id].source;
    status.className = result.partial ? "warning" : "";
    status.textContent = result.partial ? "Partial read · Check the diagnostics below." : "Read-only index";
    showSurvey(result.survey);
    for (const issue of result.issues) warn(issue);
    for (const [kind, count] of Object.entries(result.withheld)) warn("Withheld · " + kind + " × " + count);

    const alignment = {
      rate_mismatch: "Sample rate mismatch", missing_pair: "No annotation file",
      unknown_phone_time: "Phone time unknown", unreadable: "Could not verify the pair"
    };
    table("Recordings", ["WAV", "Sample rate", "Length", "Annotations"], result.recordings.map(r =>
      [r.name, r.sample_rate + " Hz", r.seconds + " s",
        r.alignment === "aligned" ? r.annotations + " aligned" : alignment[r.alignment]]));
    table("Drive sessions", ["Session", "Origin", "State", "Evidence"], result.sessions.map(s =>
      [s.name || s.id, s.origin, s.state === "incomplete" ? "Interrupted · State unknown" : s.state,
        [s.id, s.counts?.dropped == null ? "Loss unknown" : s.counts.dropped + " dropped",
          ...(s.warnings || [])].join(" · ")]));
    table("Saved files", ["Name", "Session", "Bytes", "Provenance"], result.files.map(f =>
      [f.name, f.session, f.bytes, [f.origin || f.state, f.kind,
        f.rows_bad ? f.rows_bad + " rejected on import" : "", ...(f.notes || [])].filter(Boolean).join(" · ")]));
    const logs = result.logs;
    if (!logs) return;
    if (logs.elsewhere) warn("The current log is written elsewhere.");
    if (logs.full) warn(logs.message);
    if (logs.not_written) warn("Log entries not written · " + logs.not_written);
    table("Application logs", ["Name", "Bytes", "Last written", "Status"], logs.files.map(log =>
      [log.name, log.size, new Date(log.written * 1000).toISOString(), log.current ? "Current" : "Saved"]));
  }

  function received(event) {
    render(event.detail);
  }

  function update(next) {
    context = next;
    panel.dataset.theme = panel.closest("#workspace")?.dataset.theme || "dark";
    saved.replaceChildren();
    add(saved, "option", "First available survey").value = "";
    selectSaved();
  }

  host.addEventListener("result", received);
  saved.onchange = selectSaved;
  file.onchange = chooseFile;
  open.onclick = async () => {
    const request = context.requests[id];
    status.textContent = "Reading local files…";
    const result = await context.invoke(id, request);
    if (request.selection !== selection) return;
    if (result) render(result);
    else status.textContent = "Cannot refresh the index. Check access or reopen Library.";
  };
  update(context);
  return {
    update,
    unmount() {
      host.removeEventListener("result", received);
      open.onclick = saved.onchange = file.onchange = null;
      reset();
      panel.remove();
    }
  };
});
