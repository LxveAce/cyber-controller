/* A macro contains commands for a device. Treat names and commands
 * from the server as untrusted text, including in the editor.
 *
 * Check replies before using them. Keep step edits and validation
 * independent of the DOM so the same rules apply to recordings,
 * imported macros and saved entries.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCMacroEditor = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const LIMITS = Object.freeze({ name: 64, description: 512, firmware: 64, steps: 128,
    command: 256, expected: 256, delay: 3600000, value: 256 });
  /* Only descriptions allow tabs and line breaks. */
  function hasControl(value, linesAllowed) {
    for (let at = 0; at < value.length; at++) {
      const code = value.charCodeAt(at);
      if ((code < 32 || code === 127) && !(linesAllowed && (code === 9 || code === 10))) return true;
    }
    return false;
  }
  const NO_ANSWER = "The app did not answer. Check that it is still running.";
  const UNREADABLE = "The app sent an answer this page could not read.";

  // Draft steps can be incomplete until save.

  const step = command => ({ command: command || "", delay_ms: 0, expected_response: "" });
  const blank = firmware => ({ name: "", description: "", device_protocol: firmware || "",
    steps: [step()] });
  const clone = macro => ({ name: macro.name, description: macro.description,
    device_protocol: macro.device_protocol, steps: macro.steps.map(item => ({ ...item })) });
  /* Only the four stored fields belong in a save request. */
  const payload = macro => ({ ...clone(macro), name: macro.name.trim() });

  function sameMacro(a, b) {
    return a.name.trim() === b.name.trim() && a.description === b.description &&
      a.device_protocol === b.device_protocol && a.steps.length === b.steps.length &&
      a.steps.every((item, index) => item.command === b.steps[index].command &&
        item.delay_ms === b.steps[index].delay_ms &&
        item.expected_response === b.steps[index].expected_response);
  }

  function insertStep(steps, index, item) {
    const next = steps.slice();
    next.splice(Math.max(0, Math.min(index, steps.length)), 0, item || step());
    return next;
  }
  const removeStep = (steps, index) => steps.filter((_, at) => at !== index);
  function moveStep(steps, index, by) {
    const to = index + by;
    if (index < 0 || index >= steps.length || to < 0 || to >= steps.length) return steps;
    const next = steps.slice();
    next.splice(to, 0, next.splice(index, 1)[0]);
    return next;
  }

  /* Keep placeholders in first-use order. Match the server's {{NAME}}
   * syntax, which accepts Unicode letters and digits plus underscores. */
  function variablesOf(steps) {
    const names = [];
    for (const item of steps) {
      for (const found of String(item.command).matchAll(/\{\{([\p{L}\p{N}_]+)\}\}/gu)) {
        if (!names.includes(found[1])) names.push(found[1]);
      }
    }
    return names;
  }

  function targetInputs(type, mac, ssid) {
    return [["TARGET_TYPE", type], ["MAC", mac], ["SSID", ssid]].filter(([, value]) =>
      typeof value === "string" && value.length <= LIMITS.value && value.trim() && !hasControl(value));
  }

  /* Use server field paths so local and remote errors reach the same
   * inputs. Only the server can validate its own reply patterns. */
  function problems(macro) {
    const found = [];
    const bad = (field, message) => found.push({ field, message });
    const name = macro.name.trim();
    if (!name) bad("name", "Give the macro a name.");
    else if (name.length > LIMITS.name) bad("name", "A name can be at most " + LIMITS.name + " characters.");
    else if (hasControl(name)) bad("name", "A name is one line of text.");
    if (macro.description.length > LIMITS.description) {
      bad("description", "A description can be at most " + LIMITS.description + " characters.");
    } else if (hasControl(macro.description, true)) {
      bad("description", "A description is plain text.");
    }
    if (!macro.steps.length) bad("steps", "A macro needs at least one step.");
    else if (macro.steps.length > LIMITS.steps) bad("steps", "A macro can hold at most " + LIMITS.steps + " steps.");
    macro.steps.forEach((item, index) => {
      const at = "steps[" + index + "]", number = index + 1;
      if (!item.command.trim()) bad(at + ".command", "Step " + number + " needs a command.");
      else if (item.command.length > LIMITS.command) {
        bad(at + ".command", "A command can be at most " + LIMITS.command + " characters.");
      } else if (hasControl(item.command)) {
        bad(at + ".command", "A command is one line of text.");
      }
      if (!Number.isInteger(item.delay_ms) || item.delay_ms < 0 || item.delay_ms > LIMITS.delay) {
        bad(at + ".delay_ms", "The wait is a whole number of milliseconds from 0 to 3,600,000.");
      }
      if (item.expected_response.length > LIMITS.expected) {
        bad(at + ".expected_response", "An expected reply can be at most " + LIMITS.expected + " characters.");
      } else if (hasControl(item.expected_response)) {
        bad(at + ".expected_response", "An expected reply is one line of text.");
      }
    });
    return found;
  }

  /* Keep the initial values for change detection. Even an untouched
   * recording counts as changed because it has never been saved. */
  const openForm = (entry, macro, recorded) => ({ entry: entry || null, base: clone(macro),
    draft: clone(macro), recorded: !!recorded });
  const importedForm = (macro, dangerous) => ({ ...openForm(null, macro),
    imported: { dangerous, target: undefined } });
  const isDirty = form => form.recorded || !!form.imported || !sameMacro(form.draft, form.base);

  const squash = name => String(name).toLowerCase().replace(/[\s_-]/g, "");
  /* The app writes one firmware several ways ("ghost-esp", "ghostesp", "ghost_esp"). */
  const sameFirmware = (a, b) => squash(a) === squash(b);

  function sortMacros(macros) {
    return macros.slice().sort((a, b) =>
      a.name.localeCompare(b.name, undefined, { sensitivity: "base" }) ||
      (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
  }
  /* An overwrite keeps its position in the list. */
  function withEntry(macros, entry, previousId) {
    return sortMacros(macros.filter(item => item.id !== entry.id && item.id !== previousId)
      .concat([entry]));
  }

  // A malformed reply must never replace an open draft.

  /** @returns {never} */
  function fail(what) { throw new Error("unexpected reply: " + what); }
  /* An unreadable reply yields null so the caller can keep the draft. */
  function attempt(read) {
    try { return read(); } catch (_) { return null; }
  }
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value)
    ? value : fail("not an object");
  const text = (value, what) => typeof value === "string" ? value : fail(what);
  const flag = (value, what) => typeof value === "boolean" ? value : fail(what);
  const count = (value, what) => Number.isInteger(value) && value >= 0 ? value : fail(what);
  const list = (value, what) => Array.isArray(value) ? value : fail(what);

  function parseEntry(data) {
    const entry = record(data);
    const id = text(entry.id, "id"), store = text(entry.store, "store");
    if (!/^(plain|secure):[^/\\.:]{1,200}$/.test(id) || id.slice(0, id.indexOf(":")) !== store) fail("id");
    if (!/^[0-9a-f]{64}$/.test(text(entry.revision, "revision"))) fail("revision");
    return Object.freeze({ id, store, revision: entry.revision, name: text(entry.name, "name"),
      description: text(entry.description, "description"),
      device_protocol: text(entry.device_protocol, "device_protocol"),
      steps: count(entry.steps, "steps"),
      variables: Object.freeze(list(entry.variables, "variables").map(name => text(name, "variable"))),
      dangerous: flag(entry.dangerous, "dangerous"), starter: flag(entry.starter, "starter") });
  }
  function parseMacro(data) {
    const macro = record(data);
    return { name: text(macro.name, "name"), description: text(macro.description, "description"),
      device_protocol: text(macro.device_protocol, "device_protocol"),
      steps: list(macro.steps, "steps").map(raw => {
        const item = record(raw);
        return { command: text(item.command, "command"), delay_ms: count(item.delay_ms, "delay_ms"),
          expected_response: text(item.expected_response, "expected_response") };
      }) };
  }
  function parseRecording(data) {
    if (data === null || data === undefined) return null;
    const recording = record(data);
    return { port: text(recording.port, "port"), steps: count(recording.steps, "steps"),
      dropped: count(recording.dropped, "dropped") };
  }
  function parseList(data) {
    const body = record(data), store = record(body.store);
    return { macros: sortMacros(list(body.macros, "macros").map(parseEntry)),
      skipped: list(body.skipped, "skipped").map(raw => {
        const item = record(raw);
        return { file: text(item.file, "file"), reason: text(item.reason, "reason") };
      }),
      store: { encrypting: flag(store.encrypting, "encrypting"), unlocked: flag(store.unlocked, "unlocked") },
      recording: parseRecording(body.recording),
      firmwares: list(body.firmwares, "firmwares").map(raw => {
        const item = record(raw);
        return { name: text(item.name, "name"), label: text(item.label, "label") };
      }) };
  }
  /* The firmware's commands for the picker. A malformed group or command is left out. */
  function parseCommands(data) {
    const groups = data && Array.isArray(data.groups) ? data.groups : [];
    return groups.map(group => ({
      category: group && typeof group.category === "string" ? group.category : "",
      commands: (group && Array.isArray(group.commands) ? group.commands : [])
        .filter(item => item && typeof item.command === "string" && item.command)
        .map(item => ({ command: item.command,
          label: typeof item.label === "string" && item.label ? item.label : item.command,
          danger: typeof item.danger === "string" ? item.danger : "" })),
    })).filter(group => group.commands.length);
  }
  /* Catalog and recording errors have a code for branching and
   * separate text to display, along with the affected field. */
  function parseRefusal(data) {
    const body = data && typeof data === "object" && !Array.isArray(data) ? data : {};
    const str = value => typeof value === "string" ? value : "";
    return { error: str(body.error), field: str(body.field), message: str(body.message) };
  }
  /* A refusal from the run route, where "error" is the sentence itself. */
  function parseRunRefusal(data, status) {
    const body = data && typeof data === "object" && !Array.isArray(data) ? data : {};
    const missing = Array.isArray(body.missing) && body.missing.length &&
      body.missing.every(name => typeof name === "string" && name) ? body.missing.slice() : null;
    const refusal = { message: typeof body.error === "string" ? body.error : "", missing,
      gated: body.gated === true };
    if (status === 403 && body.needs_confirm === true &&
        typeof body.label === "string" && body.label.trim() &&
        Array.isArray(body.changes) && body.changes.length &&
        body.changes.every(item => item && Number.isSafeInteger(item.n) && item.n >= 1 &&
          ["update", "reset", "join", "restart"].includes(item.change))) {
      return { ...refusal, changes: body.changes, label: body.label };
    }
    return refusal;
  }

  // Form labels distinguish unsaved imports and recordings from stored macros.

  const quoted = name => "“" + name + "”";
  const plural = (number, word) => number + " " + word + (number === 1 ? "" : "s");
  function formTitle(form) {
    if (form.entry) return "Editing " + quoted(form.entry.name);
    if (form.imported) return "Imported macro";
    return form.recorded ? "New macro from a recording" : "New macro";
  }
  function storeNote(store, form) {
    if (!store.encrypting) return "";
    if (form && form.entry) {
      return form.entry.store === "secure" ? "This macro is saved encrypted."
        : "This macro is a plain file. “Save as new” makes an encrypted copy.";
    }
    return store.unlocked ? "New macros are saved encrypted."
      : "“Encrypt saved macros” is on and the access gate is locked. Encrypted macros are " +
        "hidden, and a new macro cannot be saved until the gate is unlocked.";
  }
  function recordedText(steps, dropped) {
    return "Recorded " + plural(steps, "step") + ". Name the macro and save it." +
      (dropped ? " The recording was full at " + LIMITS.steps + " steps, so the last " +
        plural(dropped, "command") + " " + (dropped === 1 ? "was" : "were") + " left out." : "");
  }
  /* All fields in a step share one error location. */
  function fieldKey(field) {
    const inStep = /^steps\[(\d+)\](?:\.(\w+))?$/.exec(field);
    if (inStep) return "step-" + inStep[1];
    return { name: "name", description: "description", device_protocol: "firmware",
      steps: "steps" }[field] || "";
  }

  // Keep the editor separate from the list so refreshes preserve the draft.

  /* deps: fetch, csrf() (the token), parts (the card's own elements: body, count, device,
     consent, stop, tools, status), socket ({on}) or null, onGated(), notify(title, body).
     The buttons and notes go into parts.tools, above the list. The form goes into root. */
  function mount(doc, root, deps) {
    const parts = deps.parts;
    const state = { loaded: false, loading: true, failed: "", macros: [], skipped: [],
      store: { encrypting: false, unlocked: false }, firmwares: [], recording: null,
      devices: [], commands: Object.create(null) };
    let form = null;
    let busy = false;
    // Only the latest list request can replace the list. Opening another
    // form also invalidates any pending reply for the previous draft.
    const serial = { list: 0, form: 0 };
    let controls = {};          // field key -> { inputs: [...], error }
    let stepControls = [];      // per step: { command, up, down }
    let deviceSignature = null;

    function el(tag, props, ...children) {
      const node = doc.createElement(tag);
      for (const key of Object.keys(props || {})) {
        const value = props[key];
        if (key === "class") node.className = value;
        else if (key === "text") node.textContent = value;
        else if (key.slice(0, 2) === "on") node.addEventListener(key.slice(2), value);
        else if (key === "hidden" || key === "disabled" || key === "value" || key === "type" ||
          key === "id") node[key] = value;
        else node.setAttribute(key, value);
      }
      node.append(...children.filter(Boolean));
      return node;
    }
    const button = (label, cls, onclick, more) => el("button", { class: "btn " + (cls || ""),
      type: "button", text: label, onclick, ...(more || {}) });
    const chip = (label, cls) => el("span", { class: "chip macro-chip " + (cls || ""), text: label });

    function call(method, path, body, raw = false) {
      const headers = { "X-CSRF-Token": deps.csrf() || "" };
      const options = { method, headers, credentials: "same-origin" };
      if (body !== undefined) {
        headers["Content-Type"] = "application/json";
        options.body = raw ? body : JSON.stringify(body);
      }
      return deps.fetch(path, options).then(
        response => response.status === 204 ? { ok: true, status: 204, data: null }
          : response.json().then(data => data, () => null)
            .then(data => ({ ok: response.ok, status: response.status, data })),
        () => ({ ok: false, status: 0, data: null }));
    }
    const path = entry => "/api/macros/" + encodeURIComponent(entry.id);
    function reason(reply) {
      return reply.status === 0 ? NO_ANSWER : parseRefusal(reply.data).message || UNREADABLE;
    }
    /* An open form repeats the message beside its buttons. Only the
     * card's status line should announce it to screen readers. */
    let said = { message: "", isError: false };
    function showSaid(line) {
      line.textContent = said.message;
      line.className = "footnote macro-status" + (said.isError ? " macro-status-error" : "");
    }
    function say(message, isError) {
      said = { message: message || "", isError: !!isError };
      showSaid(parts.status);
      if (form) showSaid(formStatus);
    }
    function setBusy(on) { busy = on; importButton.disabled = on; refreshForm(); }

    // These controls share the lifetime of the card, across drafts.
    const newButton = button("New macro", "", () => leave(() => edit(openForm(null, blank(deviceFirmware())))));
    const fileInput = el("input", { type: "file", id: "macro-file", accept: ".json,application/json",
      hidden: true, onchange: importFile });
    const importButton = button("Import macro", "", () => fileInput.click());
    const recordButton = button("Record", "", startRecording);
    const reloadButton = button("Reload list", "", load);
    const speedSelect = el("select", { id: "macro-playback-speed" },
      ...["0.25", "0.5", "1", "2", "4", "10"].map(speed =>
        el("option", { value: speed, text: speed + "x" })));
    speedSelect.value = "1";
    const speedChoice = el("div", { class: "row" },
      el("label", { for: "macro-playback-speed", text: "Playback speed" }), speedSelect);
    const recordingText = el("span", { class: "macro-recording-text" });
    const keepButton = button("Stop and keep", "acc", () => leave(() => stopRecording(true)));
    const discardButton = button("Discard", "", () => stopRecording(false));
    const recordingBar = el("div", { class: "notebar macro-recording", hidden: true },
      recordingText, keepButton, discardButton);
    const storeLine = el("div", { class: "footnote macro-store", hidden: true });
    const skippedList = el("ul", { class: "macro-skipped-list" });
    const skippedSummary = el("summary", {});
    const skippedBox = el("details", { class: "footnote macro-skipped", hidden: true },
      skippedSummary, skippedList);
    const formHost = el("div", { class: "macro-form", hidden: true, role: "group",
      "aria-labelledby": "macro-form-title" });
    parts.tools.append(el("div", { class: "row macro-toolbar" }, newButton, importButton, fileInput,
      recordButton, reloadButton),
      speedChoice, recordingBar, storeLine, skippedBox);
    root.append(formHost);

    // Firmware compatibility follows the selected device.
    function deviceFirmware() {
      const device = state.devices.filter(item => item.port === parts.device.value)[0];
      return device && typeof device.firmware === "string" ? device.firmware : "";
    }
    function firmwareLabel(name) {
      if (!name) return "Any";
      const known = state.firmwares.filter(item => sameFirmware(item.name, name))[0];
      return known ? known.label : name;
    }
    function messageRow(message) {
      return el("tr", {}, el("td", { class: "off", colspan: "4", text: message }));
    }
    function renderList() {
      parts.count.textContent = state.loaded ? plural(state.macros.length, "macro") : "";
      if (!state.loaded) {
        parts.body.replaceChildren(messageRow(state.loading ? "Loading macros…"
          : "The macros could not be loaded. " + state.failed));
        return;
      }
      if (!state.macros.length) {
        parts.body.replaceChildren(messageRow("No macros yet. Press “New macro” to write one, " +
          "or “Record” to keep the commands you send to a device."));
        return;
      }
      parts.body.replaceChildren(...state.macros.map(entry => {
        const open = !!(form && form.entry && form.entry.id === entry.id);
        const firmware = firmwareLabel(entry.device_protocol);
        return el("tr", open ? { class: "on" } : {},
          el("td", {}, el("span", { class: "macro-name", text: entry.name }),
            entry.dangerous ? chip("transmits", "macro-chip-danger") : null,
            entry.store === "secure" ? chip("encrypted") : null,
            entry.starter ? chip("starter") : null,
            // Shown instead of the Firmware column where the page is too narrow for it.
            el("span", { class: "macro-row-firmware dim", text: firmware })),
          el("td", { class: "dim", text: firmware }),
          el("td", { class: "r", text: String(entry.steps) }),
          el("td", { class: "r macro-row-actions" },
            button("Play", "sm green", () => run(entry), { "aria-label": "Play " + quoted(entry.name) }),
            button("Edit", "sm", () => leave(() => openEntry(entry)),
              { "aria-label": "Edit " + quoted(entry.name) })));
      }));
    }
    function renderNotes() {
      const recording = state.recording;
      recordingBar.hidden = !recording;
      if (recording) {
        recordingText.textContent = "Recording what you send to " + recording.port + ": " +
          plural(recording.steps, "step") + " so far." +
          (recording.dropped ? " It is full, so later commands are left out." : "");
      }
      recordButton.disabled = !!recording;
      const note = storeNote(state.store, null);
      storeLine.hidden = !note;
      storeLine.textContent = note;
      skippedBox.hidden = !state.skipped.length;
      skippedSummary.textContent = plural(state.skipped.length, "file") +
        " in the macros folder " + (state.skipped.length === 1 ? "was" : "were") + " left out";
      skippedList.replaceChildren(...state.skipped.map(item =>
        el("li", { text: item.file + ": " + item.reason })));
    }
    function renderAll() { renderList(); renderNotes(); renderForm(); }
    /* Refreshing the list must preserve the open form's inputs and focus. */
    function renderAround() {
      renderList();
      renderNotes();
      if (form) { firmwareOptions(); destinationOptions(); refreshForm(); }
    }

    function load() {
      const asked = ++serial.list;
      state.loading = true;
      if (!state.loaded) renderList();
      return call("GET", "/api/macros").then(reply => {
        if (asked !== serial.list) return;
        state.loading = false;
        const got = reply.ok ? attempt(() => parseList(reply.data)) : null;
        if (!got) {
          state.loaded = false;
          state.failed = reply.ok ? UNREADABLE : reason(reply);
          renderAround();
          say("The macros could not be loaded. " + state.failed, true);
          return;
        }
        Object.assign(state, got, { loaded: true, failed: "" });
        renderAround();
      });
    }

    // Placeholder entry and discard confirmation share focus handling.
    function ask(options) {
      const before = doc.activeElement;
      const fields = (options.fields || []).map((name, index) => {
        const input = el("input", { class: "field mono", type: "text", id: "macro-value-" + index,
          maxlength: String(LIMITS.value), autocomplete: "off", spellcheck: "false", value: "" });
        return { name, input, row: el("div", { class: "macro-field" },
          el("label", { for: "macro-value-" + index, text: name }), input) };
      });
      const error = el("div", { class: "macro-error", id: "macro-dialog-error", role: "alert" });
      const yes = button(options.action, options.danger ? "danger" : "acc", submit);
      const no = button(options.cancel || "Cancel", "", () => finish(false));
      const box = el("dialog", { class: "macro-dialog", "aria-labelledby": "macro-dialog-title",
        "aria-describedby": "macro-dialog-text",
        oncancel: event => { event.preventDefault(); finish(false); },
        onkeydown: event => {
          if (event.key === "Enter" && fields.some(field => field.input === event.target)) {
            event.preventDefault();
            submit();
          }
        } },
        el("h3", { id: "macro-dialog-title", text: options.title }),
        el("div", { id: "macro-dialog-text" },
          ...options.lines.map(line => el("div", { text: line }))),
        ...fields.map(field => field.row), error,
        el("div", { class: "row macro-buttons" }, no, yes));
      let done = false;
      function finish(accepted, values) {
        if (done) return;
        done = true;
        if (box.close && box.open) box.close();
        box.remove();
        if (before && before.focus) before.focus();
        if (accepted) options.onYes(values);
        else if (options.onNo) options.onNo();
      }
      function submit() {
        const values = {};
        let firstEmpty = null;
        for (const field of fields) {
          const value = field.input.value.trim();
          if (value) field.input.removeAttribute("aria-invalid");
          else {
            field.input.setAttribute("aria-invalid", "true");
            firstEmpty = firstEmpty || field.input;
          }
          values[field.name] = value;
        }
        if (firstEmpty) {
          error.textContent = "Every value is needed. Nothing was sent.";
          firstEmpty.focus();
          return;
        }
        finish(true, values);
      }
      root.append(box);
      if (box.showModal) box.showModal();
      else box.setAttribute("open", "");
      (fields.length ? fields[0].input : no).focus();
    }
    /* Defer navigation until the user agrees to discard a modified
     * draft. An unchanged form needs no confirmation. */
    function leave(next) {
      if (!form || !isDirty(form)) { next(); return; }
      ask({ title: "Discard unsaved changes?",
        lines: [(form.entry ? quoted(form.entry.name) : "The new macro") +
          " has changes that are not saved."],
        action: "Discard changes", cancel: "Keep editing", danger: true, onYes: next });
    }

    // The server may request additional placeholder values at run time.
    function askValues(entry, names, values, then) {
      ask({ title: "Values for " + quoted(entry.name),
        lines: ["Nothing is sent until every value is filled in."], fields: names,
        action: "Run", onYes: filled => then({ ...values, ...filled }),
        onNo: () => say("Not run: " + quoted(entry.name) + " needs a value for " +
          names.join(", ") + ".", true) });
    }
    const starting = new Set();
    function run(entry, values, chosenSpeed) {
      const port = parts.device.value;
      if (!port) { say("Select a connected device first.", true); return; }
      const speed = chosenSpeed || Number(speedSelect.value);
      const given = values || {};
      const needed = entry.variables.filter(name => !String(given[name] || "").trim());
      if (needed.length) { askValues(entry, needed, given, filled => run(entry, filled, speed)); return; }
      postRun(entry, { id: entry.id, port, variables: given,
        consent: !!parts.consent.checked, ...(speed === 1 ? {} : { speed }) });
    }
    function postRun(entry, body) {
      const { port, speed = 1 } = body;
      if (starting.has(port)) {
        say("Still waiting for the answer to the last Play on " + port + ". Nothing more was sent.");
        return;
      }
      starting.add(port);
      say("Starting " + quoted(entry.name) + "…");
      call("POST", "/api/macros/run", body).then(reply => {
        starting.delete(port);
        if (reply.status === 202 && reply.data && reply.data.status === "started") {
          say("Started " + quoted(entry.name) + " on " + port +
            (speed === 1 ? "." : " at " + speed + "x playback speed."));
          return;
        }
        const refusal = parseRunRefusal(reply.data, reply.status);
        if (reply.status === 503 && refusal.message.trim()) {
          say(refusal.message, true);
          return;
        }
        if (reply.status < 400 || reply.status >= 500) {
          say("The macro may have started. Check the board before playing it again.", true);
          return;
        }
        if (body.confirm && reply.status === 403) {
          say("The macro or the board changed since it was reviewed. Nothing was sent. Play it again.", true);
          return;
        }
        if (refusal.changes) {
          say(refusal.message);
          ask({ title: "Run " + quoted(entry.name) + "?",
            lines: ["On " + port + " at " + speed + "x playback speed.", ...refusal.label.split("\n")],
            action: "Run macro", danger: true,
            onYes: () => postRun(entry, { ...body, confirm: true, changes: refusal.changes }),
            onNo: () => say("Canceled. Nothing was sent.") });
          return;
        }
        if (!body.confirm && refusal.missing) {
          askValues(entry, refusal.missing, body.variables, filled => run(entry, filled, speed));
          return;
        }
        say(refusal.message || "The macro did not start (" + reply.status + ").", true);
        if (refusal.gated) deps.onGated();
        if (reply.status === 404) load();
      });
    }
    parts.stop.addEventListener("click", () => {
      call("POST", "/api/macros/stop", {}).then(reply => {
        say(reply.ok ? "Stopping…" : "The stop request did not complete.", !reply.ok);
      });
    });

    // Starting a recording replaces the draft and requires the same discard check.
    function startRecording() {
      const port = parts.device.value;
      if (!port) { say("Select a connected device to record from.", true); return; }
      leave(() => call("POST", "/api/macros/record/start", { port }).then(reply => {
        const recording = attempt(() => parseRecording(reply.data && reply.data.recording));
        if (!recording) { say(reason(reply), true); return; }
        state.recording = recording;
        serial.form++;
        form = null;
        renderAll();
        say(reply.ok ? "Recording. Send commands to " + recording.port + " from the Console or " +
          "the Terminal, then press “Stop and keep”." : reason(reply), !reply.ok);
        keepButton.focus();
      }));
    }
    function stopRecording(keep) {
      const port = state.recording ? state.recording.port : "the device";
      call("POST", "/api/macros/record/stop", {}).then(reply => {
        if (reply.status === 0) { say(NO_ANSWER, true); return; }
        state.recording = null;
        const got = reply.ok ? attempt(() => ({ macro: parseMacro(reply.data.macro),
          dropped: count(reply.data.dropped, "dropped") })) : null;
        renderAround();
        if (!got) {
          say(reply.ok ? UNREADABLE : reason(reply), true);
        } else if (!keep) {
          say("The recording was discarded.");
        } else if (!got.macro.steps.length) {
          say("Nothing was sent to " + port + " while recording, so there is nothing to keep.");
        } else {
          edit(openForm(null, got.macro, true));
          say(recordedText(got.macro.steps.length, got.dropped));
          return;
        }
        newButton.focus();
      });
    }

    // An import opens a draft for review without saving or running it.
    function importFile() {
      const file = fileInput.files[0];
      fileInput.value = "";
      if (!file || busy) return;
      const asked = ++serial.form;
      if (file.size > 256 * 1024) {
        say("Choose a macro JSON file no larger than 256 KiB.", true);
        return;
      }
      call("POST", "/api/macros/import", file, true).then(reply => {
        if (asked !== serial.form || busy) return;
        const opened = reply.ok ? attempt(() =>
          importedForm(parseMacro(reply.data.macro), flag(reply.data.dangerous, "dangerous"))) : null;
        if (!opened) { say(reply.ok ? UNREADABLE : reason(reply), true); return; }
        leave(() => {
          if (asked !== serial.form) return;
          edit(opened);
          say("Review the steps and choose a destination. Nothing has been saved or run.");
        });
      });
    }
    function edit(next) {
      serial.form++;
      form = next;
      said = { message: "", isError: false };
      showSaid(parts.status);
      renderList();
      renderForm();
      controls.name.inputs[0].focus();
    }
    function openEntry(entry) {
      const asked = ++serial.form;
      call("GET", path(entry)).then(reply => {
        if (asked !== serial.form) return;
        const opened = reply.ok ? attempt(() =>
          openForm(parseEntry(reply.data.entry), parseMacro(reply.data.macro))) : null;
        if (!opened) {
          say(reply.ok ? UNREADABLE : reason(reply), true);
          if (reply.status === 404) load();
          return;
        }
        state.macros = withEntry(state.macros, opened.entry, entry.id);
        edit(opened);
        say("");
      });
    }
    function closeForm() {
      serial.form++;
      form = null;
      renderList();
      renderForm();
      newButton.focus();
    }

    function clearError(key) {
      const control = controls[key];
      if (!control || !control.error.textContent) return;
      control.error.textContent = "";
      for (const input of control.inputs) input.removeAttribute("aria-invalid");
    }
    function touched(key) { clearError(key); refreshForm(); }
    /* Give focus to the first invalid field even when several need correction. */
    function showProblems(found) {
      let first = null;
      const perKey = {};
      for (const item of found) {
        const key = fieldKey(item.field);
        const control = controls[key];
        if (!control) continue;
        (perKey[key] = perKey[key] || []).push(item.message);
        const tail = /\.(\w+)$/.exec(item.field);
        const input = (tail && control.byField[tail[1]]) || control.inputs[0];
        if (!control.whole) input.setAttribute("aria-invalid", "true");
        first = first || input;
      }
      for (const key of Object.keys(perKey)) controls[key].error.textContent = perKey[key].join(" ");
      if (first) first.focus();
      return !!first;
    }

    function save(asNew) {
      if (!form || busy) return;
      const target = form.imported ? form.imported.target : (asNew ? null : form.entry);
      if (target === undefined) { destination.focus(); return; }
      const macro = payload(form.draft);
      if (form.imported && target) macro.name = target.name;
      const found = problems(macro);
      if (found.length) {
        showProblems(found);
        say("Nothing was saved. " + plural(found.length, "field") + " need" +
          (found.length === 1 ? "s" : "") + " fixing.", true);
        return;
      }
      const saving = form;
      if (saving.imported && target) {
        ask({ title: "Replace this macro?", lines: [quoted(target.name) +
          " will keep its name and " + (target.store === "secure" ? "encrypted" : "plain") +
          " storage. Its steps and other details will be replaced."],
          action: "Replace macro", danger: true, onYes: () => {
            if (form === saving && saving.imported.target === target && !busy) saveTo(target, macro);
          } });
      } else saveTo(target, macro);
    }
    function saveTo(target, macro) {
      const saving = form, creating = !target;
      serial.form++;
      setBusy(true);
      say("Saving…");
      (creating ? call("POST", "/api/macros", { macro })
        : call("PUT", path(target), { macro, revision: target.revision })
      ).then(reply => {
        setBusy(false);
        const entry = reply.ok ? attempt(() => parseEntry(reply.data.entry)) : null;
        if (entry) state.macros = withEntry(state.macros, entry, creating ? null : target.id);
        if (form !== saving) { renderAround(); return; }   // the form moved on: the list still has it
        if (!entry) {
          const refusal = parseRefusal(reply.data);
          if (refusal.field) showProblems([{ field: refusal.field, message: refusal.message }]);
          say(reply.ok ? UNREADABLE : refusal.error === "changed_elsewhere" && !saving.imported
            ? "This macro was changed somewhere else after you opened it, so nothing was " +
              "saved. “Revert” loads that version. “Save as new” keeps yours as another macro."
            : reason(reply), true);
          if (reply.ok || reply.status === 404) load();
          return;
        }
        form = openForm(entry, macro);
        renderAll();
        saveButton.focus();
        say(creating ? "Saved " + quoted(entry.name) + " as a new macro."
          : "Saved " + quoted(entry.name) + ".");
      });
    }
    function revert() {
      if (!form || !isDirty(form)) return;
      const entry = form.entry;
      ask({ title: "Discard your changes?",
        lines: [entry ? quoted(entry.name) + " goes back to the saved macro."
          : "The form goes back to how it started."],
        action: "Discard changes", cancel: "Keep editing", danger: true,
        onYes: () => {
          if (entry) { openEntry(entry); return; }
          edit(form.imported ? importedForm(form.base, form.imported.dangerous)
            : openForm(null, form.base, form.recorded));
        } });
    }
    function remove() {
      if (!form || !form.entry || busy) return;
      const entry = form.entry;
      ask({ title: "Delete this macro?",
        lines: [quoted(entry.name), "The macro is removed from this computer. This cannot be undone."],
        action: "Delete macro", danger: true,
        onYes: () => {
          setBusy(true);
          call("DELETE", path(entry), { revision: entry.revision }).then(reply => {
            setBusy(false);
            if (reply.ok || reply.status === 404) {
              state.macros = state.macros.filter(item => item.id !== entry.id);
              if (form && form.entry && form.entry.id === entry.id) form = null;
              renderAll();
              newButton.focus();
              say(reply.ok ? "Deleted " + quoted(entry.name) + "."
                : quoted(entry.name) + " was already gone.");
              return;
            }
            say(reason(reply), true);
          });
        } });
    }

    // These references expire whenever renderForm replaces the inputs.
    let title, dirtyMark, firmwareSelect, stepList, stepCount, variablesLine, formNote,
      saveButton, saveAsButton, revertButton, deleteButton, addButton, picker, pickButton,
      formStatus, destination;

    function field(key, label, control, hint) {
      const error = el("div", { class: "macro-error", id: "macro-" + key + "-error" });
      control.setAttribute("aria-describedby", "macro-" + key + "-error");
      controls[key] = { inputs: [control], error, byField: {} };
      return el("div", { class: "macro-field macro-field-" + key },
        el("label", { for: control.id, text: label }), control,
        hint ? el("div", { class: "footnote", text: hint }) : null, error);
    }
    function firmwareOptions() {
      const current = form.draft.device_protocol;
      const options = [el("option", { value: "", text: "Any firmware" })];
      let selected = "";
      for (const item of state.firmwares) {
        options.push(el("option", { value: item.name, text: item.label }));
        if (current && sameFirmware(item.name, current)) selected = item.name;
      }
      if (current && !selected) {
        options.push(el("option", { value: current, text: current }));
        selected = current;
      }
      firmwareSelect.replaceChildren(...options);
      firmwareSelect.value = selected;
    }
    function destinationOptions() {
      if (!form.imported) return;
      const { target } = form.imported;
      const entries = state.loaded ? state.macros : [];
      destination.replaceChildren(el("option", { value: "", text: "Choose a destination" }),
        el("option", { value: "new", text: "New catalog entry" }),
        ...entries.map((entry, index) => el("option", { value: String(index),
          text: "Replace " + quoted(entry.name) + (entry.store === "secure" ? " (encrypted)" : " (plain)") })));
      if (!target) {
        destination.value = target === null ? "new" : "";
        return;
      }
      const index = entries.findIndex(item => item.id === target.id && item.revision === target.revision);
      if (index === -1) form.imported.target = undefined;
      destination.value = index === -1 ? "" : String(index);
    }
    function fillPicker() {
      const firmware = form ? form.draft.device_protocol : "";
      const groups = state.commands[squash(firmware)] || [];
      picker.replaceChildren(el("option", { value: "", text: !firmware
        ? "Choose a firmware to pick from its commands"
        : groups.length ? "Pick a command…" : "This firmware lists no commands" }),
      ...groups.map(group => el("optgroup", { label: group.category },
        ...group.commands.map(item => el("option", { value: item.command,
          text: item.label === item.command ? item.command : item.label + "  (" + item.command + ")" })))));
      picker.value = "";
      picker.disabled = !groups.length;
      pickButton.disabled = true;
    }
    function loadCommands() {
      const current = form.draft.device_protocol, key = squash(current);
      fillPicker();
      const known = state.firmwares.find(item => sameFirmware(item.name, current));
      const firmware = known && (form.imported ? known.name : current);
      if (!firmware || state.commands[key]) return;
      call("GET", "/api/quick-commands?firmware=" + encodeURIComponent(firmware)).then(reply => {
        state.commands[key] = reply.ok ? parseCommands(reply.data) : [];
        if (form && squash(form.draft.device_protocol) === key) fillPicker();
      });
    }

    function missionPreview() {
      const choices = new WeakMap();
      const devices = ["A", "B", "C", "D"].map(id => [id, "Device " + id]);
      const connected = new Set(["A"]);
      const conditions = [
        ["always", "Always"],
        ["device_connected", "If device is connected"],
        ["previous_success", "If an earlier step succeeds"],
      ];
      const summary = el("p", { id: "macro-plan-summary", role: "status" });
      const list = el("div", {});
      let rows = [];

      function updatePreview() {
        let active = 0;
        for (const { choice, result } of rows) {
          if (choice.condition === "device_connected" && !connected.has(choice.device)) {
            result.textContent = "Skipped because device " + choice.device + " is disconnected.";
          } else if (choice.condition === "previous_success" && !active) {
            result.textContent = "Skipped because no earlier step would run.";
          } else {
            result.textContent = "Would run";
            active++;
          }
        }
        summary.textContent = active + " would run · " + (rows.length - active) + " skipped";
      }

      function setSteps(steps) {
        rows = steps.map((item, index) => {
          if (!choices.has(item)) choices.set(item, { device: "A", condition: "always" });
          const choice = choices.get(item);
          const id = "macro-plan-" + index;
          const label = "Step " + (index + 1);
          function planSelect(key, options) {
            const control = el("select", { class: "field", id: id + "-" + key,
              "aria-label": label + " " + key, "aria-describedby": id + "-result", onchange: event => {
                choice[key] = event.target.value;
                updatePreview();
              } }, ...options.map(([value, text]) => el("option", { value, text })));
            control.value = choice[key];
            return control;
          }
          const result = el("span", { id: id + "-result" });
          const row = el("div", { class: "row" }, el("strong", { text: label }),
            planSelect("device", devices), planSelect("condition", conditions), result);
          return { row, choice, result };
        });
        list.replaceChildren(...rows.map(item => item.row));
        updatePreview();
      }

      const toggles = devices.map(([device, label]) => {
        const box = el("input", { type: "checkbox", id: "macro-plan-connected-" + device,
          onchange: () => {
            if (box.checked) connected.add(device);
            else connected.delete(device);
            updatePreview();
          } });
        box.checked = connected.has(device);
        return el("label", {}, box, el("span", { text: label }));
      });
      const panel = el("details", {}, el("summary", { text: "Offline mission preview" }),
        el("p", { class: "footnote", text: "This simulation sends nothing. Save and Play ignore " +
          "these choices. The preview assumes each step that would run succeeds." }),
        el("div", { class: "row" }, el("strong", { text: "Simulated connections" }), ...toggles),
        summary, list);
      return { panel, setSteps };
    }

    function stepRow(item, index) {
      const number = index + 1, key = "step-" + index, id = "macro-step-" + index;
      const describe = id + "-error";
      const input = (suffix, label, cls, props, onvalue) => el("input", { class: cls,
        id: id + "-" + suffix, "aria-label": "Step " + number + " " + label,
        "aria-describedby": describe, autocomplete: "off", spellcheck: "false", ...props,
        oninput: event => { onvalue(event.target.value); touched(key); } });
      const command = input("command", "command", "field mono", { type: "text",
        maxlength: String(LIMITS.command), value: item.command }, value => { item.command = value; });
      const delay = input("delay", "wait before sending, in milliseconds", "field", {
        type: "number", min: "0", max: String(LIMITS.delay), step: "1", inputmode: "numeric",
        value: String(item.delay_ms) }, value => {
        item.delay_ms = value.trim() === "" ? 0 : Number(value);
      });
      const expected = input("expected", "expected reply", "field mono", { type: "text",
        maxlength: String(LIMITS.expected), value: item.expected_response },
      value => { item.expected_response = value; });
      const steps = () => form.draft.steps;
      const up = button("Up", "sm", () => restep(moveStep(steps(), index, -1), index - 1, "up"),
        { "aria-label": "Move step " + number + " up", disabled: index === 0 });
      const down = button("Down", "sm", () => restep(moveStep(steps(), index, 1), index + 1, "down"),
        { "aria-label": "Move step " + number + " down", disabled: index === steps().length - 1 });
      const insert = button("Insert below", "sm",
        () => restep(insertStep(steps(), index + 1), index + 1, "command"),
        { "aria-label": "Insert below step " + number,
          disabled: steps().length >= LIMITS.steps });
      const removeButton = button("Remove", "sm danger",
        () => restep(removeStep(steps(), index), Math.min(index, steps().length - 2), "command"),
        { "aria-label": "Remove step " + number, disabled: steps().length === 1 });
      const error = el("div", { class: "macro-error", id: describe });
      controls[key] = { inputs: [command, delay, expected], error,
        byField: { command, delay_ms: delay, expected_response: expected } };
      stepControls[index] = { command, up, down };
      const cell = (suffix, label, control) => el("div", { class: "macro-step-" + suffix },
        el("label", { for: id + "-" + suffix, text: label }), control);
      return el("li", { class: "macro-step" },
        el("span", { class: "macro-step-number", "aria-hidden": "true", text: number + "." }),
        cell("command", "Command", command), cell("delay", "Wait (ms)", delay),
        cell("expected", "Expect in reply", expected),
        el("div", { class: "macro-step-buttons" }, up, down, insert, removeButton), error);
    }
    function renderSteps() {
      for (const key of Object.keys(controls)) if (key.slice(0, 5) === "step-") delete controls[key];
      stepControls = [];
      stepList.replaceChildren(...form.draft.steps.map(stepRow));
      form.preview.setSteps(form.draft.steps);
    }
    /* Rebuilding the step rows would otherwise lose keyboard focus. */
    function restep(next, index, what) {
      if (next === form.draft.steps) return;
      form.draft.steps = next;
      renderSteps();
      clearError("steps");
      refreshForm();
      const at = stepControls[Math.max(0, Math.min(index, stepControls.length - 1))];
      const wanted = at[what];
      // A step moved to an end has that button disabled, so the other one takes the focus.
      (wanted.disabled ? (what === "up" ? at.down : at.up) : wanted).focus();
    }

    function renderForm() {
      formHost.hidden = !form;
      controls = {};
      stepControls = [];
      if (!form) { formHost.replaceChildren(); return; }
      const draft = form.draft;
      if (!form.preview) form.preview = missionPreview();
      title = el("h4", { class: "macro-form-title", id: "macro-form-title" });
      dirtyMark = chip("unsaved changes", "macro-chip-dirty");
      const name = el("input", { class: "field", id: "macro-name", type: "text",
        maxlength: String(LIMITS.name), autocomplete: "off", value: draft.name,
        oninput: event => { draft.name = event.target.value; touched("name"); } });
      firmwareSelect = el("select", { class: "field", id: "macro-firmware",
        onchange: event => {
          draft.device_protocol = event.target.value;
          touched("firmware");
          loadCommands();
        } });
      const description = el("textarea", { class: "field", id: "macro-description", rows: "2",
        maxlength: String(LIMITS.description),
        oninput: event => { draft.description = event.target.value; touched("description"); } });
      description.value = draft.description;
      stepList = el("ol", { class: "macro-steps", id: "macro-steps", "aria-labelledby": "macro-steps-title" });
      stepCount = el("span", { class: "dim" });
      const stepsError = el("div", { class: "macro-error", id: "macro-steps-error" });
      addButton = button("Add step", "", () =>
        restep(insertStep(form.draft.steps, form.draft.steps.length), form.draft.steps.length, "command"));
      picker = el("select", { class: "field", id: "macro-picker", "aria-label": "Commands of the firmware",
        onchange: () => { pickButton.disabled = !picker.value; } });
      pickButton = button("Add command", "", () => {
        const picked = picker.value, steps = form.draft.steps, last = steps.length - 1;
        if (!picked) return;
        picker.value = "";
        pickButton.disabled = true;
        if (!steps[last].command.trim()) {
          steps[last].command = picked;
          restep(steps.slice(), last, "command");
        } else if (steps.length < LIMITS.steps) {
          restep(insertStep(steps, steps.length, step(picked)), steps.length, "command");
        }
      });
      variablesLine = el("div", { class: "footnote", id: "macro-variables" });
      formNote = el("div", { class: "footnote macro-store" });
      formStatus = el("div", { "aria-hidden": "true" });
      saveButton = button("Save", "acc", () => save(false));
      saveAsButton = button("Save as new", "", () => save(true));
      revertButton = button("Revert", "", revert);
      deleteButton = button("Delete", "danger", remove);
      const nameField = field("name", "Name", name);
      const firmwareField = field("firmware", "Firmware", firmwareSelect);
      const descriptionField = field("description", "Description", description);
      destination = form.imported && el("select", { class: "field", id: "macro-destination",
        onchange: () => {
          const value = destination.value;
          form.imported.target = value === "new" ? null : value === "" ? undefined : state.macros[Number(value)];
          refreshForm();
        } });
      // The steps as a whole have no input of their own: the error goes under the list.
      controls.steps = { inputs: [addButton], error: stepsError, byField: {}, whole: true };
      formHost.replaceChildren(
        el("div", { class: "row macro-form-head" }, title, dirtyMark,
          form.imported && form.imported.dangerous ? chip("Imported steps may transmit", "macro-chip-danger") : null),
        el("div", { class: "macro-fields" }, nameField, firmwareField, descriptionField),
        el("div", { class: "row macro-steps-head" },
          el("h4", { id: "macro-steps-title", text: "Steps" }), stepCount),
        el("div", { class: "macro-step macro-step-labels", "aria-hidden": "true" },
          el("span", { class: "macro-step-number" }),
          el("span", { class: "macro-step-command", text: "Command" }),
          el("span", { class: "macro-step-delay", text: "Wait (ms)" }),
          el("span", { class: "macro-step-expected", text: "Expect in reply" }),
          el("span", { class: "macro-step-buttons" })),
        stepList, stepsError,
        el("div", { class: "row macro-add" }, addButton, picker, pickButton),
        variablesLine,
        el("div", { class: "footnote", text: "“Wait” is the pause before a step is sent. " +
          "“Expect in reply” is optional: a pattern the board's answer must contain within " +
          "two seconds, or the macro stops at that step." }),
        form.preview.panel,
        ...(destination ? [field("destination", "Save to", destination)] : []),
        formNote,
        el("div", { class: "row macro-buttons" }, saveButton, saveAsButton, revertButton,
          deleteButton, button("Close", "", () => leave(closeForm))),
        formStatus);
      showSaid(formStatus);
      firmwareOptions();
      destinationOptions();
      renderSteps();
      loadCommands();
      refreshForm();
    }
    /* Typing must update the form controls without replacing the active input. */
    function refreshForm() {
      if (!form) return;
      const dirty = isDirty(form), steps = form.draft.steps;
      title.textContent = formTitle(form);
      dirtyMark.hidden = !dirty;
      stepCount.textContent = steps.length + " of " + LIMITS.steps;
      const names = variablesOf(steps);
      variablesLine.textContent = names.length
        ? "Asked for each time it runs: " + names.join(", ") + "."
        : "Write {{NAME}} in a command to be asked for a value each time the macro runs.";
      formNote.textContent = storeNote(state.store, form);
      if (form.imported) {
        const target = form.imported.target;
        const name = controls.name.inputs[0];
        name.disabled = !!target;
        if (target || name.value !== form.draft.name) name.value = target ? target.name : form.draft.name;
        destination.disabled = busy;
        if (target) formNote.textContent = "Replacement keeps the existing name and storage.";
      }
      formNote.hidden = !formNote.textContent;
      saveButton.disabled = busy || (!!form.entry && !dirty) || (!!form.imported && form.imported.target === undefined);
      saveAsButton.hidden = !form.entry;
      saveAsButton.disabled = busy;
      revertButton.disabled = busy || !dirty;
      deleteButton.hidden = !form.entry;
      deleteButton.disabled = busy;
      addButton.disabled = steps.length >= LIMITS.steps;
    }

    // Device refreshes can arrive while the user is choosing a port.
    function setDevices(devices) {
      state.devices = (Array.isArray(devices) ? devices : []).filter(item => item && item.connected &&
        typeof item.port === "string");
      const labels = state.devices.map(item =>
        [item.port, item.port + " · " + (item.firmware || item.name || "device")]);
      // Rebuilt only when it changed, so a dropdown the user has open stays open.
      const signature = JSON.stringify(labels);
      if (signature === deviceSignature) return;
      deviceSignature = signature;
      const chosen = parts.device.value;
      parts.device.replaceChildren(...(labels.length
        ? labels.map(pair => el("option", { value: pair[0], text: pair[1] }))
        : [el("option", { value: "", text: "no connected device" })]));
      parts.device.value = labels.some(pair => pair[0] === chosen) ? chosen
        : labels.length ? labels[0][0] : "";
      renderNotes();
    }
    parts.device.addEventListener("change", renderNotes);
    if (deps.socket) {
      deps.socket.on("macro_recording", data => {
        try { state.recording = parseRecording(data); } catch (_) { return; }
        renderNotes();
      });
      deps.socket.on("macro_progress", data => {
        const info = data || {};
        say("Step " + info.step + " of " + info.total + (info.message ? ": " + info.message : ""));
      });
      deps.socket.on("macro_done", data => {
        const info = data || {};
        say((info.success ? "Finished: " : "Stopped: ") + (info.message || (info.success ? "done" : "failed")),
          !info.success);
        deps.notify(info.success ? "Macro finished" : "Macro stopped",
          (info.macro || "macro") + (info.message ? ": " + info.message : ""));
      });
    }

    renderAll();
    return { load, setDevices, isDirty: () => !!form && isDirty(form) };
  }

  return { LIMITS, NO_ANSWER, UNREADABLE, step, blank, clone, payload, sameMacro, insertStep,
    removeStep, moveStep, variablesOf, targetInputs, problems, openForm, isDirty, sameFirmware, sortMacros,
    withEntry, parseEntry, parseMacro, parseRecording, parseList, parseCommands, parseRefusal,
    parseRunRefusal, formTitle, storeNote, recordedText, fieldKey, mount };
});
