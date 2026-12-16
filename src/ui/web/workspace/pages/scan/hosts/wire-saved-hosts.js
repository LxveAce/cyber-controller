"use strict";

WorkspaceRoutes.registerExtension("hosts", "wire-saved-hosts", (root, context) => {
  const id = "hosts.saved";
  const command = context.registry?.commands.find(item => item.id === id);
  if (!command) return {update() {}, unmount() {}};

  function add(parent, tag, text, style) {
    const node = root.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  function table(parent, title, labels, rows) {
    const box = add(parent, "div", null, "table-scroll");
    const grid = add(box, "table");
    add(grid, "caption", title);
    const head = add(add(grid, "thead"), "tr");
    for (const label of labels) add(head, "th", label).scope = "col";
    const body = add(grid, "tbody");
    for (const row of rows) {
      const line = add(body, "tr");
      for (const value of row) add(line, "td", value ?? "Unknown");
    }
    if (!rows.length) add(add(body, "tr"), "td", "No records").colSpan = labels.length;
  }

  const host = root.closest("#document");
  const generic = host?.querySelector(".work-results pre");
  const panel = add(root, "div", null, "hosts-page");
  panel.dataset.workspace = "";
  const nav = add(panel, "div", null, "hosts-nav");
  add(nav, "strong", "Read only");
  const label = add(nav, "label", "Saved run");
  const select = add(label, "select");
  select.setAttribute("aria-label", "Saved run");
  const open = add(nav, "button", command.label);
  const status = add(panel, "div", null, "hosts-notice");
  status.setAttribute("role", "status");
  const body = add(panel, "div");
  let shown;

  function selection() {
    context.requests[id] = {runId: select.value};
    status.classList.remove("ws-warning");
    body.replaceChildren();
    shown = null;
    status.textContent = "Open the selected run to see its stored output.";
  }

  function render(result) {
    if (generic) generic.hidden = result?.kind === "saved-hosts";
    if (result?.kind !== "saved-hosts" || shown === result) return;
    if (select.value !== result.selection) return;
    shown = result;
    body.replaceChildren();
    select.replaceChildren();
    add(select, "option", "Latest saved run").value = "";
    for (const run of result.runs) {
      add(select, "option", run.id + " · " + run.state).value = run.id;
    }
    const run = result.run;
    if (!run) {
      status.textContent = "No saved runs. Open the inventory again after a run is saved.";
      return;
    }
    select.value = run.id;
    context.requests[id] = {runId: run.id};
    const state = run.state === "interrupted" ? "Interrupted. State unknown." : run.state;
    status.textContent = [run.id, run.engine, state].join(" · ");
    status.classList.toggle("ws-warning", run.state !== "done");

    const layout = add(body, "div", null, "hosts-layout");
    const index = add(layout, "div", null, "hosts-index");
    const output = add(layout, "div", null, "hosts-results");
    add(output, "h3", "Raw output");
    const raw = add(output, "pre", result.raw.text, "hosts-saved ws-raw");
    raw.setAttribute("aria-label", "Raw output");
    raw.tabIndex = 0;
    raw.style.maxBlockSize = "var(--ws-pane-min)";
    if (!result.raw.text) add(output, "p", "No stored output is available.");
    add(output, "div", result.raw.next + " stored bytes", "hosts-notice ws-secondary");
    const warning = text => add(output, "div", text, "hosts-notice ws-warning");
    for (const [kind, count] of Object.entries(result.raw.withheld)) {
      warning("Withheld · " + kind + " × " + count);
    }
    if (result.sightingsLost) warning("Sightings not kept · " + result.sightingsLost);
    if (result.sightingsUnreadable) warning("Saved sightings could not be read.");
    if (result.unreadable.length) warning("Unreadable runs · " + result.unreadable.join(", "));
    for (const note of result.warnings || []) warning(note);
    if (result.notice) warning(result.notice);

    add(index, "h3", "Saved hosts · " + result.inventory.length);
    for (const item of result.inventory) {
      const line = add(index, "details", null, "hosts-saved");
      add(line, "summary", item.key + " · " + item.scans.length +
        (item.scans.length === 1 ? " run" : " runs"));
      for (const key of item.scans) add(line, "button", key).value = key;
    }
    if (!result.hosts) return;
    add(index, "h3", "Open services · " + result.serviceCount);
    const ports = [];
    for (const item of result.hosts) {
      for (const port of item.ports) {
        const where = port.protocol + "/" + port.number;
        ports.push([item.key, where, port.state, port.service || null, port.version || null]);
        if (port.state === "open") {
          add(index, "p", [item.key, where, port.service].join(" · "), "ws-data");
        }
      }
    }
    table(output, "Hosts", ["Host", "Evidence", "Origin", "Notes"],
      result.hosts.map(item => [item.key, item.outcome, item.origin, item.uncertainty.join(" · ")]));
    table(output, "Services", ["Host", "Port", "State", "Service", "Version"], ports);
    if (result.baseline) {
      table(output, "Changes since " + result.baseline,
        ["Host", "Port", "Previous", "Finding", "Evidence"],
        result.findings.map((item, i) => [item.host, item.protocol + "/" + item.port,
          result.report.services[i].service, item.status, item.detail]));
      if (result.skipped) warning("Services that could not be compared · " + result.skipped);
    } else if (!result.notice) {
      add(output, "p", "No earlier completed run with the same engine and targets.");
    }
    const clock = result.timeline;
    table(output, "Timeline", ["Started", "Finished", "Elapsed"],
      [[clock.start, clock.finish, clock.elapsed == null ? null : clock.elapsed + " s"]]);
    if (clock.resets) warning("The recorded clock moved backwards.");
  }

  const received = event => render(event.detail);
  host?.addEventListener("result", received);
  select.onchange = selection;
  body.onclick = event => {
    const link = event.target.closest(".hosts-index button");
    if (!link) return;
    select.value = link.value;
    selection();
    open.focus();
    open.click();
  };
  open.onclick = async () => {
    const current = context;
    const request = current.requests[id];
    status.textContent = "Reading saved inventory…";
    const result = await context.invoke(id, request);
    if (context !== current || current.requests[id] !== request) return;
    if (result) render(result);
    else status.textContent = "Could not refresh. Check access and open the inventory again.";
  };

  function update(next) {
    context = next;
    select.replaceChildren();
    add(select, "option", "Latest saved run").value = "";
    selection();
    const reason = context.registry.reason(id, context);
    open.disabled = !!reason;
    status.textContent = reason || "Open the inventory to see saved hosts and services.";
    const workspace = panel.closest("#workspace");
    panel.dataset.theme = workspace?.dataset.theme || "dark";
    panel.dataset.density = workspace?.dataset.density || "";
  }

  update(context);
  return {
    update,
    unmount() {
      host?.removeEventListener("result", received);
      open.onclick = select.onchange = body.onclick = null;
      delete context.requests[id];
      context = null;
      if (generic?.hidden) {
        generic.textContent = "";
        generic.hidden = false;
      }
      panel.remove();
    }
  };
});
