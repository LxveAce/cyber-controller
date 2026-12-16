"use strict";

WorkspaceRoutes.registerExtension("scanner-nodes", "wire-coverage", (root, initial) => {
  const id = "scanners.coverage";
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  let context = initial;

  function add(parent, tag, text = "", className = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "scanner-nodes sn-section";
  const raw = host.querySelector(".work-results pre");
  const previous = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
  raw.style.overflow = "auto";

  add(root, "p", "Leave the fields blank to read the hub registry without starting a scan. " +
    "For a comparison, enter up to 128 lines per field. Use seconds from the same start time.",
    "sn-line");
  const form = add(root, "div", "", "sn-line");
  form.style.alignItems = "stretch";
  const fields = {};
  for (const [key, title, columns] of [
    ["assignments", "Assignments", "ID  role  channel  start  end"],
    ["observations", "Observations", "ID  channel  start  end  [reset]"],
    ["downtime", "Reader downtime", "ID  start  end"]
  ]) {
    const label = add(form, "label");
    label.style.flex = "1 1 var(--ws-pane-min)";
    label.style.display = "grid";
    add(label, "strong", title);
    const hint = add(label, "span", columns, "ws-secondary ws-data");
    hint.id = "coverage-" + key;
    const field = fields[key] = add(label, "textarea", "", "ws-data");
    field.rows = 3;
    field.spellcheck = false;
    field.setAttribute("aria-label", title);
    field.setAttribute("aria-describedby", hint.id);
  }
  const bar = add(root, "div", "", "sn-line");
  const button = add(bar, "button", "Compare coverage");
  const status = add(bar, "span", "", "ws-secondary");
  status.setAttribute("role", "status");
  const results = add(root, "div");

  function table(title, columns, numeric) {
    const scroll = add(results, "div");
    scroll.style.overflow = "auto";
    const grid = add(scroll, "table");
    grid.style.width = "100%";
    grid.style.borderCollapse = "collapse";
    grid.style.textAlign = "left";
    grid.setAttribute("aria-label", title);
    const header = grid.createTHead().insertRow();
    columns.forEach((column, index) => {
      add(header, "th", column, numeric.includes(index) ? "ws-number" : "").scope = "col";
    });
    return grid.createTBody();
  }

  function cell(row, value, style = "") {
    add(row, "td", value ?? "Unknown", style);
  }

  function render({detail: report}) {
    if (!Array.isArray(report?.slices) || button.disabled) return;
    const {receivers, missing, slices, withheld} = report;
    results.replaceChildren();
    const covered = slices.filter(row => row.state === "covered").length;
    const summary = !slices.length ? "No assigned intervals" :
      !covered ? "Coverage unknown" : covered === slices.length ? "Covered" : "Partial coverage";
    status.textContent = summary + " · " + receivers.length + " in registry · " +
      missing.length + " missing · " + withheld +
      (withheld === 1 ? " observation withheld" : " observations withheld");
    if (slices.length) {
      const reasons = {observed: "Observed", unobserved: "Unobserved",
        receiver_down: "Reader down", clock_reset: "Clock reset"};
      const intervals = table("Coverage intervals",
        ["Role", "Channel", "Start (s)", "End (s)", "Assigned", "Observed", "Coverage", "Evidence"],
        [1, 2, 3]);
      for (const slice of slices) {
        const row = intervals.insertRow();
        cell(row, slice.role);
        for (const value of [slice.channel, slice.start_s, slice.end_s]) {
          cell(row, value, "ws-number ws-data");
        }
        cell(row, slice.assigned_sensors.join(", "), "ws-data");
        cell(row, slice.observed_sensors.join(", ") || "None", "ws-data");
        const known = slice.state === "covered";
        cell(row, known ? "Covered" : "Unknown", known ? "ws-valid" : "ws-warning");
        cell(row, reasons[slice.reason]);
      }
    }
    add(results, "h2", "Hub registry");
    if (!receivers.length) add(results, "p", "No receivers in the registry.", "sn-line");
    if (missing.length) {
      add(results, "p", "Missing from registry", "sn-line ws-warning");
      add(results, "p", missing.join(", ") + " · Observations from these IDs are excluded.",
        "sn-line");
    }
    if (!receivers.length) return;
    const boards = table("Registry snapshot",
      ["Receiver ID", "Role", "Current link", "Board drops", "Sequence loss", "Hub drops"],
      [3, 4, 5]);
    for (const receiver of receivers) {
      const row = boards.insertRow();
      cell(row, receiver.id, "ws-data");
      cell(row, receiver.role);
      cell(row, receiver.link_state);
      for (const key of ["board_dropped", "seq_lost", "hub_dropped"]) {
        cell(row, receiver[key], "ws-number ws-data");
      }
    }
    add(results, "p", "Link state and loss counts describe the latest reports. " +
      "Only the entered intervals establish past downtime.", "sn-line ws-status");
  }

  function draft() {
    context.requests[id] = Object.fromEntries(
      Object.entries(fields).map(([key, field]) => [key, field.value]));
    if (results.childElementCount) {
      results.replaceChildren();
      if (context.document.result?.slices) raw.textContent = "";
    }
  }

  function update(next) {
    context = next;
    root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    const reason = context.registry.reason(id, context);
    button.disabled = Boolean(reason);
    for (const field of Object.values(fields)) field.disabled = button.disabled;
    status.textContent = reason || "Use 12-digit hexadecimal IDs. Add reset after a clock reset.";
    draft();
  }

  form.addEventListener("input", () => {
    context.emit("cancelConfirmation");
    draft();
    status.textContent = "Separate values with spaces. Add reset if the clock reset during an observation.";
  }, options);
  button.addEventListener("click", async () => {
    await context.invoke(id, context.requests[id]);
  }, options);
  host.addEventListener("result", render, options);
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[id];
      Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
