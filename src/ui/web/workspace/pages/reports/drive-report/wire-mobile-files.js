"use strict";

WorkspaceRoutes.registerExtension("drive-report", "wire-mobile-files", (root, context) => {
  const id = "drive-report.readMobile";
  const life = new AbortController();
  const { signal } = life;

  function add(parent, tag, text) {
    const node = root.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "mobile-survey";
  add(root, "style", `
    .mobile-survey, .mobile-survey [role=region] { display: grid; gap: 8px; font-size: 13px; }
    .mobile-survey .fields, .mobile-survey label, .mobile-survey dl, .mobile-survey dl div {
      display: flex; flex-wrap: wrap; gap: 8px; align-items: center; min-width: 0;
    }
    .mobile-survey .fields { min-height: 36px; gap: 12px; }
    .mobile-survey input { min-width: 0; max-width: 100%; font: inherit; }
    .mobile-survey input::file-selector-button {
      min-height: var(--control); background: var(--chrome); color: var(--text); font: inherit;
      padding: 0 8px; border: 1px solid var(--secondary); border-radius: 3px; cursor: pointer;
    }
    .mobile-survey .note { color: var(--secondary); }
    .mobile-survey [role=status], .mobile-survey .warning { color: var(--warning); }
    .mobile-survey [role=status]:empty { display: none; }
    .mobile-survey dl { margin: 0; gap: 8px 20px; border-block: 1px solid var(--divider); padding: 8px 0; }
    .mobile-survey dd { margin: 0; font-weight: 600; text-align: right; }
  `);
  const fields = add(root, "div");
  fields.className = "fields";
  const format = add(add(fields, "label", "Survey format"), "select");
  for (const name of ["MakerPhone 2 CSV", "UNO Q CSV", "UNO Q JSON"]) add(format, "option", name);
  const file = add(add(fields, "label", "Mobile survey file"), "input");
  file.type = "file";
  file.accept = ".csv,.json,text/csv,application/json";
  const read = add(fields, "button", "Read mobile survey");
  read.type = "button";
  add(root, "p", "Choose one UTF-8 export up to 48,000 bytes. Drive reads it locally. " +
    "The report omits names, addresses and coordinates.").className = "note";
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const report = add(root, "div");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Mobile survey coverage");
  report.setAttribute("aria-live", "polite");

  function clear() {
    report.replaceChildren();
    report.hidden = true;
    status.textContent = context.document.result?.mobileSurvey ? "Raw still shows the previous survey." : "";
  }

  function show({ detail }) {
    const data = detail?.mobileSurvey;
    if (!data && context.document.result === detail) return clear();
    if (!data || detail.format !== context.requests[id]?.format) return;
    report.replaceChildren();
    status.textContent = "";
    const counts = add(report, "dl");
    function count(label, value, warn = false) {
      const item = add(counts, "div");
      if (warn && value) item.className = "warning";
      add(item, "dt", label);
      add(item, "dd", value);
    }
    count("Accepted rows", data.accepted);
    count("Wi-Fi", data.wifi);
    count("BLE", data.ble);
    if (data.rejected != null) count("Rejected rows", data.rejected, true);
    if (data.missing_positions == null) {
      count("Missing uptime", data.missing_uptime, true);
      count("Uptime decreases", data.uptime_decreases, true);
      const precision = data.precision_ms == null ? "" : " · " + data.precision_ms + " ms precision";
      add(report, "p", "Clock · " + data.clock_basis + precision + " · Position unavailable in this format");
      add(report, "p", data.time_uncertainty.join(" ")).className = "note";
    } else {
      count("Missing positions", data.missing_positions, true);
      if (data.earliest) {
        const range = data.earliest === data.latest ? data.earliest : data.earliest + " to " + data.latest;
        add(report, "p", data.clock_basis + " · " + range);
        add(report, "p", "Storage times may differ from observation times. " +
          "Clock accuracy and position accuracy are unknown.").className = "note";
      } else {
        add(report, "p", "No accepted observations. Time and position are unknown.").className = "warning";
      }
    }
    report.hidden = false;
  }

  async function select() {
    context.emit("cancelConfirmation");
    clear();
    read.disabled = true;
    delete context.requests[id];
    const selected = file.files[0];
    if (!selected) return;
    if (selected.size > 48000) {
      status.textContent = "Choose a file of at most 48,000 bytes. Drive did not read this file.";
      return;
    }
    try {
      const bytes = new Uint8Array(await selected.arrayBuffer());
      if (signal.aborted || file.files[0] !== selected) return;
      context.requests[id] = { format: format.value, content: btoa(String.fromCharCode(...bytes)) };
      read.disabled = false;
    } catch {
      if (!signal.aborted && file.files[0] === selected) {
        status.textContent = "Could not read this file. Select it again.";
      }
    }
  }

  function update(next) {
    context = next;
    file.value = "";
    delete context.requests[id];
    clear();
    const reason = context.registry.reason(id, context);
    file.disabled = format.disabled = Boolean(reason);
    read.disabled = true;
    if (reason) status.textContent = reason;
  }

  format.addEventListener("change", () => {
    context.emit("cancelConfirmation");
    if (context.requests[id]) {
      clear();
      context.requests[id] = { ...context.requests[id], format: format.value };
    }
  }, { signal });
  file.addEventListener("change", select, { signal });
  read.addEventListener("click", async () => {
    const request = context.requests[id];
    if (request) await context.invoke(id, request);
  }, { signal });
  root.closest("#document").addEventListener("result", show, { signal });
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
