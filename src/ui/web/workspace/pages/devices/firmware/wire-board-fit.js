"use strict";

WorkspaceRoutes.registerExtension("firmware", "wire-board-fit", (root, initial) => {
  const id = "firmware.boardFit";
  const host = root.closest("#document");
  const raw = host.querySelector(".work-results pre");
  const life = new AbortController();
  const options = {signal: life.signal};
  const original = {maxHeight: raw.style.maxHeight, overflow: raw.style.overflow};
  let context;
  let pending;
  let catalogue;
  let coverage;

  function add(parent, tag, text = "", className = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = className;
    parent.append(node);
    return node;
  }

  root.className = "fw-page";
  root.dataset.workspace = "";
  raw.style.maxHeight = getComputedStyle(root).getPropertyValue("--ws-dock-open");
  raw.style.overflow = "auto";

  const bar = add(root, "div", "", "fw-line");
  const source = add(add(bar, "label", "Inspect "), "select");
  source.setAttribute("aria-label", "Inspect");
  for (const [value, label] of [
    ["catalogue", "Local catalogue"], ["manifests", "Board manifests"],
    ["skid", "Skid Detector release"], ["dragon", "Dragon Detector · reader unavailable"]
  ]) add(source, "option", label).value = value;
  const inspect = add(bar, "button");
  add(bar, "span", "READ · No device access or writes", "ws-secondary");

  const status = add(root, "div", "", "fw-record");
  status.setAttribute("role", "status");
  const library = add(root, "section", "", "fw-record");
  const profiles = add(add(library, "label", "Profile "), "select");
  profiles.setAttribute("aria-label", "Profile");
  const facts = add(library, "div", "", "fw-body");

  function showProfile() {
    facts.replaceChildren();
    const row = catalogue.rows.find(item => item.name === profiles.value);
    if (!row) return;
    const files = coverage.filter(item => item.name === row.name);
    const file = files.length === 1 ? files[0] : null;
    add(facts, "h3", row.name);
    if (row.danger) add(facts, "strong", row.danger, "ws-danger");
    add(facts, "p", [row.label || row.backend, row.tool, row.file].filter(Boolean).join(" · "));
    if (row.reason) add(facts, "p", row.reason, "ws-warning");
    add(facts, "p", file ? file.status + " · " + file.reason : "Offline coverage unavailable.",
      file?.status === "Verified offline" ? "ws-valid" : "ws-warning");
    if (!row.boards.length) add(facts, "p", "Board metadata unavailable.", "ws-warning");
    for (const board of row.boards) {
      add(facts, "div", [board.name || "Unknown board", board.chip || "Chip unavailable"].join(" · "));
    }
  }

  function showCatalogue(result) {
    const previous = profiles.value;
    ({catalogue, coverage} = result);
    profiles.replaceChildren();
    add(profiles, "option", "Select a profile").value = "";
    for (const category of catalogue.cats) {
      const group = add(profiles, "optgroup");
      group.label = category;
      for (const row of catalogue.rows.filter(row => row.cat === category)) {
        add(group, "option", [row.name, row.danger].filter(Boolean).join(" · ")).value = row.name;
      }
    }
    if (catalogue.rows.some(row => row.name === previous)) profiles.value = previous;
    library.hidden = !catalogue.rows.length;
    status.textContent = catalogue.rows.length ? catalogue.rows.length + " local profiles. " +
      "Select a profile for board and file details." : "No local profiles available.";
    showProfile();
  }

  const editor = add(root, "section", "", "fw-record");
  const urlLabel = add(editor, "label", "Published image URL ");
  const url = add(urlLabel, "input", "", "ws-data");
  url.autocomplete = "off";
  urlLabel.style.width = "100%";
  const scroll = add(editor, "div", "", "table-scroll");
  scroll.style.width = "100%";
  const table = add(scroll, "table");
  table.setAttribute("aria-label", "Board manifests");
  const header = table.createTHead().insertRow();
  for (const name of ["Field", "Reference", "Candidate", "Comparison"]) {
    add(header, "th", name).scope = "col";
  }
  const body = table.createTBody();
  const fields = new Map();

  function field(key, title) {
    const row = body.insertRow();
    add(row, "th", title).scope = "row";
    const item = {};
    for (const side of ["Reference", "Candidate"]) {
      const digest = key.endsWith(".sha256");
      const input = add(row.insertCell(), digest ? "textarea" : "input", "", "ws-data");
      if (digest) {
        input.rows = 2;
        input.style.width = "100%";
        input.style.display = "block";
        input.style.resize = "vertical";
      }
      input.autocomplete = "off";
      input.spellcheck = false;
      input.setAttribute("aria-label", side + " " + title);
      item[side] = input;
    }
    item.state = row.insertCell();
    item.state.style.width = "auto";
    fields.set(key, item);
  }

  field("board_id", "Board ID");
  field("revision", "Revision");
  field("display", "Display");
  const processors = ["main", "radio"];
  const image = {chip: "chip", release_id: "release ID", version: "version", sha256: "SHA-256"};
  for (const role of processors) {
    for (const [key, label] of Object.entries(image)) field(role + "." + key, role + " " + label);
  }
  add(editor, "p", "Leave unknown fields blank. Include the radio only for a second processor. " +
    "A manifest match cannot verify installed firmware.", "ws-secondary");

  function manifest(side) {
    const read = key => fields.get(key)[side].value || null;
    const images = [];
    for (const role of processors) {
      const values = Object.fromEntries(Object.keys(image).map(key => [key, read(role + "." + key)]));
      if (Object.values(values).some(Boolean)) images.push({processor: role, ...values});
    }
    return JSON.stringify({board_id: read("board_id"), revision: read("revision"),
      display: read("display"), images});
  }

  function draft() {
    const local = source.value === "catalogue";
    editor.hidden = local;
    urlLabel.hidden = source.value !== "skid";
    library.hidden = !local || !catalogue?.rows.length;
    for (const item of fields.values()) item.state.textContent = "";
    context.requests[id] = {source: source.value, reference: local ? "" : manifest("Reference"),
      candidate: local ? "" : manifest("Candidate"), releaseUrl: urlLabel.hidden ? "" : url.value};
    status.textContent = source.value === "dragon"
      ? "Release reader unavailable. You can still compare manifests."
      : "Inspect firmware to refresh the result above.";
  }

  function result({detail}) {
    raw.scrollTop = 0;
    if (detail?.catalogue) return showCatalogue(detail);
    if (!detail?.checks) return;
    const verdicts = {manifest_match: "Manifests match", conflict: "Manifest conflict",
      incomplete: "Comparison unavailable · Missing evidence"};
    status.replaceChildren();
    add(status, "strong", verdicts[detail.verdict],
      detail.verdict === "conflict" ? "ws-danger" : detail.verdict === "incomplete" ? "ws-warning" : "");
    const release = detail.release;
    add(status, "span", release.unavailable ? "Release unavailable · " + release.unavailable :
      "Published URL and SHA-256 match · " + release.profile.name, release.unavailable ? "ws-warning" : "");
    for (const check of detail.checks) {
      const cell = fields.get(check.field)?.state;
      if (cell) {
        cell.textContent = check.state;
        cell.className = {conflict: "ws-danger", missing: "ws-warning", match: "ws-valid"}[check.state];
      } else if (check.state !== "match") {
        add(status, "span", check.field + " · " + check.state, "ws-warning");
      }
    }
  }

  async function submit() {
    if (life.signal.aborted || inspect.disabled) return;
    const request = context.requests[id];
    pending = request;
    inspect.disabled = true;
    status.textContent = "Reading local evidence…";
    try {
      const reply = await context.invoke(id, request);
      if (!reply && pending === request) status.textContent = "Result unavailable. Check the command notice.";
    } finally {
      if (pending === request) {
        pending = null;
        inspect.disabled = false;
      }
    }
  }

  function edit() {
    context.emit("cancelConfirmation");
    pending = null;
    draft();
    controls();
  }

  function controls() {
    const reason = !context.connected ? "Offline. Reconnect to inspect firmware." :
      context.registry.reason(id, context);
    inspect.disabled = Boolean(reason);
    inspect.title = reason || "";
    if (reason) status.textContent = reason;
  }

  function update(next) {
    context = next;
    pending = null;
    catalogue = null;
    facts.replaceChildren();
    profiles.replaceChildren();
    root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    root.dataset.density = host.closest("[data-density]")?.dataset.density || "default";
    inspect.textContent = context.registry.commands.find(item => item.id === id)?.label || "Inspect firmware";
    draft();
    controls();
    if (source.value === "catalogue" && !inspect.disabled) {
      queueMicrotask(() => { if (context === next && source.value === "catalogue") submit(); });
    }
  }

  host.addEventListener("result", result, options);
  profiles.addEventListener("change", showProfile, options);
  editor.addEventListener("input", edit, options);
  source.addEventListener("change", edit, options);
  inspect.addEventListener("click", submit, options);
  update(initial);
  return {update, unmount() {
    life.abort();
    pending = null;
    delete context.requests[id];
    Object.assign(raw.style, original);
    root.replaceChildren();
  }};
});
