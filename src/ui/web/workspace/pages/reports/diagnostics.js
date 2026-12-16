(function (root) {
  "use strict";

  const catalog = {
    pages: ["diagnostics"], contexts: ["document"], roles: ["operator", "viewer"],
    capabilities: ["fixture", "local"],
    handlers: ["diagnostics.preview", "diagnostics.save", "diagnostics.copy", "diagnostics.issue"]
  };
  const unknown = "Unknown";
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : unknown;
  const version = value => typeof value === "string" && /^\d{1,4}(\.\d{1,4}){1,2}$/.test(value)
    ? value : unknown;

  function reportText(facts) {
    const platform = ["Windows", "Linux", "macOS"].includes(facts.platform) ? facts.platform : unknown;
    return [
      "Cyber Controller diagnostics report",
      "Synthetic fixture · Offline",
      "",
      "App version       " + version(facts.version),
      "System            " + platform,
      "Python runtime    " + version(facts.python),
      "Devices           " + count(facts.devices),
      "Connected         " + count(facts.connected),
      "",
      "Redaction counts",
      "User names        " + count(facts.removed?.user),
      "Device names      " + count(facts.removed?.["device-name"]),
      "Ports             " + count(facts.removed?.port),
      "Logs and notes excluded."
    ].join("\n");
  }

  function verifyReport(fixture) {
    const report = fixture?.report;
    if (fixture?.synthetic !== true || !fixture.facts || report?.logs !== "none" ||
        typeof report.id !== "string" || !/^[a-f0-9]{32}$/.test(report.id) ||
        report.text !== reportText(fixture.facts)) return null;
    return Object.freeze({ id: report.id, text: report.text });
  }

  const fields = new Map([
    ["role", "Role"], ["main.firmware", "Main firmware"], ["radio.firmware", "Radio firmware"],
    ["main.revision", "Main revision"], ["radio.revision", "Radio revision"],
    ["main.capabilities", "Main capabilities"], ["radio.capabilities", "Radio capabilities"]
  ]);

  function describeBoard(row) {
    if (row?.state === "missing") return "Missing · No saved report";
    if (row?.state === "unresolved") return "Unresolved · Check identity and snapshot age";
    if (row?.state !== "compared" || !Array.isArray(row.differences) ||
        !Array.isArray(row.unknown_fields)) return unknown;
    const details = row.differences.map(change => {
      const label = fields.get(change?.field);
      if (!label) return unknown;
      if (!change.field.endsWith(".revision")) return label + " differs";
      return label + " differs · Expected " + version(change.expected) +
        " · Observed " + version(change.observed);
    });
    for (const key of row.unknown_fields) details.push((fields.get(key) || "Field") + " · Unknown");
    return details.length ? details.join("\n") : "No differences";
  }

  function failure(code) {
    if (code === 401) return "Sign in again to use diagnostics.";
    if (code === 403) return "Use local-only mode on this computer and reload the page.";
    if (code === 429) return "Too many requests. Wait a moment and try again.";
    return "Diagnostics failed. Try again.";
  }

  function saveResult(report, download) {
    if (download?.status === 404) return "This report has expired. Preview and review a new report.";
    if (download?.status !== 200) return failure(download?.status);
    if (download.type !== "text/plain" || report.text !== download.text) {
      return "The download did not match the preview. Nothing was saved.";
    }
    return "The simulated download matched the preview. Nothing was saved.";
  }

  function add(parent, tag, text = "", style = "") {
    const node = parent.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function showComparison(parent, comparison) {
    add(parent, "h3", "Offline comparison");
    if (!Array.isArray(comparison)) {
      add(parent, "p", "Comparison runtime unavailable. Open a fixture with saved results.", "ws-warning");
      return;
    }
    if (!comparison.length) {
      add(parent, "p", "No devices in this snapshot. Choose another fixture.", "ws-secondary");
      return;
    }
    add(parent, "p", "Expected builds against saved reports. Device names are hidden.", "ws-secondary");
    const list = add(parent, "dl");
    comparison.forEach((row, index) => {
      add(list, "dt", "Device " + (index + 1));
      const description = describeBoard(row);
      add(list, "dd", description, description === "No differences" ? "" : "ws-warning");
    });
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const page = add(host, "section", "", "ws-diagnostics");
    if (!host.closest("[data-workspace]")) page.dataset.workspace = "";
    page.setAttribute("aria-label", "Diagnostics report");
    const heading = add(page, "div", "", "diag-line");
    add(heading, "h2", "Diagnostics report");
    const source = add(heading, "strong", "", "ws-warning");
    add(page, "p", "Review app details, system information and device counts. " +
      "Redaction can miss private information, so the report excludes logs and notes.", "ws-secondary");
    const bar = add(page, "div", "", "diag-line");
    const preview = add(bar, "button");
    const status = add(bar, "span");
    status.id = "diagnostics-status";
    status.setAttribute("role", "status");
    const review = add(page, "div", "", "diag-review");
    const panes = add(review, "div", "", "diag-panes");
    const documentPane = add(panes, "div");
    add(documentPane, "h3", "Full diagnostics report");
    const text = add(documentPane, "pre");
    text.setAttribute("role", "region");
    text.setAttribute("aria-label", "Full diagnostics report");
    text.tabIndex = 0;
    const comparison = add(panes, "div");
    add(review, "p", "GitHub issues are public. The form starts blank. " +
      "This preview never opens GitHub or sends the report.", "ws-warning");
    const label = add(review, "label", "", "diag-line");
    const checked = add(label, "input");
    checked.type = "checkbox";
    checked.autocomplete = "off";
    label.append("I’ve checked this report for private information.");
    const actions = add(review, "div", "", "diag-line");
    const buttons = new Map([["diagnostics.preview", preview]]);
    for (const id of catalog.handlers.slice(1)) buttons.set(id, add(actions, "button"));
    const dialog = add(page, "dialog");
    const title = add(dialog, "div", "", "diag-line");
    const name = add(title, "h3");
    const stop = add(title, "button", "STOP ALL", "emergency");
    const scope = add(dialog, "p", "", "ws-warning");
    const effect = add(dialog, "p");
    const choices = add(dialog, "div", "", "diag-line");
    const cancel = add(choices, "button", "Cancel");
    const confirm = add(choices, "button");
    let state = context;
    let report = null;

    function close() {
      confirm.onclick = null;
      if (dialog.open) dialog.close();
    }

    function reset() {
      close();
      report = null;
      text.textContent = "";
      comparison.replaceChildren();
      checked.checked = false;
      review.hidden = actions.hidden = true;
    }

    function unavailable() {
      const { fixture, registry, capabilities, documentId, revision } = state;
      if (state.denied || fixture?.status === "denied") return failure(403);
      if (fixture?.synthetic !== true || !registry || !capabilities?.fixture) {
        return "Diagnostics runtime unavailable. Open a synthetic fixture.";
      }
      const reason = registry.reason("diagnostics.preview", state);
      if (reason) return reason;
      if (fixture.documentId !== documentId || fixture.revision !== revision ||
          fixture.status === "stale") return "This snapshot is stale. Reopen the fixture.";
      if (fixture.status === "loading") return "Preparing report…";
      if (fixture.status === "unavailable") return "Diagnostics runtime unavailable. Choose another fixture.";
      if (fixture.status === "failed") return failure(fixture.code);
      return "";
    }

    function render() {
      reset();
      const reason = unavailable();
      source.textContent = state.fixture?.synthetic === true ? "Synthetic fixture · Offline preview" : "";
      status.textContent = reason || "Preview the report before you save or copy it.";
      for (const [id, button] of buttons) {
        const command = state.registry?.commands.find(item => item.id === id);
        const blocked = reason || state.registry.reason(id, state);
        button.type = "button";
        button.dataset.command = id;
        button.textContent = command?.label || "Unavailable";
        if (command?.confirmation === "required") {
          add(button, "span", command.dangerClass.join(" · "), "ws-warning ws-status");
        }
        button.disabled = Boolean(blocked);
        button.title = blocked || "";
        button.setAttribute("aria-description", blocked || "");
      }
    }

    function showReport() {
      reset();
      const { fixture } = state;
      report = verifyReport(fixture);
      if (!report) {
        status.textContent = "The report could not be verified. Choose another fixture.";
        return;
      }
      text.textContent = report.text;
      text.scrollTop = 0;
      showComparison(comparison, fixture.comparison);
      review.hidden = false;
      status.textContent = "Read the full report before saving or copying it.";
    }

    function request(command) {
      if (command.id === "diagnostics.preview") return { logs: "none", note: "" };
      if (command.id === "diagnostics.issue") return {};
      return { id: report?.id || "" };
    }

    function invoke(event) {
      if (!page.isConnected || dialog.open || !buttons.has(event.id) || unavailable()) return;
      const { registry, fixture, revision } = state;
      let command;
      try {
        command = registry.resolve(event, state);
      } catch {
        status.textContent = "Command unavailable. Check access and preview the report again.";
        return;
      }
      if (command.id === "diagnostics.preview") {
        if (event.request.logs === "none" && event.request.note === "") showReport();
        return;
      }
      if (!report || !checked.checked || actions.hidden) {
        status.textContent = "Preview the report and check it for private information first.";
        return;
      }
      const issue = command.id === "diagnostics.issue";
      if (!issue && event.request.id !== report.id) return;
      if (command.id === "diagnostics.copy") {
        status.textContent = fixture.clipboard === true
          ? "Copy preview only. Clipboard unchanged."
          : "Clipboard unavailable. Select the report text and copy it manually.";
        return;
      }
      name.textContent = command.label;
      dialog.setAttribute("aria-label", command.label);
      scope.textContent = command.dangerClass.join(" · ") + " · Synthetic report · Revision " + revision;
      effect.textContent = issue
        ? "The blank GitHub issue form is public. This preview opens no page and sends no report."
        : "Compare the simulated download with this report. This preview writes no file.";
      confirm.textContent = command.label;
      confirm.onclick = () => {
        close();
        if (!checked.checked || !report || state.revision !== revision || unavailable()) return;
        if (issue) {
          status.textContent = "Blank form preview only. Nothing was opened or sent.";
        } else {
          status.textContent = saveResult(report, fixture.download);
          if (fixture.download?.status === 404) {
            reset();
            preview.focus();
          }
        }
      };
      dialog.showModal();
      cancel.focus();
    }

    for (const [id, button] of buttons) {
      button.onclick = () => invoke({ id, registryRevision: state.registry.revision,
        documentId: state.documentId, revision: state.revision, request: request({ id }) });
    }
    checked.onchange = () => {
      close();
      actions.hidden = !report || !checked.checked;
      status.textContent = actions.hidden ? "Check the report for private information." :
        "Reviewed · Actions are simulated. Nothing leaves this page.";
    };
    cancel.onclick = close;
    dialog.oncancel = close;
    stop.onclick = () => {
      close();
      doc.getElementById("stop-all").click();
    };
    doc.addEventListener("cancelConfirmation", close);
    render();
    return {
      request, invoke,
      update(next) {
        if (!page.isConnected || next.documentId !== state.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= state.revision) return;
        state = { ...state, ...next, fixture: next.fixture };
        render();
      },
      destroy() {
        doc.removeEventListener("cancelConfirmation", close);
        reset();
        page.remove();
      }
    };
  }

  const api = { version: 1, catalog, mount, reportText, verifyReport, describeBoard, saveResult };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCDiagnostics = api;
})(globalThis);
