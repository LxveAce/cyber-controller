(function () {
  "use strict";

  const flock = document.getElementById("subpanel-map-flock");
  if (flock) cameraFiles(flock);

  const card = document.getElementById("survey-import");
  if (!card) return;
  const path = document.getElementById("survey-path");
  const status = document.getElementById("survey-result");
  const formats = {
    wigle: "WiGLE CSV",
    div_native: "ESP32-DIV CSV",
    netxml: "Kismet NetXML",
    kismet: "Kismet database"
  };

  function describe(result) {
    const lines = [];
    if (result.format) lines.push(formats[result.format] + ".");
    if (result.ok) {
      lines.push(result.count + (result.count === 1 ? " unique point." : " unique points."));
    } else {
      lines.push(result.message || "Could not open the log.");
    }
    if (result.ok || result.rejected) {
      const count = result.rejected || 0;
      lines.push(count + (count === 1 ? " rejected row." : " rejected rows."));
    }
    if (result.skipped_oversize) {
      lines.push("Of those, " + result.skipped_oversize + " exceeded 64 KiB.");
    }
    if (result.rejected_rows?.length) {
      const rows = result.rejected_rows;
      const label = result.rejected > rows.length ? "First " + rows.length + " rejected" : "Rejected";
      const unit = result.format === "kismet" ? "Wi-Fi record" :
        result.format === "netxml" ? "network" : "data row";
      lines.push(label + " " + unit + (rows.length === 1 ? " " : "s ") + rows.join(", ") + ".");
    }
    return lines.join(" ");
  }

  function add(parent, tag, text = "", cls = "") {
    const element = document.createElement(tag);
    element.textContent = text;
    if (cls) element.className = cls;
    return parent.appendChild(element);
  }

  function button(parent, label, run) {
    const control = add(parent, "button", label);
    control.type = "button";
    control.addEventListener("click", run);
    return control;
  }

  async function postFile(url, fields) {
    const response = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN },
      body: JSON.stringify(fields)
    });
    return response.json();
  }

  function cameraFiles(parent) {
    const panel = add(parent, "fieldset", "", "field-card");
    add(panel, "legend", "Local camera files");
    add(panel, "p", "Review a GeoJSON file on this computer (16 MiB, up to 5,000 features). " +
      "File records are unverified. Community entries stay separate from device observations.", "field-note");
    const actions = add(panel, "div", "", "field-actions");
    button(actions, "Inspect data folder", inspect);
    const input = add(add(actions, "label", "Full local path "), "input");
    input.autocomplete = "off";
    input.spellcheck = false;
    button(actions, "Review GeoJSON", review);
    const listing = add(panel, "div");
    const message = add(panel, "p");
    message.setAttribute("role", "status");
    const preview = add(panel, "div");
    input.addEventListener("input", clearReview);

    function clearReview() {
      preview.textContent = message.textContent = "";
    }

    async function requestCamera(fields, pending, output = message) {
      if (panel.disabled) return;
      panel.disabled = true;
      output.textContent = pending;
      try {
        const result = await postFile("/api/maps/camera-file", fields);
        if (fields.path && fields.path !== input.value) return;
        output.textContent = result.ok ? "" : result.message || "Could not complete the request.";
        if (result.ok) return result;
      } catch {
        output.textContent = "Could not read the result. Refresh the workspace and try again.";
      } finally {
        panel.disabled = false;
      }
    }

    async function inspect() {
      listing.textContent = "";
      const result = await requestCamera({ action: "folder" }, "Checking data folder…");
      if (!result) return;
      add(listing, "p", result.folder);
      if (!result.files.length) add(listing, "p", "No GeoJSON, JSON or CSV files listed.");
      if (result.truncated) add(listing, "p", "The list is limited to 200 entries.", "field-note");
      for (const { name, size } of result.files) {
        const entry = add(listing, "div", "", "field-row");
        if (/\.(geo)?json$/i.test(name) && !/[\r\n]/.test(name)) {
          button(entry, name, () => {
            clearReview();
            input.value = result.folder + "/" + name;
            listing.textContent = "";
            input.focus();
          });
        } else {
          add(entry, "span", name);
        }
        add(entry, "span", size + " bytes", "field-state");
      }
    }

    async function review() {
      clearReview();
      listing.textContent = "";
      const file = input.value;
      if (!file.trim()) {
        message.textContent = "Enter the full path of a local camera GeoJSON file.";
        input.focus();
        return;
      }
      const result = await requestCamera({ action: "review", path: file }, "Reading GeoJSON…");
      if (!result) return;
      const { columns, rows, rejected, digest, attribution } = result;
      add(preview, "p", `Camera rows: ${rows.length} · Rejected features: ${rejected}`);
      if (attribution) add(preview, "p", attribution, "field-note");
      if (!rows.length) return;

      const table = add(add(preview, "div", "", "field-card"), "table", "", "field-table");
      const header = add(add(table, "thead"), "tr");
      for (const column of columns) add(header, "th", column);
      const body = add(table, "tbody");
      const pager = add(preview, "div", "", "field-row");
      const pageSize = 25;
      let start = 0;
      const previous = button(pager, "Previous", () => showPage(start - pageSize));
      const range = add(pager, "span");
      range.setAttribute("role", "status");
      const next = button(pager, "Next", () => showPage(start + pageSize));
      function showPage(offset) {
        start = offset;
        body.textContent = "";
        const end = Math.min(start + pageSize, rows.length);
        for (const row of rows.slice(start, end)) {
          const tr = add(body, "tr");
          for (const value of row) add(tr, "td", value);
        }
        range.textContent = `Rows ${start + 1} to ${end} of ${rows.length}`;
        previous.disabled = start === 0;
        next.disabled = end === rows.length;
      }
      showPage(0);
      add(preview, "p", "The CSV includes locations and identifiers from all pages. " +
        "It stays in the app’s folder on this computer.", "field-note");
      const feedback = add(preview, "p");
      feedback.setAttribute("role", "status");
      button(preview, "Save all rows as CSV", async () => {
        if (input.value !== file) return;
        const reply = await requestCamera({ action: "export", path: file, digest }, "Saving CSV…", feedback);
        if (reply) feedback.textContent = "Saved to " + reply.saved;
      });
    }
  }

  add(card, "h3", "WiGLE CSV summary and coverage");
  const controls = add(card, "div", "", "field-actions");
  const nodes = add(add(controls, "label", "Nodes to plan for "), "input");
  nodes.type = "number";
  nodes.min = "1";
  nodes.max = "5000";
  nodes.value = "3";
  button(controls, "Analyze WiGLE CSV", analyzeLog);
  const feedback = add(card, "p");
  feedback.setAttribute("role", "status");
  const report = add(card, "div");

  function clearResults() {
    status.textContent = feedback.textContent = report.textContent = "";
  }

  async function requestLog(url, fields, output, pending) {
    if (card.disabled) return;
    const file = path.value;
    if (!file.trim()) {
      output.textContent = "Enter the full path of a log on this computer.";
      path.focus();
      return;
    }
    card.disabled = true;
    output.textContent = pending;
    try {
      const result = await postFile(url, { path: file, ...fields });
      if (file === path.value) return result;
    } catch {
      output.textContent = "Could not read the result. Refresh the workspace and try again.";
    } finally {
      card.disabled = false;
    }
  }

  async function openLog() {
    clearResults();
    const result = await requestLog("/api/maps/import-file", {}, status, "Reading log…");
    if (result) status.textContent = describe(result);
  }

  async function analyzeLog() {
    clearResults();
    const count = Number(nodes.value);
    if (!Number.isInteger(count) || count < 1 || count > 5000) {
      feedback.textContent = "Enter a whole number of nodes from 1 to 5,000.";
      nodes.focus();
      return;
    }
    const result = await requestLog("/api/maps/convert-file", { nodes: count }, feedback, "Analyzing log…");
    if (!result || count !== Number(nodes.value)) return;
    if (!result.ok) {
      feedback.textContent = result.message || "Could not analyze the log.";
      return;
    }
    showReport(result);
  }

  function showReport({ summary: s, count, plan, digest }) {
    feedback.textContent = `Networks: ${s.networks} · With GPS: ${s.with_gps} · Mappable points: ${count}`;
    add(report, "p", `Open: ${s.open} · WPA: ${s.wpa} · WEP: ${s.wep} · ` +
      `Other or unknown: ${s.other} · 2.4 GHz: ${s.band_24ghz} · 5 GHz: ${s.band_5ghz}`);
    if (s.rssi_strongest != null) {
      add(report, "p", `Signal range: ${s.rssi_weakest} to ${s.rssi_strongest} dBm`);
    }
    if (s.top_channels.length) {
      const busiest = s.top_channels.map(([channel, total]) => `ch${channel} (${total})`);
      add(report, "p", "Busiest channels: " + busiest.join(", "));
    }
    add(report, "h4", "Channel coverage plan");
    add(report, "pre", plan);
    if (!count) {
      add(report, "p", "Export needs at least one Wi-Fi point with a valid location.", "field-note");
      return;
    }
    add(report, "p", "Exports include network names, addresses and locations. " +
      "Each copy stays in the app’s local folder.", "field-note");
    const actions = add(report, "div", "", "field-actions");
    const saved = add(report, "p");
    saved.setAttribute("role", "status");
    for (const label of ["KML", "GPX", "GeoJSON"]) {
      button(actions, "Save " + label, async () => {
        const fields = { format: label.toLowerCase(), digest };
        const reply = await requestLog("/api/maps/convert-file", fields, saved, "Saving export…");
        if (!reply) return;
        saved.textContent = reply.ok ? "Saved to " + reply.saved : reply.message || "Could not save the export.";
      });
    }
  }

  document.getElementById("survey-browse").addEventListener("click", () => {
    window.ccbridge.pick("wardrive", selected => {
      if (!selected) return;
      path.value = selected;
      clearResults();
    });
  });
  path.addEventListener("input", clearResults);
  nodes.addEventListener("input", clearResults);
  path.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) openLog();
  });
  document.getElementById("survey-open").addEventListener("click", openLog);
})();
