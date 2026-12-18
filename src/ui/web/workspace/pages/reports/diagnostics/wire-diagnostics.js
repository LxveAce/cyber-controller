"use strict";

WorkspaceRoutes.registerExtension("diagnostics", "wire-diagnostics", (root, context) => {
  const id = "diagnostics.summary";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const life = new AbortController();
  const {signal} = life;
  let displayed;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "ws-diagnostics";
  add(root, "div", "Leave both lists empty for a report without a comparison. " +
    "Logs and notes are excluded. No boards are contacted.");
  const inputs = add(root, "div", "", "diag-panes");

  function list(title, fields) {
    const label = add(inputs, "label");
    Object.assign(label.style, {display: "grid", gap: "var(--ws-gap-xs)"});
    add(label, "strong", title);
    add(label, "span", fields, "ws-secondary");
    const box = add(label, "textarea");
    box.setAttribute("aria-label", title);
    box.rows = 3;
    box.spellcheck = false;
    box.autocomplete = "off";
    Object.assign(box.style, {fontFamily: "var(--ws-font-data)", resize: "vertical",
      lineHeight: "var(--ws-raw-line)"});
    box.addEventListener("input", edit, {signal});
    return box;
  }

  const columns = "Alias · Role · Main version · Radio version";
  const expected = list("Expected builds", columns);
  const observed = list("Observed builds", columns + " · Time · Identity");
  add(root, "div", "Use one board per line and spaces between fields. Use a short alias in both " +
    "lists and a dash for an unknown value. Expected roles are required.", "ws-secondary");
  add(root, "div", "Use ISO time with a zone (YYYY-MM-DDThh:mmZ). Enter “verified” only if " +
    "you checked the board identity. Otherwise enter “unverified”. " +
    "Reports older than 24 hours are unresolved.", "ws-secondary");
  const bar = add(root, "div", "", "diag-line");
  const button = add(bar, "button");
  button.type = "button";
  const status = add(bar, "span");
  status.setAttribute("role", "status");
  const output = add(root, "div", "", "diag-panes");

  function clear() {
    if (displayed && context.document.result === displayed) raw.textContent = "";
    displayed = null;
    output.replaceChildren();
  }

  function draft() {
    context.requests[id] = {expected: expected.value, observed: observed.value};
  }

  function edit() {
    context.emit("cancelConfirmation");
    clear();
    draft();
    status.textContent = "Preview again to compare these lists.";
  }

  function pane(title) {
    const section = add(output, "div");
    section.setAttribute("role", "region");
    section.setAttribute("aria-label", title);
    add(section, "h3", title);
    return section;
  }

  function describe(board) {
    if (board.state === "missing") return "Missing · No observation supplied";
    if (board.state === "unresolved") return "Unresolved · Check identity, time and duplicate reports";
    const fields = {"main.revision": "Main revision", "radio.revision": "Radio revision", role: "Role"};
    const lines = board.differences.map(change => fields[change.field] + " differs · " +
      (change.expected === "[withheld]" ? "Values withheld" :
        "Expected " + change.expected + " · Observed " + change.observed));
    for (const name of board.unknown_fields) lines.push(fields[name] + " · Unknown");
    return lines.join("\n") || "No differences";
  }

  function show({detail}) {
    clear();
    if (!detail?.report || !detail.fleet) return;
    displayed = detail;
    const report = pane("Local report");
    add(report, "pre", detail.report.text);
    const fleet = pane("Fleet comparison");
    const rows = detail.fleet.boards;
    status.textContent = "Report ready · " + detail.report.size + " bytes";
    if (!rows.length) {
      add(fleet, "p", "Enter expected builds to compare reports.");
      return;
    }
    add(fleet, "p", "Boards follow the expected list. A dash skips that expected version. " +
      "The report hides aliases and roles and shows only dotted numeric versions.", "ws-secondary");
    const summary = add(fleet, "dl");
    rows.forEach((board, index) => {
      add(summary, "dt", "Board " + (index + 1));
      const text = describe(board);
      const warning = board.state !== "compared" || board.differences.length || board.unknown_fields.length;
      add(summary, "dd", text, warning ? "ws-warning" : "");
    });
  }

  function update(next) {
    clear();
    delete context.requests[id];
    context = next;
    root.dataset.theme = doc.body.dataset.theme || "dark";
    root.dataset.density = doc.body.dataset.density || "default";
    const reason = context.registry.reason(id, context) || (!context.connected && "Reconnect first.");
    button.textContent = context.registry.commands.find(item => item.id === id)?.label ||
      "Preview local report";
    button.disabled = expected.disabled = observed.disabled = Boolean(reason);
    status.textContent = reason || "";
    if (!reason) draft();
  }

  button.addEventListener("click", async () => {
    const request = context.requests[id];
    if (!request || button.disabled) return;
    clear();
    button.disabled = true;
    status.textContent = "Preparing report…";
    const active = context;
    try {
      const result = await context.invoke(id, request);
      if (!signal.aborted && !result && request === context.requests[id]) {
        status.textContent = "Report unavailable. Check the command message.";
      }
    } finally {
      if (!signal.aborted && active === context) button.disabled = false;
    }
  }, {signal});
  host.addEventListener("result", show, {signal});
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      clear();
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
