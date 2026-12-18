"use strict";

WorkspaceRoutes.registerExtension("evidence", "history", (root, initial) => {
  const life = new AbortController();
  let context, view, pending, download;

  function add(parent, tag, text = "", style = "") {
    const element = root.ownerDocument.createElement(tag);
    element.className = style;
    element.textContent = text;
    parent.append(element);
    return element;
  }

  function control(action, label) {
    const button = add(actions, "button", label);
    button.type = "button";
    button.addEventListener("click", () => run(action), {signal: life.signal});
    return button;
  }

  root.classList.add("evidence");
  const toolbar = add(root, "div", "", "ev-line");
  const actions = add(toolbar, "div", "", "ev-line");
  const controls = {
    refresh: control("refresh", "Refresh history"),
    newer: control("newer", "Newer alerts"),
    older: control("older", "Older alerts"),
    export: control("export", "Export redacted JSON · SHARES")
  };
  const stamp = add(toolbar, "span", "", "ws-secondary");
  const status = add(root, "output");
  status.setAttribute("role", "status");
  const body = add(root, "div");

  function sync() {
    const page = view && {page: view.page, record: view.revision};
    const requests = {
      refresh: {},
      older: view?.page < view?.pages && page,
      newer: view?.page > 1 && page,
      export: view?.retained && {record: view.revision}
    };
    for (const [action, button] of Object.entries(controls)) {
      const id = "reconHistory." + action;
      const reason = context.registry.reason(id, context);
      const data = !reason && requests[action];
      context.requests[id] = data || undefined;
      button.disabled = !data;
      button.title = reason || (data ? "" : !view?.retained ? "No retained alerts."
        : action === "older" ? "Oldest page." : "Newest page.");
      button.setAttribute("aria-disabled", String(button.disabled || Boolean(pending)));
    }
  }

  function utc(seconds) {
    return new Date(seconds * 1000).toISOString().slice(0, 19).replace("T", " ") + " UTC";
  }

  function show(data) {
    view = data;
    body.replaceChildren();
    stamp.textContent = "Local Recon snapshot · " + (data.running ? "Running" : "Stopped") +
      " · " + utc(data.as_of);
    const summary = add(body, "dl");
    function metric(label, value, warning = false) {
      const group = add(summary, "div");
      add(group, "dt", label);
      add(group, "dd", value, warning ? "ws-warning" : "");
    }
    metric("Devices", data.active + " active in the last minute");
    metric("Flagged devices", data.flagged + " total · " + data.flagged_active + " active");
    metric("Device rows retired", data.dropped);
    metric("Evidence records saved", data.logged);
    metric("Write errors", data.log_errors, data.log_errors);
    metric("Skipped for low disk space", data.low_space, data.low_space);
    if (data.errors.length) add(body, "p", data.errors.join(" "), "ev-status");
    const counts = add(body, "div", "", "ev-line");
    add(counts, "strong", data.retained + " retained of " + data.alerts + " alerts");
    add(counts, "span", "Alerts retired from history · " + data.history_dropped,
      data.history_dropped ? "ws-warning" : "");
    if (!data.retained) {
      status.textContent = "No retained alerts. Refresh after the next alert.";
      return;
    }
    status.textContent = "Page " + data.page + " of " + data.pages +
      " · Newest first · Page Down for older alerts · Page Up for newer alerts";
    const activity = add(body, "section");
    activity.setAttribute("aria-label", "Recent activity");
    for (const row of data.rows) {
      const entry = add(activity, "div", "", "ev-line");
      add(entry, "time", utc(row.time_utc), "ws-data");
      add(entry, "strong", "#" + row.number + " · " + row.category);
      add(entry, "span", row.confidence + " confidence · " + row.transport.toUpperCase(),
        "ws-secondary");
    }
    add(body, "p", "Categories are estimates. The local export includes all retained alerts " +
      "without identifiers, locations or raw evidence.", "ws-secondary");
  }

  function save(report) {
    if (download) URL.revokeObjectURL(download);
    const link = root.ownerDocument.createElement("a");
    download = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)],
      {type: "application/json"}));
    link.href = download;
    link.download = "recon-history.json";
    link.click();
    status.textContent = "Requested a redacted JSON download of " + report.rows.length + " alerts.";
  }

  root.closest?.("#document")?.addEventListener("result", ({detail}) => {
    if (pending || detail !== context.document?.result) return;
    if (detail?.kind === "reconHistory") {
      show(detail);
      sync();
    } else if (detail?.kind === "reconHistoryExport" && detail.revision === view?.revision) {
      save(detail.report);
    }
  }, {signal: life.signal});

  async function run(action) {
    if (pending || controls[action].disabled) return;
    const id = "reconHistory." + action;
    const ticket = pending = {};
    sync();
    status.textContent = action === "export" ? "Review the local export." : "Reading history…";
    try {
      const result = await context.invoke(id, context.requests[id]);
      if (pending !== ticket) return;
      if (action === "export") {
        if (result?.report) save(result.report);
        else status.textContent = "No download requested. Refresh history before retrying.";
      } else if (result) show(result);
      else status.textContent = "History unavailable. Check access and refresh history." +
        (view ? " The snapshot below may be stale." : "");
    } catch {
      if (pending === ticket) status.textContent = "Could not finish. Refresh history and retry.";
    } finally {
      if (pending === ticket) {
        pending = null;
        const focused = root.ownerDocument.activeElement === controls[action];
        sync();
        if (controls[action].disabled && focused) {
          controls[action === "older" ? "newer" : "older"].focus();
        }
      }
    }
  }

  root.addEventListener("keydown", event => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || pending) return;
    const action = event.key === "PageDown" ? "older" : event.key === "PageUp" ? "newer" : null;
    if (!action || controls[action].disabled) return;
    event.preventDefault();
    run(action);
  }, {signal: life.signal});

  function reset() {
    if (pending) context.emit?.("cancelConfirmation");
    if (context) {
      for (const action of Object.keys(controls)) context.requests["reconHistory." + action] = undefined;
    }
    pending = view = null;
    stamp.textContent = "";
    if (download) URL.revokeObjectURL(download);
    download = null;
    body.replaceChildren();
  }

  function update(snapshot) {
    reset();
    context = snapshot;
    sync();
    if (controls.refresh.disabled) status.textContent = controls.refresh.title;
    else run("refresh");
  }

  update(initial);
  return {update, unmount() {
    life.abort();
    reset();
    root.replaceChildren();
  }};
});
