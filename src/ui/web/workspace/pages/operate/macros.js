(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("../../kit/run-bar.js"));
  else root.CCMacros = factory(root.CCRunBar);
})(globalThis, function (runBar) {
  "use strict";

  const speeds = [0.25, 0.5, 1, 2, 4, 10];
  const line = value => typeof value === "string" && value.length <= 256 && !/[\x00-\x1f\x7f]/.test(value);
  const step = (command = "") => ({ command, delay_ms: 0, expected_response: "" });
  const identity = entry => ({ id: entry?.id || "", revision: entry?.revision || "" });

  function names(steps) {
    const found = new Set();
    for (const item of steps) {
      for (const match of item.command.matchAll(/\{\{([\p{L}\p{N}_]+)\}\}/gu)) found.add(match[1]);
    }
    return [...found];
  }

  function problem(draft) {
    if (!line(draft.name) || !draft.name.trim() || draft.name.trim().length > 64) return "Enter a name of 1 to 64 characters.";
    if (typeof draft.description !== "string" || draft.description.length > 512 ||
        /[\x00-\x08\x0b-\x1f\x7f]/.test(draft.description)) return "Check the description (512 characters maximum).";
    if (!line(draft.device_protocol) || draft.device_protocol.length > 64) return "Choose a firmware.";
    if (!Array.isArray(draft.steps) || !draft.steps.length || draft.steps.length > 128) return "Use 1 to 128 steps.";
    for (const [i, item] of draft.steps.entries()) {
      const prefix = "Step " + (i + 1) + " · ";
      if (!line(item?.command) || !item.command.trim()) return prefix + "Enter a command of 1 to 256 characters.";
      if (!Number.isInteger(item.delay_ms) || item.delay_ms < 0 || item.delay_ms > 3600000) {
        return prefix + "Wait must be a whole number from 0 to 3,600,000 ms.";
      }
      if (!line(item.expected_response)) return prefix + "Use one line of up to 256 characters for the reply.";
    }
    return "";
  }

  function classify(evidence) {
    const risk = evidence?.dangerClass ?? (evidence?.dangerous === true ? "TX" :
      evidence?.dangerous === false ? "READ" : null);
    if (evidence?.danger) {
      if (risk !== "TX") return null;
      return evidence.danger === "lab-only" ? "macros.lab" :
        evidence.danger === "illegal-tx" ? "macros.restricted" : null;
    }
    if (evidence?.dangerous && risk !== "TX") return null;
    return ["READ", "TX", "WRITES", "ERASES"].includes(risk) ? "macros." + risk.toLowerCase() : null;
  }

  function preview(choices, connected) {
    let count = 0;
    return choices.map(({ device, condition }) => {
      if (condition === "device_connected" && !connected.has(device)) return "Skipped · Device " + device + " disconnected";
      if (condition === "previous_success" && !count) return "Skipped · No earlier step would run";
      count++;
      return "Would run";
    });
  }

  function outcome(body, total) {
    const within = n => Number.isInteger(n) && n >= 0 && n <= total;
    const at = within(body?.step) && body.step ? body.step : null;
    const sent = within(body?.sent) ? body.sent : null;
    const prefix = at ? "Step " + at + " of " + total + " · " : "";
    const unknown = { state: "state unknown", text: "State unknown. Check the device before retrying.", sent };
    if (!body || (body.total != null && body.total !== total)) return unknown;
    if (body.disposition === "delivery_uncertain") {
      return { state: "failed", sent, uncertain: true, text: prefix + "Uncertain write. The step may have reached the device. " +
        (at && at < total ? (total - at) + (at + 1 === total ? " later step" : " later steps") +
          " not sent. " : "") + "Check the device before replay." };
    }
    const failure = {
      definitely_not_written: "Refused. This step was not sent.",
      reply_mismatch: "Reply did not match. Playback stopped.",
      reply_unreadable: "Reply unreadable. Playback stopped.",
      gated: "Access gate active. Check Inventory.",
      busy: "Device busy. Check its current owner.",
      denied: "Access denied. Check your role.",
    };
    if (Object.hasOwn(failure, body.disposition)) return { state: "failed", text: prefix + failure[body.disposition], sent };
    const messages = {
      accepted: "Accepted", running: "Running", stopping: "Stopping · Stop unconfirmed",
      interrupted: "Interrupted. Check the device before replay.", failed: "Failed. Check the device.",
      completed: body.verified === true ? "Completed · Reply checks passed. Device action unconfirmed." :
        "Completed · Device response unverified.",
    };
    return Object.hasOwn(messages, body.state) ?
      { state: body.state, text: prefix + messages[body.state], sent } : unknown;
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const { documentId } = context;
    const life = new AbortController();
    let current = context;
    let epoch = 0;
    let catalog = [];
    let firmwares = [];
    let recording = null;
    let store = {};
    let form, playback, selected, busy, opener;
    const history = [];

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = style;
      parent.append(node);
      return node;
    }
    const row = parent => add(parent, "div", "", "mc-row");
    function button(parent, label, click, style) {
      const node = add(parent, "button", label, style);
      node.type = "button";
      node.onclick = click;
      return node;
    }
    function disable(control, reason) {
      control.disabled = Boolean(reason);
      control.title = reason || "";
      control.setAttribute("aria-description", control.title);
    }
    function field(parent, label, tag = "input", value = "", options = []) {
      const wrap = add(parent, "label", label);
      const node = add(wrap, tag);
      node.setAttribute("aria-label", label);
      for (const [key, text] of options) add(node, "option", text).value = key;
      node.value = value;
      node.autocomplete = "off";
      return node;
    }
    function check(parent, text, checked) {
      const label = add(parent, "label", "", "mc-check");
      const node = add(label, "input");
      node.type = "checkbox";
      node.checked = checked;
      label.append(text);
      return node;
    }
    const page = add(root, "section", "", "mc-page");
    page.setAttribute("aria-label", "Macros");
    if (!root.closest("[data-workspace]")) page.dataset.workspace = "";
    const tools = row(page);
    const count = add(tools, "h2", "Macros");
    const create = button(tools, "New macro", () => leave(() => edit({
      name: "", device_protocol: board()?.firmware || "", description: "", steps: [step()],
    })));
    const load = button(tools, "Import macro", () => leave(importMacro));
    const reload = button(tools, "Reload list", refresh);
    add(tools, "strong", "Simulation · No device writes", "ws-warning mc-end");
    const controls = row(page);
    const device = field(controls, "Device", "select");
    const speed = field(controls, "Playback speed", "select", 1, speeds.map(n => [n, n + "×"]));
    const consent = check(controls, "authorized use (arms transmitting macros)", false);
    consent.id = "macro-consent";
    const record = button(controls, "Record · WRITES", () => leave(() => recordAction("record")));
    const stop = button(controls, "Stop playback · STOP", stopPlayback, "mc-end");
    const recorder = row(page);
    const note = add(page, "p", "", "ws-secondary");
    const status = add(page, "p", "", "ws-status");
    status.setAttribute("role", "status");
    const columns = add(page, "div", "", "mc-columns");
    const shelf = add(columns, "section", "", "mc-shelf");
    const list = add(shelf, "div");
    const detail = add(columns, "div", "", "mc-detail");
    const evidence = add(detail, "section", "", "mc-result");
    evidence.setAttribute("aria-label", "Playback");
    evidence.setAttribute("aria-live", "polite");
    const editor = add(detail, "section", "", "mc-editor");
    const dialog = add(page, "dialog");
    const board = () => current.devices?.find(item => item.id === device.value);
    const descriptor = id => current.registry?.commands.find(item => item.id === id);
    const badge = item => item ? [...item.dangerClass, ...item.qualifiers].join(" · ") : "Unclassified";

    function reason(id) {
      if (!id) return "Classification unavailable.";
      if (!current.capabilities?.fixture || !current.replay || !current.registry) return "Simulation unavailable.";
      if (current.document?.readOnly && id !== "macros.list") return "Read-only document.";
      return current.registry.reason(id, current) || "";
    }
    function boardProblem() {
      const target = board();
      if (!target?.port) return "Choose a device.";
      if (!target.connected || current.connected === false) return "Device disconnected. Reconnect in Inventory.";
      if (target.gate || target.port_state === "gated") return "Access gate active. Check Inventory.";
      return target.busy || target.owner ? "Busy · " + (target.owner || "Owner unknown") : "";
    }
    function say(text, warning = false) {
      status.textContent = text;
      status.className = warning ? "ws-warning" : "ws-secondary";
    }
    function disarm() {
      if (!consent.checked) return;
      consent.checked = false;
      consent.dispatchEvent(new Event("change", { bubbles: true }));
    }
    function close() {
      if (!dialog.open) return;
      dialog.close();
      dialog.replaceChildren();
      opener?.focus();
    }
    function cancel() {
      ++epoch;
      busy = false;
      close();
      disarm();
      enable();
    }
    function ask(title, text, action, proceed, cancelLabel = "Cancel", build) {
      close();
      opener = doc.activeElement;
      dialog.setAttribute("aria-label", title);
      const head = row(dialog);
      button(head, "STOP ALL", () => { cancel(); context.requestStop?.(); }, "emergency");
      add(head, "h2", title);
      add(dialog, "p", text);
      const body = add(dialog, "div", "", "mc-inputs");
      const error = add(dialog, "p", "", "ws-warning");
      error.setAttribute("role", "alert");
      const actions = row(dialog);
      const back = button(actions, cancelLabel, cancel);
      const accept = button(actions, action, () => proceed(error), "ws-danger");
      build?.(body, accept);
      dialog.showModal();
      back.focus();
    }
    dialog.oncancel = event => { event.preventDefault(); cancel(); };
    dialog.onkeydown = event => {
      if (event.key !== "Tab") return;
      const nodes = [...dialog.querySelectorAll("button:enabled,input:enabled,select:enabled")];
      const edge = event.shiftKey ? nodes[0] : nodes.at(-1);
      if (doc.activeElement === edge) {
        event.preventDefault();
        (event.shiftKey ? nodes.at(-1) : nodes[0]).focus();
      }
    };

    function command(id, request) {
      const event = { id, request, documentId, revision: current.revision, registryRevision: current.registry.revision };
      if (reason(id)) throw new Error("Command unavailable");
      current.registry.resolve(event, current);
      return event;
    }

    async function request(id, data, done, privateValues) {
      const stamp = ++epoch;
      busy = true;
      enable();
      try {
        const { status: code, body } = await current.replay(command("macros." + id, data), privateValues);
        if (stamp !== epoch) return;
        if (code < 200 || code >= 300 || !Number.isInteger(code)) {
          const messages = {
            400: "Check the macro and named inputs.", 401: "Sign in again.", 403: "Access denied.",
            404: "Macro unavailable. Reload the list.", 409: "Conflict. Reload the list or save as new.",
            413: "The file is too large.", 423: "Encrypted storage is locked. Unlock it first.",
          };
          say(messages[code] || "Request failed. Reload the list.", true);
          return;
        }
        busy = false;
        enable();
        done(body);
      } catch {
        if (stamp === epoch) say("No usable response. Reload the list to check the current state.", true);
      } finally {
        if (stamp === epoch) {
          busy = false;
          enable();
        }
      }
    }

    function refresh() {
      if (reason("macros.list")) {
        say(reason("macros.list"), true);
        return;
      }
      say("Loading macros…");
      request("list", {}, body => {
        if (!Array.isArray(body.macros)) throw new Error();
        catalog = body.macros;
        firmwares = body.firmwares || [];
        store = body.store || {};
        recording = body.recording || null;
        drawList();
        say((body.skipped?.length ? body.skipped.length + " unreadable entries skipped. " : "") +
          (store.encrypting ? store.unlocked ? "Encrypted storage unlocked." : "Encrypted storage locked." :
            store.encrypting === false ? "New macros use plain storage." : "Storage unknown."));
      });
    }

    function enable() {
      const wait = busy && "Waiting for the simulation.";
      disable(create, wait || reason("macros.save"));
      disable(load, wait || reason("macros.import"));
      disable(reload, wait || reason("macros.list"));
      disable(record, wait || reason("macros.record") || boardProblem() || (recording && "Already recording."));
      disable(consent, reason("macros.tx") || boardProblem());
      disable(stop, reason("macros.stop") || (!playback?.active && "No active playback.") ||
        (playback?.job?.state === "stopping" && "Stop requested."));
      note.textContent = boardProblem() || (board()?.firmware || "Firmware unknown");
      for (const node of list.querySelectorAll("button")) {
        const id = node.dataset.command;
        disable(node, wait || reason(id) || (id !== "macros.open" &&
          (boardProblem() || (playback?.active && "Stop the current run first."))));
      }
      for (const node of recorder.querySelectorAll("button")) disable(node, wait || reason(node.dataset.command));
      if (form) form.group.disabled = Boolean(busy || reason("macros.save"));
    }

    function drawList() {
      count.textContent = "Macros · " + catalog.length;
      list.replaceChildren();
      add(list, "h3", "Saved macros");
      if (!catalog.length) add(list, "p", "No macros. Create or import one.");
      for (const entry of catalog) {
        const card = add(list, "div", "", "mc-entry");
        if (entry.id === selected) card.classList.add("mc-selected");
        add(card, "strong", entry.name);
        add(card, "span", [entry.device_protocol || "Any firmware", entry.steps + " steps",
          entry.store === "secure" ? "Encrypted" : "Plain", entry.starter && "Starter"].filter(Boolean).join(" · "), "ws-secondary");
        if (entry.description) add(card, "span", entry.description);
        const actions = row(card);
        const id = classify(entry);
        const play = button(actions, "Play · " + badge(descriptor(id)), () => begin(entry),
          id === "macros.read" ? "" : "ws-danger");
        play.dataset.command = id || "";
        const open = button(actions, "Edit", () => leave(() => request("open", identity(entry), body => {
          if (body.entry.id !== entry.id || body.entry.revision !== entry.revision) {
            return say("Macro changed. Reload the list.", true);
          }
          edit(body.macro, entry);
        })));
        open.dataset.command = "macros.open";
      }
      recorder.replaceChildren();
      recorder.hidden = !recording;
      if (recording) {
        add(recorder, "strong", "Recording · " + recording.port + " · " + recording.steps +
          " steps · " + (recording.dropped ?? "Unknown") + " dropped", "ws-warning");
        button(recorder, "Stop and keep", () => leave(() => recordAction("keep"))).dataset.command = "macros.keep";
        button(recorder, "Discard · ERASES", () => recordAction("discard"), "ws-danger").dataset.command = "macros.discard";
      }
      enable();
    }

    function recordAction(id) {
      const port = recording?.port || board()?.port;
      const send = () => {
        close();
        request(id, { port }, body => {
          if (id === "record") recording = body.recording;
          else recording = null;
          drawList();
          if (id === "keep" && body.macro?.steps.length) edit(body.macro);
          say(id === "record" ? "Recording simulated commands." : id === "discard" ?
            "Recording discarded." : "Recording stopped · " + (body.dropped ?? "Unknown") + " dropped.");
        });
      };
      if (id === "keep") return send();
      ask(id === "record" ? "Record · WRITES" : "Discard recording? · ERASES",
        port + (id === "record" ? " · Collect simulated commands in a draft." : " · Lose all unsaved recorded steps."),
        id === "record" ? "Record" : "Discard", send);
    }

    function dirty() {
      return form && JSON.stringify(form.draft) !== JSON.stringify(form.base);
    }
    function leave(next) {
      if (!dirty()) return next();
      ask("Discard unsaved changes?", "Opening another draft will discard your changes.", "Discard changes",
        () => { close(); next(); }, "Keep editing");
    }
    function importMacro() {
      request("import", {}, body => {
        if (problem(body.macro)) return say("Invalid import. Check the selected macro.", true);
        edit(body.macro, null, true);
        if (body.dangerous) say("Imported steps may transmit. Review the draft before saving.", true);
      });
    }
    function closeEditor() {
      form = null;
      selected = null;
      editor.replaceChildren();
      add(editor, "h3", "Steps");
      add(editor, "p", "Choose Edit to inspect a saved macro or start a new draft.");
      drawList();
      create.focus();
    }
    function removeEntry(entry) {
      ask("Delete this macro?", entry.name + " · " + entry.store + " · " + entry.revision +
        " · Delete the saved macro and any unsaved edits.", "Delete macro · ERASES", () => {
        close();
        request("delete", identity(entry), () => {
          catalog = catalog.filter(item => item.id !== entry.id);
          closeEditor();
          say("Macro deleted from the simulation.");
        });
      });
    }
    function save(asNew) {
      const { draft, entry, destination, imported } = form;
      const target = asNew ? null : imported ? destination : entry;
      if (target && !catalog.some(item => item.id === target.id && item.revision === target.revision)) {
        return say("Macro changed. Reopen it or save as new.", true);
      }
      const macro = {
        name: imported && target ? target.name : draft.name.trim(),
        device_protocol: draft.device_protocol, description: draft.description,
        steps: draft.steps.map(({ command, delay_ms, expected_response }) => ({ command, delay_ms, expected_response })),
      };
      const error = problem(macro);
      if (error) return say(error, true);
      const id = asNew ? "copy" : imported && target ? "replace" : "save";
      const data = { ...identity(target), macro: JSON.stringify(macro) };
      const storage = target?.store || (store.encrypting ? "secure" : "plain");
      ask(id === "replace" ? "Replace this macro?" : asNew ? "Save as new?" : "Save macro?",
        [macro.name, storage, macro.steps.length + " steps", target?.revision,
          target ? "Replace saved details and steps." : "Create a simulated entry."].filter(Boolean).join(" · "),
        descriptor("macros." + id).label + " · WRITES", () => {
          close();
          request(id, data, body => {
            const saved = body.entry;
            catalog = [...catalog.filter(item => item.id !== target?.id && item.id !== saved.id), saved];
            edit(macro, saved);
            say("Saved in the simulation.");
          });
        });
    }

    function edit(base, entry = null, imported = false) {
      disarm();
      selected = entry?.id;
      drawList();
      editor.replaceChildren();
      const group = add(editor, "fieldset");
      const draft = structuredClone(base);
      form = { group, base, draft, entry, imported };
      const title = row(group);
      add(title, "h3", entry ? "Edit macro" : imported ? "Import macro" : "New macro");
      const changed = add(title, "strong", "Unsaved changes", "ws-warning");
      button(title, "Close", () => leave(closeEditor), "mc-end");
      const metadata = row(group);
      const name = field(metadata, "Name", "input", draft.name);
      const choices = new Map(firmwares.map(f => [f.name, f.label]));
      if (draft.device_protocol && !choices.has(draft.device_protocol)) choices.set(draft.device_protocol, draft.device_protocol);
      const firmware = field(metadata, "Firmware", "select", draft.device_protocol, [["", "Any firmware"], ...choices]);
      const description = field(group, "Description", "textarea", draft.description);
      description.rows = 2;
      name.maxLength = 64;
      description.maxLength = 512;
      if (imported) {
        const destination = field(metadata, "Save to", "select", "", [["", "Choose a destination"],
          ["new", "New catalog entry"], ...catalog.map(item => [item.id, "Replace " + item.name + " · " + item.store])]);
        destination.onchange = () => {
          form.destination = destination.value === "new" ? null : catalog.find(item => item.id === destination.value);
          name.disabled = Boolean(form.destination);
          name.value = form.destination?.name || draft.name;
          mark();
        };
      }
      name.oninput = () => { draft.name = name.value; mark(); };
      description.oninput = () => { draft.description = description.value; mark(); };
      firmware.onchange = () => { draft.device_protocol = firmware.value; commands(); mark(); };
      const heading = row(group);
      const size = add(heading, "h3");
      const more = button(heading, "Add step", () => insert(draft.steps.length));
      const picker = field(heading, "Commands of the firmware", "select");
      const append = button(heading, "Add command", () => insert(draft.steps.length, picker.value));
      const steps = add(group, "div");
      const variables = add(group, "p", "", "ws-secondary");
      const plan = add(group, "details");
      add(plan, "summary", "Offline mission preview");
      add(plan, "p", "Preview assumes each eligible step succeeds. Save and Play ignore these choices.");
      const connections = row(plan);
      add(connections, "strong", "Simulated connections");
      const simulated = ["A", "B", "C", "D"].map(id => [id, "Device " + id]);
      const connected = new Set(["A"]);
      const settings = new WeakMap();
      const summary = add(plan, "strong", "", "ws-valid");
      summary.setAttribute("role", "status");
      const rows = add(plan, "div");
      const actions = row(group);
      const write = button(actions, "Save · WRITES", () => save(false));
      if (entry) disable(button(actions, "Save as new · WRITES", () => save(true)), reason("macros.copy"));
      const revert = button(actions, "Revert", () =>
        ask("Discard your changes?", "Restore this draft to its initial steps and details.", "Discard changes",
          () => { close(); edit(base, entry, imported); }, "Keep editing"));
      if (entry) disable(button(actions, "Delete · ERASES", () => removeEntry(entry), "ws-danger mc-end"), reason("macros.delete"));

      for (const [id, label] of simulated) {
        const box = check(connections, label, connected.has(id));
        box.onchange = () => {
          if (box.checked) connected.add(id);
          else connected.delete(id);
          planResults();
        };
      }
      function planResults() {
        const results = preview(draft.steps.map(item => settings.get(item)), connected);
        const active = results.filter(value => value === "Would run").length;
        summary.textContent = active + " would run · " + (results.length - active) + " skipped";
        results.forEach((value, index) => { rows.children[index].lastChild.textContent = value; });
      }
      function commands() {
        const options = firmwares.find(f => f.name === firmware.value)?.commands || [];
        picker.replaceChildren();
        add(picker, "option", options.length ? "Pick a command" : "No commands available").value = "";
        for (const item of options) {
          add(picker, "option", [item.label, item.danger].filter(Boolean).join(" · ")).value = item.command;
        }
        disable(picker, !options.length && "Select a firmware with commands.");
        picker.onchange = mark;
      }
      function mark() {
        changed.hidden = !dirty();
        disable(revert, !dirty() && "No changes to revert.");
        disable(write, reason(imported && form.destination ? "macros.replace" : "macros.save") ||
          (entry && !dirty() && "No changes to save.") || (imported && form.destination === undefined && "Choose a destination."));
        const full = draft.steps.length >= 128 && "A macro holds up to 128 steps.";
        disable(more, full);
        disable(append, full || (!picker.value && "Pick a command."));
        size.textContent = "Steps · " + draft.steps.length + " / 128";
        const inputs = names(draft.steps);
        variables.textContent = inputs.length ? "Private inputs at playback · " + inputs.join(", ") :
          "Use {{NAME}} for private inputs. Never enter private values in saved commands.";
      }
      function insert(index, command) {
        draft.steps.splice(index, 0, step(command));
        renderSteps(index);
      }
      function renderSteps(focus) {
        steps.replaceChildren();
        rows.replaceChildren();
        const last = draft.steps.length - 1;
        draft.steps.forEach((item, index) => {
          const label = "Step " + (index + 1);
          const block = add(steps, "div", "", "mc-step");
          block.setAttribute("role", "group");
          block.setAttribute("aria-label", label);
          const fields = row(block);
          add(fields, "strong", label);
          const command = field(fields, "Command", "input", item.command);
          command.className = "ws-data";
          const delay = field(fields, "Wait (ms)", "input", item.delay_ms);
          delay.type = "number";
          delay.min = 0;
          delay.max = 3600000;
          const expected = field(fields, "Expect in reply", "input", item.expected_response);
          command.maxLength = expected.maxLength = 256;
          command.oninput = () => { item.command = command.value; mark(); };
          delay.oninput = () => { item.delay_ms = delay.valueAsNumber; mark(); };
          expected.oninput = () => { item.expected_response = expected.value; mark(); };
          const moves = row(block);
          function move(to) {
            draft.steps.splice(index, 1);
            draft.steps.splice(to, 0, item);
            renderSteps(to);
          }
          disable(button(moves, "Up", () => move(index - 1)), !index && "First step.");
          disable(button(moves, "Down", () => move(index + 1)), index === last && "Last step.");
          disable(button(moves, "Insert below", () => insert(index + 1)), last >= 127 && "Step limit reached.");
          button(moves, "Remove", () => {
            draft.steps.splice(index, 1);
            renderSteps(Math.min(index, last - 1));
          }, "ws-danger");

          if (!settings.has(item)) settings.set(item, { device: "A", condition: "always" });
          const choice = settings.get(item);
          const previewRow = row(rows);
          const target = field(previewRow, label + " device", "select", choice.device, simulated);
          const condition = field(previewRow, label + " condition", "select", choice.condition,
            [["always", "Always"], ["device_connected", "If device is connected"], ["previous_success", "If an earlier step succeeds"]]);
          target.onchange = () => { choice.device = target.value; planResults(); };
          condition.onchange = () => { choice.condition = condition.value; planResults(); };
          add(previewRow, "span");
        });
        mark();
        planResults();
        if (focus != null) (steps.children[focus]?.querySelector("input") || more).focus();
      }
      commands();
      renderSteps();
      name.focus();
    }

    function begin(entry) {
      const blocked = reason(classify(entry)) || boardProblem();
      if (blocked || playback?.active || busy) return say(blocked || "Wait for the current request.", true);
      selected = entry.id;
      for (const [i, card] of [...list.querySelectorAll(".mc-entry")].entries()) {
        card.classList.toggle("mc-selected", catalog[i].id === selected);
      }
      const inputs = new Map();
      let literal;
      const inputNames = [...new Set(entry.variables)];
      const variables = Object.fromEntries(inputNames.map(name => [name, runBar.MASK]));
      const lineFor = n => JSON.stringify({ id: entry.id, port: board().port, speed: n, variables });
      function run(error) {
        for (const input of inputs.values()) {
          if (!line(input.value) || !input.value.trim()) {
            error.textContent = "Enter one line for each private input.";
            input.focus();
            return;
          }
        }
        let parsed;
        try { parsed = JSON.parse(literal.value); } catch { parsed = null; }
        if (!speeds.includes(parsed?.speed) || JSON.stringify(parsed) !== lineFor(parsed.speed)) {
          error.textContent = "Custom request. Edit only the speed here. Use the named fields for values.";
          literal.value = lineFor(Number(speed.value));
          return;
        }
        if (Number(speed.value) !== parsed.speed) disarm();
        speed.value = parsed.speed;
        const data = { ...identity(entry), port: board().port, speed: parsed.speed, literal: lineFor(parsed.speed) };
        const values = Object.fromEntries([...inputs].map(([key, input]) => [key, input.value]));
        close();
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        say("Checking the filled request…");
        request("review", data, result => {
          if (confirmation.aborted) return say("Playback cancelled.");
          const id = classify(result);
          const original = classify(entry);
          if (!id || (original !== "macros.read" && id !== original &&
              !(original === "macros.tx" && ["macros.lab", "macros.restricted"].includes(id)))) {
            disarm();
            return say("Classification changed or unavailable. Reload the macro.", true);
          }
          const item = descriptor(id);
          if (reason(id)) return say(reason(id), true);
          if (item.dangerClass.includes("TX") && !consent.checked) {
            return say("This macro transmits. Check authorized use and review again.", true);
          }
          const submit = () => {
            close();
            start(entry, data, values, item);
          };
          if (item.confirmation === "none") return submit();
          ask("Review playback · " + badge(item), [entry.name, entry.revision, data.literal,
            "Replay " + entry.steps + " steps on the simulated device."].join("\n"), "Run · " + badge(item), submit);
        }, values);
      }
      ask("Values for " + entry.name, "Private inputs stay masked. You can edit the speed in the literal request.",
        "Run · " + badge(descriptor(classify(entry))), run, "Cancel", body => {
          for (const name of inputNames) {
            const input = field(body, name);
            input.type = "password";
            input.maxLength = 256;
            inputs.set(name, input);
          }
          literal = field(body, "Literal request", "input", lineFor(Number(speed.value)));
          literal.className = "ws-data";
          literal.spellcheck = false;
          literal.oninput = disarm;
          const copy = button(body, "Copy", () => current.copy(lineFor(Number(speed.value))));
          disable(copy, !current.copy && "Copy unavailable.");
        });
    }

    function renderResult(entry, run, result) {
      const job = run.job;
      evidence.replaceChildren();
      const title = row(evidence);
      add(title, "h3", "Playback · " + entry.name);
      add(title, "strong", job.badge, job.badge === "READ" ? "ws-secondary" : "ws-danger");
      add(title, "span", job.state, "mc-end");
      add(evidence, "code", job.literal);
      add(evidence, "strong", result.text, result.uncertain || job.state === "state unknown" ? "ws-warning" :
        job.state === "failed" ? "ws-danger" : "");
      add(evidence, "span", "Run " + (job.runId || "Unknown") + " · Sent " + (job.sent ?? "Unknown") +
        " of " + entry.steps + " · Device confirmation unknown", "ws-secondary");
      const actions = row(evidence);
      const copy = button(actions, "Copy", () => current.copy(job.literal));
      disable(copy, !current.copy && "Copy unavailable.");
      const previous = field(actions, "History", "select", "", [["", "Choose a run"],
        ...history.map((item, i) => [i, item.name + " · " + item.speed + "× · " + item.port])]);
      disable(previous, run.active && "Wait for playback to finish.");
      previous.onchange = () => {
        if (!previous.value) return;
        const saved = history[Number(previous.value)];
        previous.value = "";
        const matching = catalog.find(item => item.id === saved.id && item.revision === saved.revision);
        if (!matching || board()?.port !== saved.port) return say("Select the original device and macro revision.", true);
        disarm();
        speed.value = saved.speed;
        begin(matching);
      };
      enable();
    }

    function start(entry, data, values, item) {
      const event = command(item.id, data);
      const run = runBar.create({
        documentId, revision: ++epoch,
        descriptor: { ...item, fields: [], consequence: "Simulate playback on the selected device." },
        context: { objects: [entry.id, entry.revision], scope: data.port, device: data.port },
        adapter: {
          format: () => data.literal, parse: JSON.parse,
          validate: () => !boardProblem() && board().port === data.port &&
            (!item.dangerClass.includes("TX") || consent.checked) && current.registry.resolve(event, current) === item,
          submit(job) {
            const privateInputs = values;
            values = null;
            history.unshift({ ...identity(entry), name: entry.name, steps: entry.steps, speed: data.speed, port: data.port });
            disarm();
            return replay(run, { ...event, requestRevision: job.revision, confirm: Boolean(job.consent) }, privateInputs);
          },
          cancel: job => replay(run, { ...command("macros.stop", {}), requestRevision: job.revision }),
        },
      });
      playback = run;
      run.subscribe(() => {
        if (run === playback && run.job) renderResult(entry, run, run.job.rows[0] || { text: "Playback " + run.job.state });
      });
      if (!run.start() || (run.review && !run.confirm(run.review))) return say(run.error, true);
      say("Playback request submitted.");
    }

    async function replay(run, event, values) {
      let body;
      try {
        const response = await current.replay(event, values);
        body = response.body;
        if (response.status === 403) body = { disposition: "denied" };
        else if (response.status === 409) body = { disposition: body?.gated ? "gated" : "busy" };
        else if (!Number.isInteger(response.status) || response.status < 200 || response.status >= 300) body = null;
        if (event.id === "macros.stop" && body?.state !== "interrupted" && body?.state !== "completed") {
          body = body?.state === "stopping" ? body : null;
        }
      } catch {
        body = null;
      }
      if (run !== playback || (event.id !== "macros.stop" && run.job.state !== "requested")) return;
      receive({ documentId, revision: run.job.revision, body });
    }

    function receive({ documentId: owner, revision, body }) {
      const job = playback?.job;
      if (!job || owner !== documentId || job.revision !== revision || !playback.active) return false;
      const total = history[0].steps;
      const result = outcome(body, total);
      const runId = body?.runId ?? job.runId;
      if (runId != null && (typeof runId !== "string" || !/^[\w.-]{1,80}$/.test(runId))) return false;
      return playback.update({ documentId, revision, runId, state: result.state,
        rows: [result], sent: result.sent ?? job.sent });
    }
    function stopPlayback() {
      if (!reason("macros.stop")) playback?.stop();
    }
    function select(id) {
      cancel();
      device.value = id || "";
      enable();
    }
    function update(next) {
      if (next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= current.revision || life.signal.aborted) return false;
      cancel();
      const reset = next.role !== undefined && next.role !== current.role;
      current = { ...current, ...next };
      if (reset || reason("macros.open") || reason("macros.list")) {
        catalog = [];
        recording = null;
        playback = form = null;
        evidence.replaceChildren();
        editor.replaceChildren();
        history.length = 0;
      }
      configure();
      return true;
    }
    function configure() {
      device.replaceChildren();
      add(device, "option", "Choose a device").value = "";
      for (const target of current.devices || []) {
        add(device, "option", target.label || target.port).value = target.id;
      }
      device.value = current.currentDevice || "";
      drawList();
      refresh();
    }
    device.onchange = () => select(device.value);
    speed.onchange = cancel;
    doc.addEventListener("deviceChanged", event => {
      if (event.detail?.documentId === documentId &&
          (event.detail.revision == null || event.detail.revision === current.revision)) select(event.detail.deviceId);
    }, { signal: life.signal });
    doc.addEventListener("cancelConfirmation", () => {
      close();
      disarm();
    }, { signal: life.signal });
    page.onkeydown = event => {
      if (event.isComposing || event.altKey || event.metaKey || dialog.open) return;
      if (event.key === "F5" && event.shiftKey && !stop.disabled) {
        event.preventDefault();
        if (!event.repeat) stopPlayback();
      } else if ((event.key === "F5" && !event.shiftKey && !event.ctrlKey) ||
                 (event.ctrlKey && event.key === "Enter")) {
        const entry = catalog.find(item => item.id === selected);
        if (!entry || reason(classify(entry)) || boardProblem() || busy || playback?.active) return;
        event.preventDefault();
        if (!event.repeat) begin(entry);
      }
    };
    add(evidence, "h3", "Playback");
    add(evidence, "p", "Play a saved macro to review inputs and follow each step.");
    add(editor, "h3", "Steps");
    add(editor, "p", "Choose Edit to inspect a saved macro or start a new draft.");
    configure();
    return { update, receive, destroy() {
      life.abort();
      cancel();
      playback = null;
      page.remove();
    } };
  }

  return Object.freeze({ version: 1, mount, names, problem, classify, outcome, preview });
});
