"use strict";

WorkspaceRoutes.registerExtension("firmware-jobs", "wire-run", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document") || root.parentElement;
  const life = new AbortController();
  const options = {signal: life.signal};
  const LOOK = "firmware-jobs.look";
  const BUILDS = "firmware-jobs.builds";
  const CHIP = "firmware-jobs.chip";
  const DETECT = "firmware-jobs.detect";
  const VERSION = "firmware-jobs.version";
  const BACKUP = "firmware-jobs.backup";
  const ERASE = "firmware-jobs.erase";
  const FLASH = "firmware-jobs.flashBuild";
  const UPDATE = "firmware-jobs.update";
  const FILE = "firmware-jobs.flashFile";
  const RESTORE = "firmware-jobs.restore";
  const STARTS = [DETECT, BACKUP, FLASH, UPDATE, FILE, RESTORE, ERASE];
  const VERSION_TEXT = /^v[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$/;
  let context = initial;
  let pending = null;
  let choices = null;
  let builds = null;
  // What the app read of each board: {chip, flashMb, notRead, running, refused, message, reading,
  // board}. `reading` is the app's name for a version read, which an update is offered from while
  // the connection it was read on stays; `board` is the board's id in the list when it was read.
  // The chip stays when that connection closes, the update offer does not.
  let readings = new Map();
  let waiting = false;
  const REFRESH = "firmware-jobs.refresh";

  function add(parent, tag, text = "", style = "") {
    const element = doc.createElement(tag);
    element.textContent = text;
    if (style) element.className = style;
    parent.append(element);
    return element;
  }

  function field(parent, label, tag = "select") {
    const control = add(add(parent, "label", label, "fj-field"), tag);
    // The name is the label alone, not the label with the chosen option.
    control.setAttribute("aria-label", label);
    return control;
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "firmware-jobs";
  // The workspace mounts command reviews outside the Jobs panel.
  add(root, "style", `
    body:has(#document .firmware-jobs) > dialog[open] > pre {
      white-space: pre-wrap;
      overflow-wrap: anywhere;
    }
  `);
  const body = add(root, "div", "", "fj-inset");
  const top = add(body, "div", "", "fj-line");
  const reload = add(top, "button", "Reload boards and firmware");
  const board = field(top, "Board");
  const detect = add(top, "button", "Detect chip");
  const read = add(top, "button", "Read running version");
  add(body, "div", "Detect chip closes the app's connection to the board, and a version read " +
    "needs that connection. To update Marauder, read the running version first.", "ws-secondary");
  const facts = add(body, "div", "", "fj-notice");
  facts.setAttribute("role", "status");
  facts.setAttribute("aria-label", "On the board");
  const lookNotice = add(body, "div", "", "fj-notice");
  lookNotice.setAttribute("role", "status");
  lookNotice.setAttribute("aria-label", "Boards and firmware");
  const panel = add(body, "div", "", "fj-line");
  const identify = add(panel, "button", "Detect CYD panel · WRITES · ERASES", "ws-danger");
  identify.type = "button";
  add(panel, "span", "Overwrites the board's firmware. Install working firmware again separately.",
    "ws-warning");

  const source = add(body, "div", "", "fj-line");
  const kind = field(source, "Write");
  for (const [value, text] of [["build", "A firmware build"], ["file", "A kept file"],
    ["backup", "A backup (restore)"]]) add(kind, "option", text).value = value;

  const buildLine = add(body, "div", "", "fj-line");
  const firmware = field(buildLine, "Firmware");
  const lookup = add(buildLine, "button", "Look up builds");
  const build = field(buildLine, "Build");
  const mode = field(buildLine, "Mode");
  for (const [value, text] of [["", "Profile decides"], ["app", "App only"], ["full", "Full"]]) {
    add(mode, "option", text).value = value;
  }
  const preBackup = field(buildLine, "Back up first", "input");
  preBackup.type = "checkbox";
  const unprovenLabel = add(buildLine, "label", "", "fj-field");
  const unproven = add(unprovenLabel, "input");
  unproven.type = "checkbox";
  unprovenLabel.append(" Flash firmware no board has shown working yet");
  const modeNote = add(body, "div", "", "ws-secondary");
  const buildNote = add(body, "div", "", "ws-secondary");

  const fileLine = add(body, "div", "", "fj-line");
  const file = field(fileLine, "Kept file");
  const backupLine = add(body, "div", "", "fj-line");
  const backup = field(backupLine, "Backup");

  const offer = add(body, "div", "", "ws-secondary");
  offer.setAttribute("aria-label", "Marauder update");
  const actions = add(body, "div", "", "fj-line");
  const label = field(actions, "Backup label (optional)", "input");
  label.maxLength = 80;
  const buttons = new Map([[DETECT, identify]]);
  const reasons = add(body, "ul", "", "ws-secondary");
  reasons.setAttribute("aria-label", "Why a command cannot run");
  for (const [id, label] of [[BACKUP, "Backup · WRITES"], [FLASH, "Flash build · WRITES · ERASES"],
    [UPDATE, "Update Marauder · WRITES · ERASES"], [FILE, "Flash kept file · WRITES · ERASES"],
    [RESTORE, "Restore backup · WRITES · ERASES"], [ERASE, "Erase Flash · ERASES"]]) {
    const button = add(actions, "button", label);
    button.type = "button";
    buttons.set(id, button);
  }
  const warnings = add(body, "div", "", "ws-warning");
  const notice = add(body, "div", "", "fj-notice");
  notice.setAttribute("role", "status");
  notice.setAttribute("aria-label", "Firmware work");

  const chosenBoard = () => choices?.boards.find(item => item.port === board.value);
  const chosenRow = () => choices?.firmware?.find(item => item.name === firmware.value);
  const chosenBuild = () => builds?.profile === firmware.value ?
    builds.variants?.find(item => item.name === build.value) : undefined;

  // Rows the workspace can flash: on a serial port, and either offered or only not shown yet.
  function flashable(row) {
    return row && !row.portless && (!row.reason || row.why === "not shown");
  }

  // What the app offers for the version a board runs against the listed release, as the
  // existing Firmware card does. Only a version read the board answered offers an update.
  function versionOffer(reading, release) {
    if (!reading || (!reading.running && !reading.refused)) return {text: ""};
    if (reading.refused === "not_marauder") {
      return {text: "Version not read. " + reading.message + " No update is offered. To put " +
        "Marauder on it, flash it in full."};
    }
    if (reading.refused) {
      return {text: "Version not read. " + reading.message + " An update needs the version " +
        "read first. A full flash sets up any board."};
    }
    const running = reading.running;
    if (!VERSION_TEXT.test(running || "")) {
      return {text: "Running version unknown. " + (reading.message || "No matching reply.") +
        " An update needs a version the board answered. A full flash sets up any board."};
    }
    if (!reading.reading) {
      return {text: "Running " + running + " when last read. The connection it was read on " +
        "has closed or changed, so no update is offered. Read the running version again."};
    }
    if (!VERSION_TEXT.test(release || "")) {
      return {text: "Running " + running + ". Look up the Marauder builds to compare with the " +
        "listed release."};
    }
    const now = running.slice(1).split(".").map(Number);
    const listed = release.slice(1).split(".").map(Number);
    const at = now.findIndex((part, index) => part !== listed[index]);
    if (at < 0) return {text: "Running " + running + ". Up to date with the listed release."};
    if (now[at] > listed[at]) {
      return {text: "Running " + running + ", newer than the listed release " + release + "."};
    }
    return {text: "Running " + running + ", older than the listed release " + release + ".",
      update: true};
  }

  function request(id) {
    const port = board.value;
    const row = chosenRow();
    return {
      [CHIP]: {port}, [VERSION]: {port}, [BACKUP]: {port, label: label.value.trim().replace(/\s+/g, " ")}, [ERASE]: {port},
      [DETECT]: {port, board: chosenBoard()?.panelId},
      [BUILDS]: {profile: firmware.value},
      [FLASH]: {port, profile: firmware.value, variant: build.value, mode: mode.value,
        preBackup: preBackup.checked, unproven: row?.why === "not shown" && unproven.checked},
      [UPDATE]: {port, variant: !buildLine.hidden && builds?.profile === choices?.update ? build.value : "",
        reading: readings.get(chosenBoard()?.id)?.reading || ""},
      [FILE]: {port, name: file.value},
      [RESTORE]: {port, name: backup.value}
    }[id];
  }

  // Why a command cannot run now, in one line, or "".
  function why(id) {
    const reason = context.registry.reason(id, context);
    if (reason) return reason;
    if (!context.connected) return "Offline.";
    if (pending) return "Waiting for a reply.";
    if (id === LOOK) return "";
    if (!choices) return "Reload boards and firmware first.";
    const item = chosenBoard();
    if (id === BUILDS) {
      if (!firmware.value) return "Choose a firmware.";
      return flashable(chosenRow()) ? "" : chosenRow().reason || "Not flashable here.";
    }
    if (!item) return choices.boards.length ? "Choose a board." : "No board is registered. " +
      "Scan ports and connect one in Inventory.";
    if (id === DETECT) {
      if (!context.live.connected()) return "Waiting for job progress to connect.";
      return item.panelId && choices.boards.filter(row => row.port === item.port).length === 1 ?
        "" : "Reload boards and choose one board.";
    }
    if (id === CHIP || id === BACKUP || id === ERASE) return "";
    if (id === VERSION) {
      return item.firmware === "marauder" ? "" : "The app does not know this board as a " +
        "Marauder board, so its version is not read.";
    }
    if (id === UPDATE) {
      if (!choices.update) return "The app lists no Marauder firmware.";
      return versionOffer(readings.get(item.id), builds?.release).update ? "" :
        "Read the running version first. An update is offered only to a board that answered.";
    }
    if (id === FLASH) {
      const row = chosenRow();
      if (!row) return "Choose a firmware.";
      if (row.portless) return "Found by its own tool. Use the existing Firmware card.";
      if (chosenBuild()?.portless) {
        return "This build is written by its own tool to the drive it finds. Use the existing " +
          "Firmware card.";
      }
      if (row.reason && row.why !== "not shown") return row.reason;
      if (row.why === "not shown" && !unproven.checked) {
        return row.reason + " Check the box to flash it anyway.";
      }
      return "";
    }
    if (id === FILE) {
      return file.value ? "" : choices.files ? "Choose a kept file." : choices.filesWhy;
    }
    if (id === RESTORE) {
      return backup.value ? "" : choices.backups ? "Choose a backup." : choices.backupsWhy;
    }
    return "";
  }

  // The start each choice of what to write offers. Backup, Erase and Update stay offered.
  const SHOWN = {build: FLASH, file: FILE, backup: RESTORE};

  function controls() {
    buildLine.hidden = kind.value !== "build";
    modeNote.hidden = buildNote.hidden = kind.value !== "build";
    fileLine.hidden = kind.value !== "file";
    backupLine.hidden = kind.value !== "backup";
    const row = chosenRow();
    unprovenLabel.hidden = row?.why !== "not shown";
    modeNote.textContent = choices?.notes.modes[mode.value] || "";
    warnings.textContent = choices?.notes.warnings || "";
    const item = chosenBoard();
    const reading = item && readings.get(item.id);
    const chip = !reading ? "" : reading.chip ? "Chip " + reading.chip :
      reading.notRead ? "Chip not read: " + (reading.message || reading.notRead) : "";
    const size = !reading?.chip ? "" : Number.isFinite(reading.flashMb) ?
      reading.flashMb + " MB flash" : "Flash size not reported. A full write of separate files needs it.";
    facts.textContent = !item ? "" : [item.firmware ? "Known as " + item.firmware :
      "Firmware not known", item.connected ? "Connected" : "Not connected", chip, size,
    reading?.running && reading.reading ? "Running " + reading.running : ""].filter(Boolean).join(" · ");
    const release = builds && builds.profile === choices?.update ? builds.release : "";
    const update = versionOffer(reading, release);
    offer.textContent = update.text + (update.update ? " Update: " + choices.notes.update : "");
    for (const [name, id] of Object.entries(SHOWN)) buttons.get(id).hidden = kind.value !== name;
    buttons.get(UPDATE).hidden = !update.update;
    reasons.replaceChildren();
    for (const [id, control] of [[LOOK, reload], [CHIP, detect], [VERSION, read],
      [BUILDS, lookup], ...buttons]) {
      const reason = why(id);
      const hidden = !!control.closest("[hidden]");
      control.disabled = hidden || !!reason;
      if (id === BACKUP && pending?.id !== LOOK) label.disabled = !!reason;
      control.title = reason;
      if (control.disabled) delete context.requests[id];
      else context.requests[id] = id === LOOK ? {} : request(id);
      if (reason && !hidden && !pending) {
        add(reasons, "li", control.textContent.split(" · ")[0] + ": " + reason);
      }
    }
  }

  function fill(select, items, label, value, blank) {
    const previous = select.value;
    select.replaceChildren();
    if (blank) add(select, "option", blank).value = "";
    for (const item of items || []) {
      const option = add(select, "option", label(item));
      option.value = value(item);
    }
    select.value = [...select.options].some(option => option.value === previous) ? previous :
      select.options[0]?.value ?? "";
  }

  function boardText(item) {
    return item.port + " · " + (item.firmware || "firmware not known") +
      (item.connected ? "" : " · not connected");
  }

  function forgetBuilds() {
    builds = null;
    build.replaceChildren();
    buildNote.textContent = "";
    unproven.checked = false;
  }

  function showChoices(detail) {
    const previous = chosenBoard();
    choices = detail;
    // What was read of a board stays while the board is in the document. A version reading
    // offers an update only while the board is the one read and still connected.
    for (const [id, reading] of readings) {
      const item = detail.boards.find(entry => entry.id === id);
      if (!item) readings.delete(id);
      else if (reading.reading && (!item.connected || !item.readingId ||
        item.readingId !== reading.readingId)) {
        readings.set(id, {...reading, reading: ""});
      }
    }
    fill(board, detail.boards, boardText, item => item.port, "Choose a board");
    if (previous && previous.panelId !== chosenBoard()?.panelId) context.emit("cancelConfirmation");
    if (previous && previous.id !== chosenBoard()?.id) board.value = "";
    else if (!board.value && detail.boards.length === 1) board.value = detail.boards[0].port;
    if (chosenBoard()?.id !== previous?.id) label.value = "";
    // A firmware keeps its danger label, as the existing Firmware card shows it.
    const before = firmware.value;
    fill(firmware, (detail.firmware || []).filter(row => !row.portless), row => row.name +
      (row.danger ? " · " + row.danger : "") + (row.reason ? " · " + row.reason : ""),
    row => row.name, "Choose a firmware");
    if (firmware.value !== before) forgetBuilds();
    for (const option of firmware.options) {
      const row = detail.firmware?.find(item => item.name === option.value);
      option.disabled = !!row && !flashable(row);
    }
    fill(file, detail.files, item => [item.name, item.kind, item.chip, item.version]
      .filter(Boolean).join(" · "), item => item.name, detail.files ? "Choose a kept file" :
      detail.filesWhy);
    fill(backup, detail.backups, item => [item.label, item.name, item.chip, item.flash_size, item.taken]
      .filter(Boolean).join(" · "), item => item.name, detail.backups ? "Choose a backup" :
      detail.backupsWhy);
    lookNotice.textContent = detail.firmwareWhy || "";
  }

  function showBuilds(detail) {
    builds = detail;
    fill(build, (detail.variants || []).filter(item => item.name), item => (item.label ||
      item.name) + (item.portless ? " · written by its own tool" : ""), item => item.name,
    "Chosen by the board chip");
    for (const option of build.options) {
      option.disabled = !!detail.variants?.find(item => item.name === option.value)?.portless;
    }
    if (build.selectedOptions[0]?.disabled) build.value = "";
    const notes = [];
    if (detail.fetched === false) notes.push("Lookup failed.");
    if (detail.problem) notes.push(detail.problem);
    if (detail.not_asked) notes.push(detail.not_asked);
    if (detail.note) notes.push(detail.note);
    if (detail.release) notes.push("Listed release " + detail.release + ".");
    buildNote.textContent = notes.join(" ");
  }

  function connection(item, connected) {
    item.connected = connected;
    const option = [...board.options].find(entry => entry.value === item.port);
    if (option) option.textContent = boardText(item);
  }

  function queueLook() {
    const current = context;
    queueMicrotask(() => {
      if (current !== context) return;
      if (pending?.writes) pending.reload = true;
      else run(LOOK);
    });
  }

  function result({detail}) {
    if (waiting && Array.isArray(detail?.ports) && "observed_at" in detail) {
      // The job list has its reply. A read sent while it waited would have replaced it.
      waiting = false;
      queueLook();
      return;
    }
    if (detail?.kind === "firmware-start" && detail.job === "cyd-detect") started(detail, DETECT);
    else if (detail?.kind === "firmware-look") showChoices(detail);
    else if (detail?.kind === "firmware-builds" && detail.profile === firmware.value) showBuilds(detail);
    else if (detail?.kind === "firmware-board" || detail?.kind === "firmware-version") {
      const item = choices?.boards.find(entry => entry.id === detail.board);
      if (!item) return;
      const previous = readings.get(item.id);
      if (detail.kind === "firmware-board") {
        connection(item, false);
        readings.set(item.id, {...previous, chip: detail.chip, flashMb: detail.flashMb,
          notRead: detail.notRead, message: detail.message, reading: ""});
      } else {
        if (detail.reading) connection(item, true);
        readings.set(item.id, {...previous, running: detail.running, refused: detail.refused,
          message: detail.message, reading: detail.reading || "", readingId: detail.readingId});
      }
    } else return;
    controls();
  }

  function started(detail, id) {
    if (id === BACKUP) label.value = "";
    const item = choices?.boards.find(entry => entry.port === detail.port &&
      (id !== DETECT || entry.id === detail.deviceId));
    if (item) {
      connection(item, false);
      if (id === DETECT) item.panelId = null;
      const previous = readings.get(item.id);
      if (id === BACKUP && previous) readings.set(item.id, {...previous, reading: ""});
      else readings.delete(item.id);
    }
    if (id === DETECT) {
      notice.textContent = "CYD detection on " + detail.port + " · job " + detail.work +
        ". Follow progress in Firmware jobs. Keep the board connected until the final result.";
      return;
    }
    notice.textContent = "Started " + detail.job + " on " + detail.port + " · job " +
      detail.work + ". Progress and Stop are in the job list. " + (id === BACKUP ? "" :
        "Read the board again after the job ends.");
  }

  async function run(id) {
    const ask = context.requests[id];
    if (!ask || pending || life.signal.aborted) return;
    const call = {id, writes: STARTS.includes(id)};
    pending = call;
    controls();
    if (call.writes) notice.textContent = "Waiting for the review…";
    let reply;
    try {
      reply = call.writes ? await context.attempt(id, ask) :
        {state: "done", result: await context.invoke(id, ask)};
      if (pending !== call || life.signal.aborted) return;
    } finally {
      if (pending === call) pending = null;
    }
    if (id === DETECT) {
      if (reply.state === "refused") notice.textContent = reply.reason || "Not started.";
    } else if (call.writes) {
      if (reply.state === "done" && reply.result?.kind === "firmware-start") started(reply.result, id);
      else if (reply.state === "unknown") {
        notice.textContent = "The outcome is unknown. The job may have started. Check the job " +
          "list and the log before trying again.";
      } else notice.textContent = "Not started.";
    } else if (!reply.result) {
      if (id === LOOK) lookNotice.textContent = "Boards and firmware could not be read.";
      else notice.textContent = "Not read.";
    }
    controls();
    if (call.reload && !waiting) run(LOOK);
  }

  function update(next) {
    // The same document keeps what was read and chosen; the next Look drops boards that left.
    const same = next.documentId === context.documentId;
    context = next;
    if (!same || !pending?.writes) pending = null;
    if (!same) {
      label.value = "";
      choices = builds = null;
      readings = new Map();
      lookNotice.textContent = "";
      notice.textContent = "";
      for (const select of [board, firmware, build, file, backup]) select.replaceChildren();
    }
    controls();
    // The job list beside this panel reads first: a newer read replaces one still unanswered.
    waiting = !context.registry.reason(REFRESH, context) && context.connected;
    if (!waiting) queueLook();
  }

  label.addEventListener("input", controls, options);
  board.addEventListener("change", () => { label.value = ""; }, options);
  for (const select of [board, kind, build, mode, file, backup]) {
    select.addEventListener("change", controls, options);
  }
  board.addEventListener("change", () => {
    if (pending?.id === DETECT) context.emit("cancelConfirmation");
  }, options);
  firmware.addEventListener("change", () => {
    forgetBuilds();
    controls();
  }, options);
  for (const box of [preBackup, unproven]) box.addEventListener("change", controls, options);
  host.addEventListener("result", result, options);
  host.addEventListener("chooseFirmware", () => {
    kind.value = "build";
    controls();
    firmware.focus();
  }, options);
  host.addEventListener("workspaceCommandUnknown", ({detail}) => {
    if (detail !== DETECT) return;
    notice.textContent = "No receipt. Detection may have started. Firmware change unknown. " +
      "Keep the board connected and check Jobs.";
    readings.clear();
    board.value = "";
    label.value = "";
    controls();
  }, options);
  let connected = context.live.connected();
  const unwatch = context.live.watch(() => {
    if (connected === context.live.connected()) return;
    connected = context.live.connected();
    if (!connected && pending?.id === DETECT) context.emit("cancelConfirmation");
    controls();
  });
  reload.addEventListener("click", () => run(LOOK), options);
  detect.addEventListener("click", () => run(CHIP), options);
  read.addEventListener("click", () => run(VERSION), options);
  lookup.addEventListener("click", () => run(BUILDS), options);
  for (const [id, button] of buttons) button.addEventListener("click", () => run(id), options);
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      unwatch();
      for (const id of [LOOK, BUILDS, CHIP, VERSION, ...STARTS]) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
