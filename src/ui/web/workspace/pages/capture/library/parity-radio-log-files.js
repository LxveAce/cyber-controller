"use strict";

WorkspaceRoutes.registerExtension("library", "parity-radio-log-files", (root, context) => {
  const preview = "library.previewRadio";
  const save = "library.saveRadio";
  const host = root.closest("#document");
  const commands = new Map(context.registry.commands.map(command => [command.id, command]));
  if (!host || !commands.has(preview) || !commands.has(save)) return {update() {}, unmount() {}};

  function add(parent, tag, text = "", style = "") {
    const element = root.ownerDocument.createElement(tag);
    element.textContent = text;
    if (style) element.className = style;
    parent.append(element);
    return element;
  }

  const panel = add(root, "section", "", "capture-library");
  panel.setAttribute("aria-label", "Aircraft and mesh logs");
  const body = add(panel, "div", "", "lib-panel");
  add(body, "p", "Choose files with the same .aircraft or .mesh base name and a .csv, .json.gz or .json.part ending. " +
    "The limit is 45 KiB combined. To reopen a saved pair, enter its recording ID.");
  const bar = add(body, "div", "", "lib-line");
  const files = add(add(bar, "label", "Radio files"), "input");
  files.type = "file";
  files.multiple = true;
  files.accept = ".csv,.gz,.part";
  const recording = add(add(bar, "label", "Saved recording ID"), "input");
  recording.type = "text";
  recording.autocomplete = "off";
  const check = add(bar, "button", commands.get(preview).label);
  const status = add(body, "p");
  status.setAttribute("role", "status");
  const detail = add(body, "div", "", "lib-body");
  const write = add(body, "button", commands.get(save).label + " · " + commands.get(save).dangerClass.join(" · "));
  let selection = 0;

  function reset() {
    ++selection;
    delete context.requests[preview];
    delete context.requests[save];
    detail.replaceChildren();
    check.disabled = true;
    write.hidden = true;
  }

  async function stage() {
    context.emit("cancelConfirmation");
    reset();
    recording.value = "";
    const ticket = selection;
    const chosen = Array.from(files.files);
    if (!chosen.length || chosen.length > 3 || chosen.reduce((sum, file) => sum + file.size, 0) > 45 * 1024) {
      status.textContent = "Choose one to three files totalling at most 45 KiB.";
      return;
    }
    status.textContent = "Reading local copies…";
    try {
      const copies = [];
      for (const file of chosen) {
        const bytes = new Uint8Array(await file.arrayBuffer());
        if (ticket !== selection) return;
        copies.push([file.name, btoa(String.fromCharCode(...bytes))]);
      }
      context.requests[preview] = {selection, copies: JSON.stringify(copies), recording: ""};
      check.disabled = false;
      status.textContent = "Ready to preview " + copies.length + (copies.length === 1 ? " file." : " files.");
    } catch {
      if (ticket === selection) status.textContent = "Could not read the files. Select them again.";
    }
  }

  function selectRecording() {
    context.emit("cancelConfirmation");
    reset();
    files.value = "";
    const key = recording.value.trim();
    check.disabled = !key;
    if (key) context.requests[preview] = {selection, copies: "", recording: key};
    status.textContent = key ? "Ready to verify the saved pair." : "Choose files or enter a recording ID.";
  }

  function show({detail: result}) {
    if (result?.selection !== selection) return;
    if (result.kind === "radioSaved") {
      reset();
      files.value = "";
      status.textContent = result.interrupted ? "Save interrupted. Reopen Library to check the recording." :
        "Saved CSV and compressed JSON in recording " + result.session + ". Reopen Library to see the pair.";
      return;
    }
    if (result.kind !== "radioPreview") return;
    detail.replaceChildren();
    delete context.requests[save];
    write.hidden = true;
    const aircraft = result.family === "aircraft";
    const missing = result.missing.map(ext => ext === "csv" ? "CSV" : "compressed JSON");
    add(detail, "strong", (aircraft ? "Aircraft" : "Mesh nodes") + " · " + result.count +
      (result.journal ? " from journal" : "") + (missing.length ? " · Missing " + missing.join(" and ") : " · Complete pair"));
    if (result.torn) add(detail, "p", "Interrupted journal. Only complete entries are included.", "ws-warning");
    if (result.rejected || result.duplicates) add(detail, "p",
      result.rejected + " rejected rows · " + result.duplicates + " repeated rows", "ws-warning");
    if (aircraft) {
      const measure = (value, suffix) => value == null ? "Unknown" : value + suffix;
      add(detail, "p", "First aircraft · Closest " + measure(result.closest, " km") +
        " · Furthest " + measure(result.furthest, " km") + " · Strongest " + measure(result.strongest, " dBFS") +
        " · Weakest " + measure(result.weakest, " dBFS"));
      add(detail, "p", "CSV keeps distance and signal extremes. It omits snapshot age and fractional seconds.");
      add(detail, "p", "Compressed JSON keeps the closest position but omits distances, furthest position, " +
        "first contact and weakest signal.");
    } else {
      add(detail, "p", "Observed networks · " + (result.observed.join(", ") || "None"));
      add(detail, "p", "Listening history · " + (result.listened.join(", ") ||
        (result.periods.length ? "Recorded periods" : "Unknown")));
      const time = value => new Date(value * 1000).toISOString();
      for (const period of result.periods) {
        add(detail, "p", period.network + " · " + time(period.start) + " to " + time(period.end) +
          (period.heard === 0 ? " · Quiet" : " · Heard " + period.heard));
      }
      add(detail, "p", "CSV omits listening history, public keys and per-position signal quality and hops. " +
        "Compressed JSON keeps those details when recorded. Neither file contains individual messages.");
    }
    if (result.skippedJournal) add(detail, "p", "The compressed file is present. The journal was skipped.");
    if (!result.journal && result.missing.includes("json.gz")) {
      add(detail, "p", "The new snapshot uses the last contact time in the CSV. Missing details stay unknown.");
    }
    if (aircraft && !result.journal && result.missing.includes("csv")) {
      add(detail, "p", "First contact is unknown. The reconstructed CSV repeats the last contact time in that field.");
    }
    const reason = context.registry.reason(save, context);
    if (result.existing) status.textContent = "Verified both files in recording " + result.existing + ".";
    else if (!missing.length) status.textContent = "Both files opened. No recovery needed.";
    else if (reason) status.textContent = reason;
    else {
      status.textContent = "Ready to save both files in a new local recording.";
      context.requests[save] = {copies: context.requests[preview].copies, selection, proof: result.proof};
      write.hidden = false;
    }
  }

  async function submit(id) {
    const ticket = selection;
    status.textContent = id === preview ? "Checking files…" : "Review the pair before saving.";
    const response = await context.attempt(id);
    if (ticket !== selection || response.state === "done") return;
    if (response.state === "unknown") {
      reset();
      status.textContent = "State unknown. Reopen Library before retrying.";
    } else {
      status.textContent = "Cancelled or refused. Check for conflicting files and preview again.";
    }
  }

  function update(next) {
    reset();
    context = next;
    files.value = "";
    recording.value = "";
    const reason = context.registry.reason(preview, context);
    files.disabled = recording.disabled = !!reason;
    status.textContent = reason || "Choose files or enter a recording ID.";
  }

  files.onchange = stage;
  recording.oninput = selectRecording;
  check.onclick = () => submit(preview);
  write.onclick = () => submit(save);
  host.addEventListener("result", show);
  update(context);
  return {
    update,
    unmount() {
      reset();
      host.removeEventListener("result", show);
      recording.oninput = files.onchange = check.onclick = write.onclick = null;
      panel.remove();
    }
  };
});
