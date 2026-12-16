(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("./dock.js"));
  else root.CCTerminal = factory(root.CCDock);
})(globalThis, function (dock) {
  "use strict";

  const help = "/help · /ports · /connect PORT · /disconnect · /quit or /exit";
  const choose = "Choose one port from /ports.";
  const connect = "Connect to a port first with /connect PORT.";
  const gated = "The device is at its access gate. No line was sent.";
  const aliases = new Map([
    ["/help", "help"], ["/ports", "scan"], ["/disconnect", "disconnect"],
    ["/quit", "quit"], ["/exit", "quit"],
  ]);

  function parse(text) {
    const line = text.trim();
    if (!line) return { action: "empty" };
    if (/[\x00-\x1f\x7f]/.test(text) || Array.from(line).length > 256) {
      return { error: "A command must be one line of at most 256 characters." };
    }
    if (aliases.has(line)) return { action: aliases.get(line) };
    if (line === "/connect" || line.startsWith("/connect ")) {
      const port = line.slice(8).trim();
      return !port || /\s/.test(port) ? { error: choose } : { action: "connect", port };
    }
    if (line.startsWith("/")) return { error: "Unknown console command. Type /help." };
    return { action: "send", line };
  }

  function reason(snapshot, id) {
    if (!snapshot.registry || !snapshot.access) return "Terminal unavailable.";
    const context = id.startsWith("inventory.") ? "document" : "terminal";
    return snapshot.registry.reason(id, { ...snapshot.access, context });
  }

  function visibleBindings(snapshot) {
    const serial = !reason(snapshot, "inventory.terminal") && !reason(snapshot, "terminal.send");
    const host = !reason(snapshot, "terminal.run");
    return (snapshot.bindings || []).filter(b => b.kind === "host" ? host : b.kind === "serial" && serial);
  }

  function busy(device) {
    if (device.owner) return "Busy · " + device.owner;
    if (device.busy) return "That port is busy. Check the current operation.";
  }

  function targets(devices, available) {
    if (!devices.length) return { error: connect };
    const bindings = [];
    for (const d of devices) {
      const matches = available.filter(b => b.kind === "serial" && b.port === d.port);
      if (!d.connected || matches.length !== 1 || matches[0].link !== "connected" ||
          (d.id && matches[0].device !== d.id) || bindings.includes(matches[0])) {
        return { error: d.port + " · " + connect };
      }
      if (busy(d)) return { error: d.port + " · " + busy(d) };
      if (d.port_state === "gated" || d.gate) return { error: d.port + " · " + gated };
      bindings.push(matches[0]);
    }
    return { bindings };
  }

  function result(status) {
    const messages = {
      requested: "Requested. Waiting for an update.",
      connected: "Connected.", disconnected: "Disconnected.", busy: "Port busy. Check the owner.",
      unavailable: "Could not open that port.", denied: "Access denied.", gated,
      sent: "Sent. Device response unknown.", failed: "No line was sent.",
      uncertain: "Delivery uncertain. Check the device before retrying.",
      "line-low": "DTR was low. Check whether the device ran the command before retrying.",
    };
    return Object.hasOwn(messages, status) ? messages[status] : "Result unknown. Check before retrying.";
  }

  function add(parent, tag, text = "", className = "") {
    const node = parent.ownerDocument.createElement(tag);
    node.className = className;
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

  function disable(node, message) {
    node.disabled = !!message;
    node.title = message || "";
    node.setAttribute("aria-description", node.title);
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const { inspect, invoke, review } = context;
    let registry = context.registry;
    const frameStop = doc.getElementById("stop-all");
    let snapshot = context;
    let bindings = visibleBindings(snapshot);
    let devices = [];
    let generation = 0;
    let destroyed = false;
    let connecting;
    let opener;
    const maskedDrafts = new Set();

    const route = context.route;
    const device = route?.refs?.device ?? context.device;
    const shell = dock.mount(root, { ...context, bindings, device, pane: route?.dock ?? context.pane,
      get registry() { return registry; },
      review: onReview });
    const panel = root.querySelector('[role="tabpanel"][id$="-tab-terminal-pane"]');
    panel.dataset.terminal = "";
    const binding = panel.querySelector("select");
    const tools = binding.parentElement;
    const line = panel.querySelector(".ws-command");
    const input = line.querySelector("input");
    const target = add(tools, "select");
    target.setAttribute("aria-label", "Target");
    for (const name of ["Auto", "Device(s)", "Computer"]) add(target, "option", name);
    tools.prepend(target);

    const ports = add(panel, "details", "", "terminal-ports");
    ports.setAttribute("aria-label", "Serial Terminal devices");
    const summary = add(ports, "summary", "Devices");
    const controls = add(ports, "div", "", "dock-line");
    const all = add(add(controls, "label", "Select All"), "input");
    all.type = "checkbox";
    const actions = new Map();
    for (const name of ["scan", "connect", "disconnect"]) {
      const id = "inventory." + name;
      const node = button(controls, "", () => inventory(name, checked()));
      node.dataset.command = id;
      actions.set(name, node);
    }
    const list = add(ports, "div", "", "terminal-list");
    tools.after(ports);
    const feedback = add(panel, "div", "", "terminal-feedback ws-status");
    feedback.setAttribute("role", "status");
    const say = message => { feedback.textContent = message; };
    const prompt = add(line, "span", "", "ws-data");
    const palette = add(line, "select");
    palette.setAttribute("aria-label", "Command palette");
    line.prepend(palette, prompt);

    const local = add(panel, "div", "", "dock-line ws-command");
    add(local, "span", "device>", "ws-data");
    const consoleInput = add(local, "input");
    consoleInput.setAttribute("aria-label", "Console command");
    consoleInput.placeholder = "Type /help for commands.";
    consoleInput.autocomplete = "off";
    button(local, "Enter", () => command(consoleInput));
    consoleInput.onkeydown = event => {
      if (event.key === "Enter" && !event.repeat && !event.isComposing && !event.ctrlKey &&
          !event.shiftKey && !event.altKey && !event.metaKey) {
        event.preventDefault();
        command(consoleInput);
      }
    };

    const dialog = add(root, "dialog", "", "terminal-dialog");
    function dismiss() {
      if (!dialog.open) return;
      generation++;
      dialog.close();
      dialog.replaceChildren();
      opener?.focus();
    }

    function invalidate() {
      connecting = undefined;
      generation++;
      dismiss();
    }

    function stop() {
      invalidate();
      if (frameStop) frameStop.click();
      else context.stopRequested?.();
    }

    function showDialog(title, from, build) {
      opener = from;
      dialog.setAttribute("aria-label", title);
      const heading = add(dialog, "div", "", "dock-line");
      const emergency = button(heading, "STOP ALL", stop);
      emergency.className = "ws-danger";
      disable(emergency, !frameStop && !context.stopRequested && "Stop unavailable.");
      add(heading, "h2", title);
      const body = add(dialog, "div", "", "terminal-body");
      const buttons = add(dialog, "div", "", "dock-line");
      const cancel = button(buttons, "Cancel", dismiss);
      const focus = build(body, buttons);
      dialog.showModal();
      (focus || cancel).focus();
    }

    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    function shortcut(e) {
      if (!dialog.open || e.key !== "F12" || !e.ctrlKey || !e.shiftKey || e.altKey || e.metaKey) return;
      if (!frameStop && !context.stopRequested) return invalidate();
      e.preventDefault();
      e.stopImmediatePropagation();
      if (!e.repeat) stop();
    }
    doc.defaultView.addEventListener("keydown", shortcut, true);

    const selected = () => bindings.find(b => b.id === binding.value);
    const checked = () => devices.filter((d, index) => list.children[index].querySelector("input").checked);
    const current = area => ({ ...snapshot.access, context: area,
      documentId: snapshot.documentId, revision: snapshot.revision });

    function eventFor(id, request) {
      const event = Object.freeze({ id, request: Object.freeze(request), registryRevision: registry.revision,
        documentId: snapshot.documentId, revision: snapshot.revision });
      registry.resolve(event, current(id === "terminal.send" ? "terminal" : "document"));
      return event;
    }

    async function request(events, decisions) {
      const token = ++generation;
      say("Requested. Waiting for an update.");
      const replies = await Promise.all(events.map(async (event, index) => {
        const item = registry.resolve(event, current(event.id === "terminal.send" ? "terminal" : "document"));
        const prefix = event.request.port ? event.request.port + " · " : "";
        try {
          const reply = await invoke(event, item, decisions?.[index]);
          if (event.id === "inventory.connect" && token === generation &&
              !["requested", "connected"].includes(reply?.status)) connecting = undefined;
          return prefix + result(reply?.status);
        } catch {
          if (token === generation) connecting = undefined;
          return prefix + result(event.id === "terminal.send" ? "uncertain" : "unknown");
        }
      }));
      if (generation === token) say(replies.join(" · "));
    }

    function inventory(action, rows, focusAfterConnect = false) {
      connecting = undefined;
      const id = "inventory." + action;
      const why = reason(snapshot, id);
      if (why || !invoke || snapshot.connected === false) return say(why || "Inventory unavailable.");
      if (action === "scan") {
        ports.open = true;
        return request([eventFor(id, {})]);
      }
      if (!rows.length) return say(choose);
      const pending = rows.filter(d => d.connected === (action === "disconnect"));
      if (!pending.length) return say(action === "connect" ? "Already connected." : "Already disconnected.");
      const blocked = pending.find(busy);
      if (blocked) return say(blocked.port + " · " + busy(blocked));
      if (focusAfterConnect) connecting = pending[0];
      return request(pending.map(d => eventFor(id, { port: d.port })));
    }

    function draft(value) {
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
    }

    function command(field) {
      const parsed = parse(field.value);
      if (parsed.error) return say(parsed.error);
      const { action, port } = parsed;
      if (action === "empty") return;
      if (action === "send") return say(connect);
      if (field === input) draft("");
      else field.value = "";
      if (action === "help") return say(help);
      if (action === "scan") return inventory(action);
      const row = devices.find(d => d.port === (port || selected()?.port));
      if (action === "quit") {
        if (row?.connected) inventory("disconnect", [row]);
        shell.close();
        return;
      }
      if (!row) return say(port ? choose : "Already disconnected.");
      if (action === "connect" && row.connected) {
        focusSerial(b => b.port === port, doc.activeElement);
        return say("Already connected.");
      }
      inventory(action, [row], action === "connect");
    }

    function onReview(event, item, valid, from, consequence) {
      if (snapshot.connected === false) return say("Reconnect the workspace.");
      if (event.id !== "terminal.send") {
        if (!review) return say("Review unavailable.");
        const token = ++generation;
        return review(event, item, () => token === generation && valid(), from, consequence);
      }
      const parsed = parse(event.request.line);
      if (parsed.action !== "send") return command(input);
      const rows = target.value === "Device(s)" ? checked() :
        devices.filter(d => d.port === event.request.port);
      const scope = targets(rows, bindings);
      if (scope.error) return say(scope.error);
      if (!inspect || !invoke) return say("Serial review unavailable.");
      const events = scope.bindings.map(b => eventFor("terminal.send",
        { bindingId: b.id, port: b.port, device: b.device, line: parsed.line }));
      let previews;
      try {
        previews = events.map(e => inspect(e));
      } catch {
        return say("Command classification unavailable.");
      }
      if (previews.some(p => typeof p?.masked !== "string" || !p.masked ||
          !["", "lab-only", "illegal-tx"].includes(p.danger) || (p.danger && !p.warning))) {
        return say("Command classification unavailable.");
      }
      const qualifiers = [...new Set([...item.qualifiers, ...previews.map(p => p.danger).filter(Boolean)])];
      const flagged = qualifiers.length > 0;
      const token = ++generation;
      showDialog(flagged ? "Confirm dangerous command" : "Review serial command", from, (body, buttons) => {
        add(body, "strong", [...item.dangerClass, ...qualifiers].join(" · "), "ws-warning");
        events.forEach((e, i) => {
          const { masked, danger, warning } = previews[i];
          add(body, "div", [e.request.port, e.request.device, danger].filter(Boolean).join(" · "));
          add(body, "code", masked);
          if (warning) add(body, "div", warning, "ws-warning");
        });
        const answer = flagged ? add(add(body, "label", "Send this line? Type yes: "), "input") : null;
        const send = button(buttons, [item.label, ...item.dangerClass, ...qualifiers].join(" · "), () => {
          if (!valid() || generation !== token || (answer && answer.value.trim() !== "yes")) return;
          dismiss();
          draft("");
          request(events, previews.map((preview, i) => Object.freeze({
            event: events[i], danger: preview.danger, confirmed: true,
          })));
        });
        if (answer) {
          answer.autocomplete = "off";
          send.disabled = true;
          answer.oninput = () => { send.disabled = answer.value.trim() !== "yes"; };
        }
      });
    }

    function chooseCommand() {
      const template = snapshot.palette[palette.selectedIndex - 1];
      palette.selectedIndex = 0;
      if (!template) return;
      const fields = Array.from(template.line.matchAll(/<([^<>]+)>/g), m => m[1]);
      if (!fields.length) {
        draft(template.line);
        input.focus();
        return;
      }
      showDialog("Command parameters", palette, (body, buttons) => {
        add(body, "div", template.description || template.label);
        add(body, "code", template.line);
        const edits = fields.map(name => {
          const edit = add(add(body, "label", name), "input");
          if (/password|passphrase|secret|token|key|psk|pin/i.test(name)) edit.type = "password";
          edit.autocomplete = "off";
          edit.required = true;
          return edit;
        });
        button(buttons, "OK", () => {
          const blank = edits.find(edit => !edit.value.trim());
          if (blank) return blank.focus();
          let index = 0;
          const text = template.line.replace(/<([^<>]+)>/g, () => edits[index++].value.trim());
          if (edits.some(edit => edit.type === "password")) maskedDrafts.add(binding.value);
          dismiss();
          draft(text);
          input.focus();
        });
        return edits[0];
      });
    }

    function selection() {
      invalidate();
      const count = checked().length;
      all.checked = !!count && count === devices.length;
      all.indeterminate = !!count && count < devices.length;
      summary.textContent = "Devices · " + count + " of " + devices.length + " selected";
      for (const [action, node] of actions) {
        node.textContent = registry?.commands.find(c => c.id === node.dataset.command)?.label || "Unavailable";
        disable(node, reason(snapshot, node.dataset.command) ||
          ((!invoke || snapshot.connected === false) && "Inventory unavailable.") ||
          (action !== "scan" && !count && "Select devices."));
      }
      prompt.textContent = target.value === "Device(s)" ? count + " selected>" : (selected()?.port || "device") + ">";
    }

    function sync() {
      const b = selected();
      const host = b?.kind === "host";
      const denied = reason(snapshot, "inventory.terminal") || reason(snapshot, "terminal.send");
      if (host) target.value = "Computer";
      else if (target.value === "Computer") target.value = "Auto";
      target.options[2].disabled = !bindings.some(item => item.kind === "host");
      target.options[1].disabled = !!denied;
      ports.hidden = !!denied || host;
      local.hidden = !!denied || host || (!!b && !input.disabled);
      prompt.hidden = palette.hidden = host;
      palette.replaceChildren();
      add(palette, "option", "Command palette");
      if (!host && !denied) {
        for (const entry of snapshot.palette || []) {
          add(palette, "option", [entry.label, entry.danger].filter(Boolean).join(" · "));
        }
      }
      disable(palette, (!snapshot.palette?.length || input.disabled) && "No commands available.");
      input.type = maskedDrafts.has(binding.value) ? "password" : "text";
      input.placeholder = host ? "Type command and press Enter…" : "Type command or select from palette...";
      devices = denied ? [] : snapshot.devices || [];
      list.replaceChildren();
      for (const d of devices) {
        const label = add(list, "label");
        const check = add(label, "input");
        check.type = "checkbox";
        check.checked = d.port === b?.port;
        add(label, "span", d.port + (d.port === snapshot.preferred ? " (preferred)" : ""), "ws-data");
        add(label, "span", d.name || "Unknown");
        const state = busy(d) || (d.port_state === "gated" ? "Access gate" :
          d.connected ? "Connected" : "Disconnected");
        add(label, "span", state, state === "Connected" ? "ws-valid" : "ws-secondary");
      }
      all.disabled = !devices.length;
      if (!devices.length && !denied) add(list, "div", "No serial ports are available.");
      if (!denied && snapshot.preferred && !devices.some(d => d.port === snapshot.preferred)) {
        add(list, "div", "The preferred port is not available.");
      }
      selection();
      say(host ? "Computer · Host commands run locally." : denied ||
        (!b ? "Cyber Controller terminal. Type /help for commands." : ""));
    }

    function bind(id) {
      binding.value = id || "";
      binding.dispatchEvent(new Event("change"));
    }

    function focusSerial(match, from) {
      const matches = bindings.filter(b => b.kind === "serial" && match(b));
      target.value = "Auto";
      bind(matches.length === 1 ? matches[0].id : "");
      shell.open("terminal", from);
      if (matches.length === 1 && !input.disabled) input.focus();
      else if (!local.hidden) {
        say(connect);
        consoleInput.focus();
      } else binding.focus();
    }

    function openTerminal(event) {
      if (destroyed || event.id !== "inventory.terminal") throw Error("Terminal unavailable.");
      registry.resolve(event, current("document"));
      const { port } = event.request;
      const row = devices.find(d => d.port === port);
      const matches = bindings.filter(b => b.kind === "serial" && b.port === port);
      if (!row?.connected || matches.length !== 1 || matches[0].link !== "connected" ||
          (row.id && matches[0].device !== row.id)) throw Error("Serial Terminal unavailable.");
      focusSerial(b => b.port === port, doc.activeElement);
    }

    binding.addEventListener("change", sync);
    target.onchange = () => {
      if (target.value === "Computer") bind(bindings.find(b => b.kind === "host")?.id);
      else if (selected()?.kind === "host") bind("");
      else selection();
      if (target.value === "Device(s)") ports.open = true;
    };
    palette.onchange = chooseCommand;
    all.onchange = () => {
      for (const check of list.querySelectorAll("input")) check.checked = all.checked;
      selection();
    };
    list.onchange = selection;
    input.addEventListener("input", () => {
      invalidate();
      if (!input.value) maskedDrafts.delete(binding.value);
      input.type = maskedDrafts.has(binding.value) ? "password" : "text";
      say("");
    });
    sync();
    if (route?.dock === "terminal" || context.pane === "terminal") {
      focusSerial(b => b.device === device, context.opener);
    }

    return {
      ...shell, openTerminal,
      update(next) {
        if (destroyed || next.documentId !== snapshot.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= snapshot.revision) return false;
        const pending = connecting;
        const focused = panel.contains(doc.activeElement);
        if (Object.hasOwn(next, "registry")) registry = next.registry;
        snapshot = { ...next, registry };
        bindings = visibleBindings(snapshot);
        for (const id of maskedDrafts) {
          if (!bindings.some(b => b.id === id)) maskedDrafts.delete(id);
        }
        if (!bindings.some(b => b.kind === "serial")) consoleInput.value = "";
        shell.update({ ...snapshot, bindings });
        sync();
        if (pending && !panel.hidden && snapshot.connected !== false &&
            devices.some(d => d.connected && d.port === pending.port && d.id === pending.id)) {
          const matches = bindings.filter(b => b.kind === "serial" && b.link === "connected" &&
            b.port === pending.port && (!pending.id || b.device === pending.id));
          if (matches.length === 1) {
            target.value = "Auto";
            bind(matches[0].id);
            if (focused) input.focus();
          }
        }
        return true;
      },
      destroy() {
        destroyed = true;
        invalidate();
        doc.defaultView.removeEventListener("keydown", shortcut, true);
        dialog.remove();
        shell.destroy();
      },
    };
  }

  return Object.freeze({ version: 1, mount, parse, visibleBindings, targets, result });
});
