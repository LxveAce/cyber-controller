"use strict";

WorkspaceRoutes.registerExtension("drive-report", "wire-survey-files", (root, context) => {
  const id = "drive-report.importSurvey";
  const life = new AbortController();
  const { signal } = life;
  const host = root.closest("#document");

  function add(parent, tag, text) {
    const node = root.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "survey-files";
  add(root, "style", `
    .survey-files { display: grid; gap: 8px; font-size: 13px; }
    .survey-files .fields, .survey-files label {
      display: flex; flex-wrap: wrap; align-items: center; gap: 8px; min-width: 0;
    }
    .survey-files .fields { gap: 12px; min-height: 36px; }
    .survey-files input { min-width: 0; max-width: 100%; font: inherit; }
    .survey-files input::file-selector-button {
      background: var(--chrome); color: var(--text); font: inherit; padding: 0 8px;
      border: 1px solid var(--secondary); border-radius: 3px; min-height: var(--control);
    }
    .survey-files .note { color: var(--secondary); }
    .survey-files [role=status] { color: var(--warning); }
    .survey-files [role=status]:empty { display: none; }
    .survey-files [role=region] { display: grid; gap: 8px; }
    .survey-files h3 { padding: 4px 8px; background: var(--header); font-size: 13px; }
    .survey-files dl { display: flex; flex-wrap: wrap; margin: 0; gap: 8px 20px; }
    .survey-files dl div { display: flex; gap: 8px; }
    .survey-files dd { margin: 0; font-weight: 600; text-align: right; }
  `);
  const fields = add(root, "div");
  fields.className = "fields";
  const format = add(add(fields, "label", "Report format"), "select");
  for (const name of ["StackChan", "Flock Noir"]) add(format, "option", name);
  const file = add(add(fields, "label", "Survey file"), "input");
  file.type = "file";
  file.accept = ".csv,text/csv";
  const button = add(fields, "button", "Import board report");
  button.type = "button";
  add(root, "p", "Read-only preview of UTF-8 CSV files up to 48,000 bytes. " +
    "StackChan supports WiGLE 1.4 and 1.6. Flock Noir requires its WiGLE 1.4 header.").className = "note";
  add(root, "p", "KALCARD exports and optical event logs are unsupported. " +
    "The KALCARD board name alone cannot identify the log writer.").className = "note";
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const summary = add(root, "div");
  summary.setAttribute("role", "region");
  summary.setAttribute("aria-label", "Saved observations");
  summary.setAttribute("aria-live", "polite");

  function clear() {
    summary.hidden = true;
    summary.replaceChildren();
  }

  function previous() {
    return context.document.result?.survey ? "Raw still shows the previous report." : "";
  }

  function show({ detail }) {
    const { survey, format: source } = detail || {};
    if (!survey || source !== format.value || !context.requests[id]) return;
    clear();
    status.textContent = "";
    add(summary, "h3", "Selected format · " + source + " · WiGLE " + survey.version);
    const counts = add(summary, "dl");
    for (const [name, count] of [
      ["Saved rows", survey.wifi_rows + survey.ble_rows],
      ["Wi-Fi", survey.wifi_rows], ["BLE", survey.ble_rows], ["Missing fixes", survey.missing_fixes]
    ]) {
      const pair = add(counts, "div");
      add(pair, "dt", name);
      add(pair, "dd", count);
    }
    if (source === "StackChan") {
      const claims = ["model", "board", "release"].map(key =>
        key + " " + (survey["file_" + key] || "unknown"));
      add(summary, "p", "Unverified file header · " + claims.join(" · "));
      add(summary, "p", "Missing fixes include blank or invalid coordinates and zero pairs. " +
        "The number of observations skipped before saving is unknown.");
    } else {
      add(summary, "p", "The experimental Flock Noir recorder skips observations without a fix. " +
        "Missing fixes here count only saved rows with unusable position data.");
    }
    add(summary, "p", "Counts include repeats. The selected format and file header cannot verify " +
      "the device or its health. Individual observations stay out of the preview.").className = "note";
    summary.hidden = false;
  }

  async function select() {
    context.emit("cancelConfirmation");
    clear();
    delete context.requests[id];
    button.disabled = true;
    const selected = file.files[0];
    if (!selected) {
      status.textContent = "Choose a survey file.";
      return;
    }
    if (selected.size > 48000) {
      status.textContent = "Choose a file of at most 48,000 bytes. The file was not read.";
      return;
    }
    status.textContent = "Reading file…";
    try {
      const bytes = new Uint8Array(await selected.arrayBuffer());
      if (signal.aborted || selected !== file.files[0]) return;
      const content = btoa(String.fromCharCode(...bytes));
      context.requests[id] = { format: format.value, content };
      status.textContent = previous();
      button.disabled = false;
    } catch {
      if (!signal.aborted && selected === file.files[0]) {
        status.textContent = "Could not read the file. Select it again.";
      }
    }
  }

  function update(next) {
    context = next;
    clear();
    file.value = "";
    delete context.requests[id];
    const reason = context.registry.reason(id, context);
    file.disabled = format.disabled = Boolean(reason);
    button.disabled = true;
    status.textContent = reason || ("Choose a survey file. " + previous()).trim();
  }

  file.addEventListener("change", select, { signal });
  format.addEventListener("change", () => {
    context.emit("cancelConfirmation");
    clear();
    const request = context.requests[id];
    if (request) {
      context.requests[id] = { ...request, format: format.value };
      status.textContent = previous();
    }
  }, { signal });
  button.addEventListener("click", async () => {
    const request = context.requests[id];
    await context.invoke(id, request);
  }, { signal });
  host.addEventListener("result", show, { signal });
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
