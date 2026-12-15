(function (mount) {
  "use strict";

  if (typeof module === "object" && module.exports) {
    module.exports = mount;
    return;
  }
  const root = document.getElementById("qm-import-root");
  if (root) window.CCQmImport = mount(root, window.fetch.bind(window), () => window.CSRF_TOKEN);
})(function mount(root, fetch, csrf) {
  "use strict";

  function el(parent, tag, text, cls) {
    const node = root.ownerDocument.createElement(tag);
    if (text) node.textContent = text;
    if (cls) node.className = cls;
    parent.appendChild(node);
    return node;
  }

  function input(parent, label, type) {
    const node = el(el(parent, "label", label + " "), "input");
    node.type = type;
    return node;
  }

  function button(parent, text, click) {
    const node = el(parent, "button", text);
    node.type = "button";
    node.addEventListener("click", click);
    return node;
  }

  const card = el(root, "fieldset", "", "field-card");
  el(card, "legend", "Import Quartermaster files");
  el(card, "p", "Preview files here, then save one local session. Nothing is shared with other services.", "field-note");
  const picker = input(el(card, "div", "", "field-row"), "Choose files", "file");
  picker.multiple = true;
  const folderRow = el(card, "div", "", "field-actions");
  const folder = input(folderRow, "Local folder path", "text");
  button(folderRow, "Preview folder", () => run(async () => {
    const result = await request("/folder", { path: folder.value });
    add(result.files);
    return result.files.length + " files found. " + result.skipped + " skipped.";
  }));
  const status = el(card, "p", "", "field-note");
  status.setAttribute("role", "status");
  const preview = el(card, "div");
  preview.hidden = true;
  const table = el(preview, "table", "", "field-table");
  const header = el(el(table, "thead"), "tr");
  for (const title of ["Include", "File", "Kind", "Valid rows", "Damaged rows", "Notes"]) {
    el(header, "th", title).scope = "col";
  }
  const body = el(table, "tbody");
  const actions = el(preview, "div", "", "field-actions");
  const name = input(actions, "Session name", "text");
  name.maxLength = 64;
  name.placeholder = "Quartermaster import";
  const save = button(actions, "Save selected as one session", () => run(commit));
  button(actions, "Clear preview", () => {
    files = [];
    render();
    status.textContent = "";
  });
  const warning = el(preview, "p", "", "field-warn");
  const confirmRow = el(preview, "div");
  const confirm = input(confirmRow, "Save changed files in this new session", "checkbox");
  confirm.addEventListener("change", update);
  let files = [];

  async function request(path, data, filename) {
    const options = {};
    if (data !== undefined) {
      options.method = "POST";
      options.headers = { "X-CSRF-Token": csrf() };
      if (filename) {
        options.headers["X-Filename"] = encodeURIComponent(filename);
        options.headers["Content-Type"] = "application/octet-stream";
        options.body = data;
      } else {
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(data);
      }
    }
    const response = await fetch("/api/qm/import" + path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Could not import files.");
    return result;
  }

  async function run(work) {
    if (card.disabled) return;
    card.disabled = true;
    status.className = "field-note";
    status.textContent = "Working…";
    try {
      status.textContent = await work();
    } catch (err) {
      status.className = "field-warn";
      status.textContent = err.message;
    } finally {
      card.disabled = false;
    }
  }

  function update() {
    const selected = files.filter(file => file.selected);
    const names = new Set(selected.map(file => file.name.toLowerCase()));
    const conflict = names.size < selected.length;
    warning.textContent = conflict ? "Save files with the same name in separate sessions." : "";
    confirmRow.hidden = !selected.some(file => file.changed);
    save.disabled = conflict || !selected.length || (!confirmRow.hidden && !confirm.checked);
  }

  function render() {
    preview.hidden = !files.length;
    body.textContent = "";
    confirm.checked = false;
    const known = new Set(files.filter(file => file.kind !== "unknown").map(file => file.sha256));
    const seen = new Set();
    for (const file of files) {
      const unknown = file.kind === "unknown";
      const duplicate = file.duplicate || seen.has(file.sha256) || (unknown && known.has(file.sha256));
      if (!unknown) seen.add(file.sha256);
      const row = el(body, "tr");
      const check = el(el(row, "td"), "input");
      check.type = "checkbox";
      check.setAttribute("aria-label", "Include " + file.name);
      check.disabled = duplicate || unknown;
      check.checked = file.selected = !check.disabled && file.selected;
      check.addEventListener("change", () => {
        file.selected = check.checked;
        confirm.checked = false;
        update();
      });
      el(row, "td", file.name);
      el(row, "td", file.kind);
      el(row, "td", String(file.rows_ok));
      el(row, "td", String(file.rows_bad), file.rows_bad ? "field-warn" : "");
      const notes = file.notes.slice();
      if (duplicate) notes.unshift("Duplicate. Skipped.");
      else if (unknown) notes.unshift("Unsupported. Skipped.");
      else if (file.changed) notes.unshift("Changed since last import.");
      el(row, "td", notes.join(" "), file.changed ? "field-warn" : "");
    }
    update();
  }

  function add(items) {
    for (const file of items) files.push({ ...file, selected: true });
    render();
  }

  async function stage(items, read) {
    const staged = [];
    const errors = [];
    for (const item of items) {
      try {
        staged.push(await read(item));
      } catch (err) {
        errors.push((item.name ? item.name + " — " : "") + err.message);
      }
    }
    add(staged);
    if (errors.length) throw new Error(errors.join(" "));
    return "Review the selected files before saving.";
  }

  picker.addEventListener("change", () => {
    const chosen = Array.from(picker.files);
    picker.value = "";
    run(() => stage(chosen, file => request("/files", file, file.name)));
  });

  async function commit() {
    const selected = files.filter(file => file.selected);
    const saved = await request("/commit", {
      staged_ids: selected.map(file => file.id),
      grouping: { name: name.value.trim() || name.placeholder, confirm_changed: confirm.checked }
    });
    const digests = new Set(selected.map(file => file.sha256));
    const names = new Set(selected.map(file => file.name.toLowerCase()));
    files = files.filter(file => !digests.has(file.sha256));
    for (const file of files) {
      if (names.has(file.name.toLowerCase())) file.changed = true;
    }
    name.value = "";
    render();
    return "Saved local session " + saved.id + ".";
  }

  return {
    syncVisibility() {},
    addStaged(ids) {
      return run(() => stage(ids, id => request("/staged/" + encodeURIComponent(id))));
    }
  };
});
