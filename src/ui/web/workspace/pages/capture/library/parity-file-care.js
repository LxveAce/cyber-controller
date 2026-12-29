"use strict";

WorkspaceRoutes.registerExtension("library", "parity-file-care", (root, context) => {
  const list = "library.careList";
  const preview = "library.carePreview";
  const host = root.closest("#document");
  const commands = new Map(context.registry.commands.map(item => [item.id, item]));
  if (!host || !commands.has(list)) return {update() {}, unmount() {}};

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "capture-library");
  panel.setAttribute("aria-label", "Saved logs");
  const body = add(panel, "div", "", "lib-panel");
  const bar = add(body, "div", "", "lib-line");
  const refresh = add(bar, "button", commands.get(list).label);
  const select = add(add(bar, "label", "Operation and recording"), "select");
  select.setAttribute("aria-label", "Operation and recording");
  const warning = add(body, "p", "", "warning");
  const actions = add(body, "div", "", "lib-line");
  const check = add(actions, "button", commands.get(preview).label);
  const save = add(actions, "button");
  const status = add(body, "p");
  status.setAttribute("role", "status");
  const detail = add(body, "div", "", "lib-body");
  let revision = 0;
  let pending;

  function clear() {
    ++revision;
    if (pending) delete context.requests[pending];
    pending = null;
    save.hidden = true;
    detail.replaceChildren();
  }

  function choose() {
    context.emit("cancelConfirmation");
    clear();
    delete context.requests[preview];
    if (select.value) context.requests[preview] = {selection: select.value};
    check.disabled = !select.value || !!context.registry.reason(preview, context);
    status.textContent = context.registry.reason(preview, context) ||
      (select.value ? "Preview the selected recording before saving." : "No saved logs to preview.");
  }

  function populate(choices, unreadable = []) {
    select.replaceChildren();
    for (const choice of choices) add(select, "option", choice.label).value = choice.selection;
    warning.hidden = !unreadable.length;
    warning.textContent = unreadable.length ? "A quarantine record in " + unreadable.join(", ") +
      " cannot be read. Its copy stays in quarantine. The other logs are listed." : "";
    choose();
  }

  function show(event) {
    const result = event.detail;
    if (result?.kind === "careList") {
      populate(result.choices, result.unreadable);
      return;
    }
    if (result?.selection !== select.value) return;
    if (result.kind === "careSaved") {
      clear();
      status.textContent = result.message + " List saved logs to refresh the choices.";
      return;
    }
    if (result.kind !== "carePreview") return;
    clear();
    if (result.fields) {
      add(detail, "p", result.total + " device rows · " + result.parts + " parts · " + result.filename);
      const sample = add(detail, "details");
      add(sample, "summary", "CSV fields and first " + result.rows.length + " rows");
      add(sample, "pre", [result.fields.join(" · "), ...result.rows.map(row =>
        result.fields.map(key => row[key]).join(" · "))].join("\n"));
    }
    if (result.sha256) add(detail, "code", "SHA-256 " + result.sha256);
    if (result.receipt) add(detail, "code", "Quarantine receipt " + result.receipt);
    status.textContent = result.notice;
    const reason = result.blocked || context.registry.reason(result.action, context);
    if (reason) {
      add(detail, "p", reason, "warning");
      return;
    }
    pending = result.action;
    const item = commands.get(pending);
    const data = {selection: result.selection, proof: result.proof};
    context.requests[pending] = data;
    save.textContent = item.label + " · " + item.dangerClass.join(" · ");
    save.hidden = false;
  }

  async function submit(id) {
    if (!id) return;
    if (id === list || id === preview) clear();
    const ticket = ++revision;
    status.textContent = id === list ? "Finding saved logs…" :
      id === preview ? "Checking local files…" : "Review the selected change.";
    const reply = await context.attempt(id);
    if (ticket !== revision || reply.state === "done") return;
    if (reply.state === "unknown") {
      clear();
      status.textContent = "State unknown. Check saved files before retrying.";
    } else {
      status.textContent = "Cancelled or refused. Check the selection and preview again.";
    }
  }

  function update(next) {
    clear();
    context = next;
    populate([]);
    const reason = context.registry.reason(list, context);
    refresh.disabled = select.disabled = !!reason;
    status.textContent = reason || "List saved logs for summaries and quarantine, or to undo quarantine.";
  }

  refresh.onclick = () => submit(list);
  check.onclick = () => submit(preview);
  save.onclick = () => submit(pending);
  select.onchange = choose;
  host.addEventListener("result", show);
  update(context);
  return {
    update,
    unmount() {
      host.removeEventListener("result", show);
      refresh.onclick = check.onclick = save.onclick = select.onchange = null;
      clear();
      delete context.requests[preview];
      panel.remove();
    }
  };
});
