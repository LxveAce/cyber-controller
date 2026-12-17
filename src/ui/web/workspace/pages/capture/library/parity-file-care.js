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
  panel.setAttribute("aria-label", "Saved logs and companions");
  const body = add(panel, "div", "", "lib-panel");
  const bar = add(body, "div", "", "lib-line");
  const refresh = add(bar, "button", commands.get(list).label);
  const select = add(add(bar, "label", "Operation and recording"), "select");
  select.setAttribute("aria-label", "Operation and recording");
  const upload = add(body, "label", "Select the interrupted aircraft journal (.part) and any completed " +
    "CSV or JSON.gz companions. Up to 16 files, 45 KiB combined.");
  const files = add(upload, "input");
  files.type = "file";
  files.multiple = true;
  files.accept = ".part,.csv,.gz";
  files.setAttribute("aria-label", "Journal and completed companions");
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
    const recovery = select.value === "recovery";
    upload.hidden = !recovery;
    files.value = "";
    delete context.requests[preview];
    if (!recovery) context.requests[preview] = {selection: select.value, copies: ""};
    check.disabled = recovery || !!context.registry.reason(preview, context);
    status.textContent = context.registry.reason(preview, context) ||
      (recovery ? "Choose files to preview recovery on a copy." : "Preview the selected recording before saving.");
  }

  function populate(choices) {
    select.replaceChildren();
    for (const choice of choices) add(select, "option", choice.label).value = choice.selection;
    add(select, "option", "Recover aircraft companions").value = "recovery";
    choose();
  }

  async function readFiles() {
    context.emit("cancelConfirmation");
    clear();
    const ticket = revision;
    check.disabled = true;
    delete context.requests[preview];
    const selected = Array.from(files.files);
    if (!selected.length || selected.length > 16 || selected.reduce((sum, f) => sum + f.size, 0) > 45 * 1024) {
      status.textContent = "Choose 1 to 16 files totalling at most 45 KiB.";
      return;
    }
    status.textContent = "Reading local copies…";
    try {
      const copies = [];
      for (const file of selected) {
        const bytes = new Uint8Array(await file.arrayBuffer());
        if (ticket !== revision) return;
        copies.push([file.name, btoa(String.fromCharCode(...bytes))]);
      }
      context.requests[preview] = {selection: "recovery", copies: JSON.stringify(copies)};
      check.disabled = false;
      status.textContent = "Ready to preview " + copies.length + " selected files.";
    } catch {
      if (ticket === revision) status.textContent = "Could not read these files. Select them again.";
    }
  }

  function show(event) {
    const result = event.detail;
    if (result?.kind === "careList") {
      populate(result.choices);
      if (!result.choices.length) status.textContent = "No saved logs. Choose an aircraft journal for recovery.";
      return;
    }
    if (result?.selection !== select.value) return;
    if (result.kind === "careSaved") {
      clear();
      status.textContent = result.message + (result.action === "library.saveCompanions"
        ? " Reopen Library to see the new recording." : " List saved logs to refresh the choices.");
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
    } else if (result.missing) {
      add(detail, "p", result.accepted + " aircraft records accepted");
      for (const [key, label] of Object.entries({missing: "Missing", present: "Keep", conflicts: "Conflicts",
        rejected: "Rejected"})) {
        add(detail, "p", label + " · " + (result[key].join(", ") || "None"));
      }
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
    if (result.missing) data.copies = context.requests[preview].copies;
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
    refresh.disabled = select.disabled = files.disabled = !!reason;
    status.textContent = reason || "List saved logs for summaries and quarantine, or select files for recovery.";
  }

  refresh.onclick = () => submit(list);
  check.onclick = () => submit(preview);
  save.onclick = () => submit(pending);
  select.onchange = choose;
  files.onchange = readFiles;
  host.addEventListener("result", show);
  update(context);
  return {
    update,
    unmount() {
      host.removeEventListener("result", show);
      refresh.onclick = check.onclick = save.onclick = select.onchange = files.onchange = null;
      clear();
      delete context.requests[preview];
      panel.remove();
    }
  };
});
