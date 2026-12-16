(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/frame.js"), require("../../kit/run-bar.js"));
  } else {
    root.CCConsole = factory(root.WorkspaceFrame, root.CCRunBar);
  }
})(globalThis, function (frame, runBar) {
  "use strict";

  const classes = new Map([
    ["READ", "console.read"], ["STOP", "console.stop"], ["TX", "console.tx"],
    ["WRITES", "console.write"], ["ERASES", "console.erase"],
  ]);

  function classify(item) {
    if (item?.danger === "") return classes.get(item.dangerClass ?? "READ") ?? null;
    if (item?.dangerClass != null && item.dangerClass !== "TX") return null;
    if (item?.danger === "lab-only") return "console.lab";
    if (item?.danger === "illegal-tx") return "console.restricted";
    return null;
  }

  function availability(device) {
    if (!device?.port) return "Choose a device in Devices / Inventory.";
    if (!device.connected) return "Device disconnected. Reconnect it in Inventory.";
    if (device.port_state === "gated" || device.gate) return "Access gate active. Check Inventory.";
    if (device.owner || device.busy) return "Busy · " + (device.owner || "Owner unknown");
    return "";
  }

  function result({ status, body }, port) {
    const unknown = "Delivery unknown. Check the device before retrying.";
    if (!body || (body.port && body.port !== port) || body.status === "unknown"
        || body.disposition === "delivery_uncertain") return unknown;
    if (status === 200 && body.port === port && body.status === "sent"
        && body.disposition === "host_write_complete") {
      return "Sent · Device response unconfirmed." + (body.note ? " " + body.note : "");
    }
    if (status === 409 && body.gated) return "Access gate active. Check Inventory.";
    if (status === 409) return "Busy · " + (body.error || "Check the current owner.");
    if (status === 403 && body.needs_confirm) return "Review required. Nothing sent.";
    if (status === 401 || status === 403) return "Access denied. Check your role.";
    if (body.disposition === "definitely_not_written" || status === 400 || status === 429) {
      return "Not sent. " + (body.error || "Check the connection.");
    }
    return unknown;
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const { documentId, requestStop, copy, save, replay, quickCommands } = context;
    const listeners = new AbortController();
    let state, board, operation, pending, flight, draft, opener;
    let generation = 0;
    let revision = 0;
    let commands = [];
    let loading = "";
    let paused = false;
    let dropped = 0;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    function button(parent, label, click) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = click;
      return node;
    }

    function field(parent, tag, name) {
      const node = add(parent, tag);
      node.setAttribute("aria-label", name);
      return node;
    }

    function option(parent, value, text) {
      add(parent, "option", text).value = value;
    }

    function disable(node, why) {
      node.disabled = Boolean(why);
      node.title = why || "";
      node.setAttribute("aria-description", node.title);
    }

    const page = add(root, "section", "", "op-console");
    page.setAttribute("aria-label", "Console");
    if (!root.closest("[data-workspace]")) {
      page.dataset.workspace = "";
      page.dataset.theme = doc.body.dataset.theme || "dark";
    }
    const top = add(page, "div", "", "oc-row");
    add(top, "strong", "Device");
    const device = field(top, "select", "Operate device");
    add(top, "span", "Firmware");
    const firmware = field(top, "select", "Firmware");
    const lamp = add(top, "strong");
    const refresh = button(top, "Reload commands", () => load());
    add(top, "strong", "Simulation · No device writes", "ws-warning oc-end");
    const info = add(page, "div", "", "oc-row ws-secondary");
    const home = add(page, "section");
    const metrics = add(home, "div", "", "oc-row");
    const featured = add(home, "div", "", "oc-row");
    const deeper = add(home, "div", "", "oc-row");
    add(deeper, "strong", "Go deeper");
    const radio = add(deeper, "button", "RF / Sub-GHz");
    disable(radio, "This shortcut is unavailable.");
    const gate = add(page, "details");
    add(gate, "summary", "Offensive-TX arm gate (two-factor)", "ws-danger");
    const gateRow = add(gate, "div", "", "oc-row");
    const arm = button(gateRow, "", () => gateAction("console.arm"));
    const token = field(gateRow, "input", "token from device");
    token.type = "password";
    token.autocomplete = "off";
    token.placeholder = "Simulated token only";
    const confirmToken = button(gateRow, "", () => gateAction("console.confirm"));
    const disarm = button(gateRow, "", () => gateAction("console.disarm"));
    const drafts = add(page, "details");
    const summary = add(drafts, "summary");
    const records = add(drafts, "ul");
    const clear = button(drafts, "Clear local device drafts", () => {
      context.clearDrafts?.();
      state.draft = null;
      draft = null;
      showDraft();
      revise();
    });
    const panels = add(page, "div", "", "oc-panels");
    const left = add(panels, "section");
    add(left, "h2", "Commands");
    const choices = add(left, "div", "", "oc-choices");
    const right = add(panels, "section");
    add(right, "h2", "Selected operation");
    const row = add(right, "div", "", "oc-row");
    const title = add(row, "strong");
    const help = button(row, "?", () => openDialog(title.textContent, description.textContent));
    help.setAttribute("aria-label", "Operation help");
    const stop = button(row, "Stop", stopOperation);
    stop.className = "oc-end";
    const description = add(right, "p", "", "ws-secondary");
    const config = add(right, "div", "", "oc-row");
    const mode = field(config, "select", "Mode");
    const args = field(config, "input", "args: parameters");
    args.placeholder = "Arguments";
    args.autocomplete = "off";
    const start = button(config, "Start", send);
    const editor = add(right, "div", "", "oc-row");
    add(editor, "strong", "Raw command");
    const line = field(editor, "input", "Raw command");
    line.className = "ws-data";
    line.spellcheck = false;
    line.autocomplete = "off";
    const submit = button(editor, "Send", send);
    const actions = add(right, "div", "", "oc-row");
    const badge = add(actions, "strong");
    const copyLine = button(actions, "Copy", () => copy(line.value));
    const history = field(actions, "select", "History");
    const run = button(actions, "Run", send);
    const status = add(right, "p", "", "oc-status");
    status.setAttribute("role", "status");
    add(right, "h2", "Activity");
    const receipt = add(right, "div", "", "oc-receipts");
    receipt.setAttribute("role", "log");
    const tools = add(right, "div", "", "oc-row");
    const find = field(tools, "input", "Find in serial output");
    find.placeholder = "Find";
    const follow = button(tools, "Pause scroll", () => pause(!paused));
    const exportLog = button(tools, "Save", () => save({
      documentId, revision: state.revision, port: board.port, runId: state.runId ?? null,
      dropped, lines: Array.from(output.children, node => node.textContent),
    }));
    const losses = add(tools, "span", "", "ws-secondary");
    const output = field(right, "div", "Operate console output");
    output.className = "oc-output ws-raw";
    output.setAttribute("role", "log");
    output.tabIndex = 0;

    const dialog = add(page, "dialog");
    const head = add(dialog, "div", "", "oc-row");
    const emergency = button(head, "STOP ALL", () => { closeDialog(); requestStop(); });
    emergency.className = "emergency";
    const heading = add(head, "h2");
    const details = add(dialog, "p", "", "ws-raw");
    const buttons = add(dialog, "div", "", "oc-row");
    const cancel = button(buttons, "Cancel", closeDialog);
    cancel.autofocus = true;
    const accept = button(buttons, "", () => {
      const bar = pending;
      if (!bar) return;
      const review = bar.review;
      pending = null;
      closeDialog();
      if (!bar.confirm(review)) status.textContent = bar.error || "Review expired.";
    });
    accept.className = "ws-danger";

    function openDialog(name, text, bar = null) {
      opener = doc.activeElement;
      pending = bar;
      dialog.setAttribute("aria-label", name);
      heading.textContent = name;
      details.textContent = text;
      accept.hidden = !bar;
      cancel.textContent = bar ? "Cancel" : "Close";
      dialog.showModal();
      cancel.focus();
    }

    function closeDialog() {
      if (pending) {
        pending.dismiss();
        pending = null;
        status.textContent = "Cancelled. Nothing sent.";
      }
      if (dialog.open) dialog.close();
      opener?.focus();
      opener = null;
      details.textContent = "";
    }

    dialog.oncancel = event => { event.preventDefault(); closeDialog(); };
    dialog.onkeydown = event => {
      if (event.key !== "Tab") return;
      const last = accept.hidden ? cancel : accept;
      if (event.shiftKey && doc.activeElement === emergency) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && doc.activeElement === last) {
        event.preventDefault();
        emergency.focus();
      }
    };

    function reason(id) {
      return state.registry.reason(id, state);
    }

    function descriptor(id) {
      return state.registry.commands.find(item => item.id === id);
    }

    function label(id) {
      const item = descriptor(id);
      return item ? [...item.dangerClass, ...item.qualifiers].join(" · ") : "Unclassified";
    }

    function blocked(id) {
      return reason(id) || (!state.connected && "Offline. Reconnect to continue.")
        || availability(board) || (draft && !draft.available && (draft.reason || "Draft unavailable."))
        || loading || (flight && "Waiting for the device receipt.")
        || (!replay && "Replay unavailable.") || "";
    }

    function current() {
      const literal = line.value;
      const matches = commands.filter(item => item.command === literal);
      const evidence = matches.length === 1 ? matches[0] : matches.length ? null :
        context.classify?.({ port: board?.port, firmware: firmware.value, command: literal });
      const id = classify(evidence);
      const invalid = !literal.trim() || /[\x00-\x1f\x7f]/.test(literal) || [...literal].length > 256;
      const why = blocked("console.catalog") || reason("console.read")
        || (invalid && "Enter one line of up to 256 characters.")
        || (!id && "Unclassified command. Select a registered operation.") || blocked(id);
      return { id, why, literal, private: evidence?.private === true || operation?.private === true || !evidence };
    }

    function draw() {
      const item = current();
      const access = blocked("console.read");
      const risk = label(item.id);
      line.type = item.private && line.value ? "password" : "text";
      args.type = operation?.private ? "password" : "text";
      badge.textContent = (operation ? "Draft" : "Custom") + " · " + risk;
      badge.className = item.id && descriptor(item.id)?.confirmation === "required" ? "ws-danger" : "ws-secondary";
      for (const [node, verb] of [[start, "Start"], [submit, "Send"], [run, "Run"]]) {
        node.textContent = verb + (item.id ? " · " + risk : "");
        disable(node, item.why);
      }
      for (const node of [line, args, mode, history]) disable(node, access);
      disable(copyLine, item.private ? "Private text stays here." : !copy ? "Copy unavailable." : item.why);
      disable(stop, blocked("console.stop") || (!stopItem() && "No stop command for this device."));
      for (const node of featured.querySelectorAll("button")) {
        const id = node.dataset.command;
        disable(node, !id ? "No registered command." : blocked(id));
      }
      disable(exportLog, !save ? "Save unavailable." : !output.childElementCount && "No output yet.");
      for (const [node, id] of [[arm, "console.arm"], [confirmToken, "console.confirm"], [disarm, "console.disarm"]]) {
        node.textContent = descriptor(id)?.label + " · " + label(id);
        disable(node, blocked(id) || (node === confirmToken && !token.value && "Enter a simulated token."));
      }
      disable(token, blocked("console.confirm"));
      status.textContent = item.why || "Ready";
    }

    function revise() {
      closeDialog();
      revision++;
      draw();
    }

    function select(item) {
      operation = item;
      title.textContent = item?.label || "Custom";
      description.textContent = item?.description || item?.native || "Select a command above to configure and run it.";
      mode.replaceChildren();
      for (const value of item?.modes || []) option(mode, value, value);
      mode.hidden = !mode.length;
      args.hidden = !item?.parameters;
      args.placeholder = item?.parameters || "Arguments";
      args.value = "";
      help.hidden = !item;
      for (const node of choices.querySelectorAll("button")) {
        node.setAttribute("aria-pressed", String(commands[Number(node.value)] === item));
      }
      line.value = item?.command || "";
      if (mode.length) compose();
      else revise();
    }

    function compose() {
      line.value = [operation.command, mode.value, args.value].filter(Boolean).join(" ");
      revise();
    }

    function showDraft() {
      drafts.hidden = !draft;
      records.replaceChildren();
      if (!draft) return;
      const count = draft.targets.length;
      summary.textContent = "View draft records · " + draft.port + " · " + count
        + (count === 1 ? " local record." : " local records.") + " Commands do not use this draft.";
      for (const { record, stale, reason } of draft.targets) {
        add(records, "li", [record.ssid, record.target_type, record.mac,
          stale ? "Unavailable · " + reason : ""].filter(Boolean).join(" · "));
      }
      disable(clear, reason("console.read") || (!context.clearDrafts && "Draft controls unavailable."));
    }

    function stopItem() {
      return commands.find(item => classify(item) === "console.stop");
    }

    function stopOperation() {
      if (stop.disabled) return;
      select(stopItem());
      send();
    }

    function gateAction(id) {
      if (gate.hidden || blocked(id) || (id === "console.confirm" && !token.value)) return;
      token.value = "";
      revise();
      startReview(id, descriptor(id).label, false);
    }

    function send() {
      const item = current();
      if (item.why) {
        status.textContent = item.why;
        return;
      }
      startReview(item.id, item.literal, item.private);
    }

    function startReview(id, literal, sensitive, warning = "") {
      const gateOnly = descriptor(id).handler === "console.gate";
      const request = gateOnly ? { port: board.port } : { port: board.port, command: literal };
      const { registry } = state;
      const event = { id, request, documentId, revision: state.revision, registryRevision: registry.revision };
      const action = registry.resolve(event, state);
      const stamp = ++revision;
      const consequence = warning || "Replay " + label(id) + " on this simulated device. No device writes.";
      const bar = runBar.create({
        documentId, revision: stamp,
        descriptor: { ...action, consequence, fields: [{ id: "line", label: "Raw command", private: sensitive }] },
        context: { scope: board.port, device: board.id, objects: [board.id, firmware.value] },
        inputs: { line: literal },
        adapter: {
          format: fields => fields.line, parse: line => ({ line }),
          validate: () => revision === stamp && !blocked(id) && registry.resolve(event, state) === action,
          submit: job => record(job, event, sensitive, gateOnly),
          cancel: closeDialog,
        },
      });
      if (!bar.start()) {
        status.textContent = bar.error;
        return;
      }
      if (!bar.review) return;
      const review = bar.review;
      accept.textContent = action.label + " · " + review.badge;
      openDialog("Confirm dangerous command · " + review.badge,
        [board.id, board.port, firmware.value, "Revision " + stamp].join(" · ") + "\n"
          + review.literal + "\n" + consequence, bar);
    }

    async function record(job, event, sensitive, gateOnly) {
      const stamp = generation;
      const display = sensitive ? runBar.MASK : job.literal;
      const prefix = [board.port, "Revision " + job.revision, label(event.id), display].join(" · ");
      const active = doc.activeElement;
      if (receipt.firstElementChild?.tagName === "SPAN") receipt.replaceChildren();
      const entry = add(receipt, "div", prefix + " · Requested");
      flight = entry;
      draw();
      let response;
      try {
        response = await replay({ ...event, requestRevision: job.revision, confirm: Boolean(job.consent) });
      } catch {
        response = { status: 0 };
      }
      if (stamp !== generation || flight !== entry) return;
      flight = null;
      if (!response) response = { status: 0 };
      const { body } = response;
      const message = result(sensitive && body
        ? { ...response, body: { ...body, note: "", error: "" } } : response, board.port);
      entry.textContent = prefix + " · " + message;
      entry.className = message.startsWith("Sent") ? "" : "ws-warning";
      receipt.scrollTop = receipt.scrollHeight;
      if (!gateOnly && !sensitive) option(history, job.literal, display);
      draw();
      if (doc.activeElement === doc.body && page.contains(active)) active.focus();
      status.textContent = message;
      if (response.status !== 403 || !body?.needs_confirm || job.consent || gateOnly
          || job.revision !== revision || (body.port && body.port !== board.port)) return;
      const id = classify(body);
      if (id && descriptor(id)?.confirmation === "required" && !blocked(id)) {
        startReview(id, job.inputs.line, sensitive, sensitive ? "Command warning" : body.label);
      }
    }

    function renderCommands(groups) {
      choices.replaceChildren();
      for (const group of groups) {
        add(choices, "h3", group.category);
        for (const item of group.commands) {
          const id = classify(item);
          const node = button(choices, "", () => select(item));
          node.value = String(commands.indexOf(item));
          const name = add(node, "span", item.label);
          if (item.featured) add(name, "small", "Featured", "ws-secondary");
          add(node, "span", label(id), descriptor(id)?.confirmation === "required" ? "ws-danger" : "ws-secondary");
          add(node, "code", item.private ? runBar.MASK : item.command);
          node.title = item.native || "";
          if (!id) disable(node, "Unknown classification.");
          else if (item.private) disable(node, reason(id));
          if (!home.hidden && item.featured) {
            const quick = button(featured, item.label + " · " + label(id), () => {
              select(item);
              if (!item.parameters && !item.modes?.length) send();
            });
            quick.dataset.command = id || "";
            if (descriptor(id)?.confirmation === "required") quick.className = "ws-danger";
          }
        }
      }
      if (!home.hidden) {
        const safe = button(featured, "STOP", () => {
          if (board.supportsArm) gateAction("console.disarm");
          else stopOperation();
        });
        safe.dataset.command = board.supportsArm ? "console.disarm" : stopItem() ? "console.stop" : "";
        add(featured, "span", state.home.hint || "", "ws-secondary");
      }
      if (!commands.length) choices.textContent = "No quick commands. Enter a classified raw command.";
    }

    async function load(reset = false) {
      const stamp = ++generation;
      closeDialog();
      if (flight) flight.textContent += " · Delivery unknown. Check before retrying.";
      flight = null;
      commands = [];
      token.value = "";
      const next = state.devices.find(item => item.id === device.value);
      if (reset === true || !board || next?.id !== board.id || next?.port !== board.port) {
        history.replaceChildren();
        option(history, "", "History");
        receipt.replaceChildren();
        add(receipt, "span", "Sent commands and results appear here.", "ws-secondary");
        output.replaceChildren();
        find.value = "";
        dropped = 0;
        pause(false);
        losses.textContent = "0 dropped";
      }
      board = next;
      home.hidden = !state.home || !board;
      featured.replaceChildren();
      metrics.replaceChildren();
      if (!home.hidden) {
        for (const name of ["Devices", "Targets", "Captures", "Armed"]) {
          add(metrics, "span", name + " · " + (state.home[name.toLowerCase()] ?? "Unknown"));
        }
      }
      draft = state.draft?.port === board?.port ? state.draft : null;
      showDraft();
      gate.hidden = !board?.supportsArm;
      info.textContent = board ? [
        board.connected ? "Connected" : "Disconnected", board.port,
        "Relay · " + (board.relay || "Unknown"), "Telemetry · " + (board.telemetry ?? "Unknown"),
        "Arm state · " + (board.arm_state || "Unknown"), "Last capture · " + (board.lastCapture || "Unknown"),
        board.notice,
      ].filter(Boolean).join("   |   ") : "No device selected.";
      const denied = reason("console.catalog") || (!state.connected && "Offline. Reconnect to reload.")
        || (!board?.connected && availability(board)) || (!quickCommands && "Command list unavailable.");
      disable(refresh, denied);
      loading = denied || "Loading commands…";
      choices.textContent = loading;
      select(null);
      if (denied) return;
      const request = { port: board.port };
      const event = { documentId, revision: state.revision, registryRevision: state.registry.revision,
        id: "console.catalog", request };
      state.registry.resolve(event, state);
      try {
        const { status, body } = await quickCommands({ ...event, firmware: firmware.value });
        if (stamp !== generation) return;
        if (status !== 200 || body?.port !== board.port || body.firmware !== firmware.value
            || !Array.isArray(body.groups)) {
          loading = status === 403 ? "Access denied." : "Command list unavailable. Reload commands.";
          choices.textContent = loading;
        } else {
          commands = body.groups.flatMap(group => group.commands);
          loading = "";
          renderCommands(body.groups);
        }
      } catch {
        if (stamp !== generation) return;
        commands = [];
        loading = "Could not load commands. Reload commands to try again.";
        choices.textContent = loading;
      }
      draw();
    }

    function choose(id, reset = false) {
      device.value = id || "";
      const selected = state.devices.find(item => item.id === device.value);
      firmware.replaceChildren();
      for (const name of new Set([selected?.firmware || "Unknown", ...(selected?.firmwares || [])])) {
        option(firmware, name, name);
      }
      disable(firmware, !selected || firmware.length < 2 ? "Only the reported firmware is available." : "");
      return load(reset);
    }

    function update(next) {
      if (listeners.signal.aborted || next.documentId !== documentId || !Number.isSafeInteger(next.revision)
          || (state && next.revision <= state.revision)) return;
      const { revision: version, role, host, capabilities, connected, devices, draft: local } = next;
      const registry = next.registry || state?.registry || context.registry;
      const reset = state && (state.role !== role || state.host !== host || registry !== state.registry);
      const selected = next.currentDevice === undefined ? device.value : next.currentDevice;
      state = structuredClone({ documentId, revision: version, role, host, capabilities, connected,
        devices: devices || [], draft: local, home: next.home, runId: next.runId, context: "console" });
      state.registry = registry;
      revision = Math.max(version, revision);
      const denied = reason("console.catalog");
      if (denied) state.devices = [];
      if (denied || reason("console.read")) state.draft = null;
      lamp.textContent = frame.lamp(connected && !denied ? next.safety : null, next.consent === true).label;
      lamp.className = lamp.textContent === "SAFE" ? "ws-valid" : "ws-warning";
      device.replaceChildren();
      option(device, "", state.devices.length ? "Choose device" : "No connected device");
      for (const item of state.devices) option(device, item.id, item.label || item.port);
      disable(device, denied || (!connected && "Offline.") || (!state.devices.length && "Connect a device in Inventory."));
      return choose(selected, reset);
    }

    function pause(value) {
      paused = value;
      follow.textContent = paused ? "Resume scroll" : "Pause scroll";
      if (!paused) output.scrollTop = output.scrollHeight;
    }

    function receive(event) {
      if (listeners.signal.aborted || !board?.connected || !state.connected || reason("console.catalog")
          || event.documentId !== documentId || event.revision !== state.revision
          || event.port !== board.port || typeof event.line !== "string") return false;
      const text = event.private ? "[withheld]" : event.line;
      const node = add(output, "div", text);
      node.hidden = !text.includes(find.value);
      if (output.childElementCount > 1000) {
        output.firstElementChild.remove();
        losses.textContent = ++dropped + " dropped";
      }
      if (!paused) output.scrollTop = output.scrollHeight;
      disable(exportLog, !save && "Save unavailable.");
      return true;
    }

    device.onchange = () => {
      choose(device.value);
      context.emit?.("deviceChanged", { documentId, revision: state.revision, deviceId: device.value });
    };
    firmware.onchange = () => load(true);
    mode.onchange = args.oninput = compose;
    token.oninput = revise;
    line.oninput = () => {
      const value = line.value;
      if (operation) select(null);
      line.value = value;
      revise();
    };
    history.onchange = () => {
      if (!history.selectedIndex) return;
      line.value = history.value;
      history.selectedIndex = 0;
      line.oninput();
      line.focus();
    };
    find.oninput = () => {
      for (const row of output.children) row.hidden = !row.textContent.includes(find.value);
    };
    page.onkeydown = event => {
      if (event.isComposing || event.altKey || event.metaKey || dialog.open) return;
      const { key, ctrlKey, shiftKey, target } = event;
      if (key === "End" && target === output) pause(false);
      else if (ctrlKey && key.toLowerCase() === "f") {
        event.preventDefault();
        find.focus();
      } else if (key === "F5" || (key === "Enter" && (ctrlKey || target === line))) {
        event.preventDefault();
        if (!event.repeat) {
          if (shiftKey && key === "F5") stopOperation();
          else send();
        }
      }
    };
    const { signal } = listeners;
    doc.addEventListener("cancelConfirmation", () => {
      revision++;
      closeDialog();
    }, { signal });
    doc.addEventListener("deviceChanged", ({ detail }) => {
      if (detail.documentId === documentId && detail.revision === state.revision && detail.deviceId !== device.value) {
        choose(detail.deviceId);
      }
    }, { signal });
    doc.addEventListener("serial_output", event => receive(event.detail), { signal });
    update(context);
    return {
      update, receive,
      destroy() {
        generation++;
        listeners.abort();
        closeDialog();
        page.remove();
      },
    };
  }

  return { version: 1, mount, classify, result, availability };
});
