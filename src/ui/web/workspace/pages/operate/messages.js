(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCMessages = factory();
})(globalThis, function () {
  "use strict";

  const networks = { meshtastic: "Meshtastic", meshcore: "MeshCore" };
  const names = [
    ["alias_mt", "Meshtastic", 39],
    ["short_mt", "Short name", 4],
    ["alias_mc", "MeshCore", 31],
  ];
  const reasons = {
    disabled: "Enable public sending and save preferences.",
    radio: "Start listening outside a drive to send.",
    "no turn": "Wait for this network or change the listening plan.",
    "unavailable region": "Sending is unavailable in this region.",
    band: "This channel is receive only.",
  };

  function delivery(state, mine) {
    if (!mine) return state || "Received";
    switch (state) {
      case "queued": return "Queued · Delivery unknown";
      case "sending": return "Sending · Delivery unknown";
      case "failed": return "Failed";
      case "sent": return "Sent · Delivery unknown";
      case "heard": return "Relay heard · Delivery unknown";
      default: return "Delivery unknown";
    }
  }

  function timeline(chat, mesh, port) {
    const rows = [];
    const seen = new Map();
    function append(message, identity) {
      const key = identity && JSON.stringify(identity);
      if (key && seen.has(key)) {
        seen.get(key).duplicates++;
        return;
      }
      const row = { ...message, duplicates: 0 };
      rows.push(row);
      if (key) seen.set(key, row);
    }
    for (const m of [...chat.rows, ...chat.outgoing]) {
      if (!Object.hasOwn(networks, m.network)) continue;
      const sender = m.sender_node || m.sender;
      append(m, m.id && sender && ["chat", m.network, sender, m.mine, m.id]);
    }
    if (port && mesh?.port === port && mesh.kept === mesh.messages?.length) {
      for (const m of mesh.messages) {
        if (m.port !== port || m.direct !== false || m.to_id !== "broadcast") continue;
        const mine = m.direction === "out";
        if (!mine && m.direction !== "in") continue;
        const identified = !mine && m.session_id != null && m.from_num != null && m.packet_id;
        append({ network: "meshtastic", sender: m.from_id, time_utc: m.at, text: m.text,
          mine, state: m.state, channel: m.channel },
          identified && ["mesh", m.session_id, m.from_num, m.packet_id]);
      }
    }
    return rows.sort((a, b) => b.time_utc - a.time_utc);
  }

  function preferenceDraft(values, saved) {
    const result = { sending: values.sending };
    for (const [key, label, limit] of names) {
      const value = values[key].replace(/[\p{C}\s]+/gu, " ").trim();
      if ((!value && values[key]) || new TextEncoder().encode(value).length > limit) {
        throw new Error(label + " needs a printable name of at most " + limit + " bytes.");
      }
      if (key === "alias_mc" && value.includes(":")) throw new Error("Remove the colon from MeshCore.");
      result[key] = value || saved[key];
    }
    return result;
  }

  function parseLine(line) {
    try {
      const data = JSON.parse(line);
      if (data && Object.keys(data).length === 2 && Object.hasOwn(networks, data.network)
          && typeof data.network === "string" && typeof data.text === "string"
          && !data.text.includes("\r")) return data;
    } catch {
      return null;
    }
    return null;
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    let current, fixture, device, saved, pending;
    let revision = 0;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    function button(parent, text, action) {
      const node = add(parent, "button", text);
      node.type = "button";
      node.onclick = action;
      return node;
    }

    function disable(node, reason) {
      node.disabled = !!reason;
      node.title = reason || "";
      node.setAttribute("aria-description", node.title);
    }

    function field(parent, label, tag = "input") {
      const wrapper = add(parent, "label", label);
      const input = add(wrapper, tag);
      input.setAttribute("aria-label", label);
      return input;
    }

    const page = add(root, "section", "", "op-messages");
    page.setAttribute("aria-label", "Chat");
    const heading = add(page, "div", "", "msg-row msg-head");
    add(heading, "h2", "Chat");
    add(heading, "strong", "Synthetic fixture · No radio traffic", "ws-warning");
    const connection = add(heading, "span", "", "msg-end");
    const layout = add(page, "div", "", "msg-layout");
    const conversation = add(layout, "section");
    const title = add(conversation, "div", "", "msg-row msg-head");
    add(title, "h3", "Messages");
    const count = add(title, "span", "", "msg-end ws-secondary");
    const feed = add(conversation, "ol");
    feed.tabIndex = 0;
    feed.setAttribute("aria-label", "Public messages, newest first");

    const form = add(layout, "section", "", "msg-compose");
    add(form, "h3", "Public message", "msg-head");
    const fields = add(form, "div", "", "msg-fields");
    const network = field(fields, "Network", "select");
    for (const [key, label] of Object.entries(networks)) add(network, "option", label).value = key;
    const budget = add(fields, "span", "", "ws-secondary");
    const draft = field(fields, "Public message (160 characters)", "textarea");
    draft.maxLength = 160;
    draft.rows = 3;
    const actions = add(fields, "div", "", "msg-row");
    const send = button(actions, "", () => review("messages.send"));
    const stop = button(actions, "", stopSending);
    const length = add(actions, "span", "", "msg-end ws-secondary");
    const reason = add(fields, "span", "", "ws-warning");
    reason.setAttribute("role", "status");
    const line = field(fields, "Request · TX · lab-only");
    line.className = "ws-data";
    const commands = add(fields, "div", "", "msg-row");
    const copy = button(commands, "Copy", async () => {
      try {
        await current.copy(line.value);
        result.textContent = "Request copied.";
      } catch {
        result.textContent = "Copy unavailable. Select the request to copy it.";
      }
    });
    const history = add(commands, "select");
    history.setAttribute("aria-label", "History");
    add(history, "option", "History");
    const run = button(commands, "Run · TX", () => send.click());
    const result = add(fields, "output", "", "ws-warning");
    const stopped = add(fields, "output");
    add(form, "h3", "Public identity", "msg-head");
    const prefs = add(form, "div", "", "msg-fields");
    const aliases = names.map(([, label]) => field(prefs, label));
    add(prefs, "span", "Blank fields keep the saved names.", "ws-secondary");
    const enable = field(prefs, "Enable public sending · TX · lab-only");
    enable.type = "checkbox";
    enable.parentElement.className = "msg-row";
    enable.parentElement.prepend(enable);
    const save = button(prefs, "", () => review("messages.save"));
    const preferenceStatus = add(prefs, "output");

    const dialog = add(page, "dialog");
    const top = add(dialog, "div", "", "msg-row");
    const headingText = add(top, "h3");
    const emergency = button(top, "STOP ALL", () => {
      dismiss();
      current.requestStop();
    });
    emergency.className = "emergency msg-end";
    const details = add(dialog, "div", "", "msg-review");
    const decisions = add(dialog, "div", "", "msg-row");
    const cancel = button(decisions, "Cancel", dismiss);
    const confirm = button(decisions, "", accept);
    cancel.autofocus = true;
    dialog.oncancel = dismiss;

    function command(id) {
      return current.registry?.commands.find(item => item.id === id);
    }

    function blocked(id) {
      if (!current.registry || current.capabilities?.fixture !== true || !fixture) {
        return "Unavailable. Select a synthetic chat fixture.";
      }
      const denied = current.registry.reason("messages.chat", current) || current.registry.reason(id, current);
      if (denied || id === "messages.chat") return denied;
      if (current.document?.readOnly) return "Read-only document.";
      if (current.connected !== true) return "Offline. Reconnect to continue.";
      if (!device) return "Choose a simulated device.";
      if (device.connected !== true) return "Device offline. Reconnect to continue.";
      if (id === "messages.stop") return "";
      if (!saved) return "Public identity unavailable.";
      if (id === "messages.save") return "";
      if (!Array.isArray(fixture.chat?.rows) || !Array.isArray(fixture.chat?.outgoing)) return "Messages unavailable.";
      if (saved.sending !== true) return reasons.disabled;
      const p = fixture.chat?.permissions?.[network.value];
      if (p?.ok !== true || p.danger !== "lab-only") return reasons[p?.reason] || "Sending unavailable.";
      if (p.used_s >= p.allowed_s) return "Hourly airtime limit reached.";
      const request = parseLine(line.value);
      if (!request || request.network !== network.value || request.text !== draft.value) {
        return "Custom request. Check the network and message.";
      }
      if (!draft.value.replace(/[\p{C}\s]/gu, "")) return "Enter a public message.";
      if (draft.value.length > 160) return "Use at most 160 characters.";
      return "";
    }

    function eventFor(id, request) {
      const { registry, documentId, revision } = current;
      const event = { id, request, documentId, revision, registryRevision: registry.revision };
      registry.resolve(event, current);
      return event;
    }

    function refresh() {
      const why = blocked("messages.send");
      disable(send, why);
      disable(run, why);
      disable(stop, blocked("messages.stop"));
      disable(save, blocked("messages.save"));
      for (const input of [...aliases, enable]) disable(input, save.title);
      disable(copy, blocked("messages.chat") || (!current.copy && "Clipboard unavailable."));
      disable(history, history.length < 2 && "No previous requests.");
      length.textContent = draft.value.length + " / 160";
      reason.textContent = why || "";
      const p = fixture?.chat?.permissions?.[network.value];
      budget.textContent = p ? [
        p.danger, Number.isFinite(p.frequency_hz) && p.frequency_hz / 1e6 + " MHz",
        Number.isFinite(p.used_s) && Number.isFinite(p.allowed_s)
          && p.used_s.toFixed(2) + " of " + p.allowed_s + " s used this hour",
      ].filter(Boolean).join(" · ") : "Airtime unknown";
    }

    function dismiss() {
      const opener = pending?.opener;
      pending = null;
      if (dialog.open) dialog.close();
      details.replaceChildren();
      opener?.focus();
    }

    function edit() {
      revision++;
      dismiss();
      line.value = JSON.stringify({ network: network.value, text: draft.value });
      refresh();
    }

    function readPreferences() {
      const values = { sending: enable.checked };
      names.forEach(([key], i) => { values[key] = aliases[i].value; });
      return preferenceDraft(values, saved);
    }

    function showIdentity() {
      names.forEach(([key], i) => { aliases[i].value = saved?.[key] || ""; });
      enable.checked = saved?.sending === true;
    }

    function review(id) {
      if (pending || blocked(id)) return;
      const sending = id === "messages.send";
      const action = command(id);
      let request;
      try {
        request = sending ? parseLine(line.value) : readPreferences();
      } catch (error) {
        preferenceStatus.textContent = error.message;
        return;
      }
      pending = { event: eventFor(id, request), revision, opener: doc.activeElement };
      headingText.textContent = sending ? "Confirm public message" : "Confirm preferences";
      dialog.setAttribute("aria-label", headingText.textContent);
      add(details, "strong", [action.label, ...action.dangerClass, ...action.qualifiers].join(" · "), "ws-danger");
      add(details, "div", "Simulation · " + device.label + " · Revision " + current.revision + "." + revision);
      if (sending) {
        const sender = request.network === "meshtastic" ? saved.alias_mt : saved.alias_mc;
        add(details, "div", "Public to everyone on " + networks[request.network] + " as " + (sender || "Unknown"));
        add(details, "div", budget.textContent);
        add(details, "div", request.text, "msg-text");
      } else {
        for (const [key, label] of names) add(details, "div", label + " · " + (request[key] || "Unknown"));
        add(details, "div", request.sending ? "Enable public sending · TX · lab-only" : "Disable public sending");
      }
      add(details, "code", JSON.stringify(request));
      add(details, "div", "Only the simulated chat changes. Nothing leaves this page.");
      confirm.textContent = sending ? "Send publicly · TX" : "Save preferences · WRITES";
      dialog.showModal();
      cancel.focus();
    }

    function accept() {
      if (!pending) return;
      const { event, revision: reviewed } = pending;
      const { id, request } = event;
      if (revision !== reviewed || blocked(id)) return dismiss();
      current.registry.resolve(event, current);
      dismiss();
      if (id === "messages.save") {
        if (fixture.saveError) {
          preferenceStatus.textContent = fixture.saveError;
          return;
        }
        fixture.identity = saved = request;
        showIdentity();
        preferenceStatus.textContent = "Preferences saved for this simulation.";
        refresh();
        return;
      }
      const reply = fixture.sendResult;
      if (reply?.ok === false) {
        result.textContent = "Not sent. " + (reasons[reply.error] || reply.error || "Check the request.");
        return;
      }
      const state = reply?.ok === true ? reply.state : "unknown";
      const status = delivery(state, true);
      const item = add(history, "option", networks[request.network] + " · " + request.text);
      item.value = JSON.stringify(request);
      result.textContent = ["TX", status, reply?.identity_notice].filter(Boolean).join(" · ");
      fixture.chat.outgoing.unshift({ ...request, mine: true, state, time_utc: reply?.time_utc });
      showMessages();
      if (reply?.ok === true && ["queued", "sending", "sent", "heard"].includes(state)) draft.value = "";
      edit();
    }

    function stopSending() {
      dismiss();
      if (blocked("messages.stop")) return;
      eventFor("messages.stop", {});
      stopped.textContent = fixture.stopResult?.ok === true
        ? "Stop requested. A transmission in progress may finish."
        : fixture.stopResult?.error || "Stop state unknown. Check the device.";
    }

    function showMessages() {
      feed.replaceChildren();
      count.textContent = "";
      const denied = blocked("messages.chat");
      if (denied || !Array.isArray(fixture.chat?.rows) || !Array.isArray(fixture.chat?.outgoing)) {
        add(feed, "li", denied || "Messages unavailable. Reload the fixture.");
        return;
      }
      eventFor("messages.chat", {});
      const { chat, mesh } = fixture;
      const rows = timeline(chat, mesh, device?.port);
      count.textContent = rows.length + " shown · LoRa drops " + (chat.dropped ?? "Unknown")
        + " · Mesh drops " + (device?.port && mesh?.port === device.port ? mesh.dropped ?? "Unknown" : "Unknown");
      if (!rows.length) add(feed, "li", "No public messages yet.");
      for (const m of rows) {
        const entry = add(feed, "li");
        const meta = add(entry, "div", "", "msg-row");
        add(meta, "strong", m.mine ? "You" : m.sender || "Unknown");
        add(meta, "span", networks[m.network] + (m.channel != null ? " · Channel " + m.channel : ""), "ws-secondary");
        const date = new Date(m.time_utc * 1000);
        add(meta, "span", Number.isFinite(m.time_utc) && Number.isFinite(+date)
          ? date.toISOString().slice(0, 19).replace("T", " ") + " UTC" : "Time unknown", "msg-end ws-data ws-secondary");
        add(entry, "div", m.text, "msg-text");
        const status = [
          m.mine && "TX", delivery(m.state, m.mine),
          m.duplicates && "Duplicate × " + m.duplicates, m.repeats && "Repeats " + m.repeats, m.detail,
        ].filter(Boolean).join(" · ");
        add(entry, "div", status, m.state === "failed" ? "ws-danger" :
          m.mine || m.duplicates ? "ws-warning" : "ws-secondary");
      }
    }

    function update(next) {
      if (life.signal.aborted || next.documentId !== context.documentId || !Number.isSafeInteger(next.revision)
          || next.revision <= (current?.revision ?? -1)) return false;
      dismiss();
      const changed = current && (current.currentDevice !== next.currentDevice || current.role !== next.role);
      current = next;
      device = current.devices?.find(d => d.id === current.currentDevice);
      const offline = !current.connected || !device?.connected;
      connection.textContent = !device ? "No device" : offline ? "Offline · Last snapshot" : device.label;
      if (!offline || changed || !fixture) fixture = structuredClone(current.fixture);
      const denied = blocked("messages.chat");
      if (denied) fixture = null;
      for (const input of [network, draft, line]) disable(input, denied);
      if (denied || changed) {
        draft.value = "";
        history.length = 1;
        result.textContent = stopped.textContent = "";
      }
      saved = fixture?.identity ? { ...fixture.identity } : null;
      preferenceStatus.textContent = "";
      showIdentity();
      for (const [control, id] of [[save, "messages.save"], [send, "messages.send"], [stop, "messages.stop"]]) {
        const item = command(id);
        control.textContent = item ? [item.label, ...item.dangerClass, ...item.qualifiers].join(" · ") : "Unavailable";
      }
      showMessages();
      edit();
      return true;
    }

    network.onchange = draft.oninput = edit;
    for (const input of [...aliases, enable]) input.oninput = () => {
      dismiss();
      revision++;
      preferenceStatus.textContent = "Unsaved preferences";
    };
    line.oninput = () => {
      dismiss();
      revision++;
      const data = parseLine(line.value);
      if (data) {
        network.value = data.network;
        draft.value = data.text;
      }
      refresh();
    };
    history.onchange = () => {
      if (!history.selectedIndex) return;
      line.value = history.value;
      history.selectedIndex = 0;
      line.oninput();
      draft.focus();
    };
    page.onkeydown = event => {
      if (event.isComposing || event.altKey || event.metaKey) return;
      if (dialog.open && event.key === "Tab") {
        if (event.shiftKey && event.target === emergency) {
          event.preventDefault();
          confirm.focus();
        } else if (!event.shiftKey && event.target === confirm) {
          event.preventDefault();
          emergency.focus();
        }
        return;
      }
      if (event.key === "F5" && event.shiftKey && !event.ctrlKey) {
        event.preventDefault();
        if (!event.repeat) stopSending();
      } else if (!dialog.open && ((event.key === "Enter" && event.ctrlKey) || event.key === "F5")) {
        event.preventDefault();
        if (!event.repeat) send.click();
      }
    };
    doc.addEventListener("cancelConfirmation", dismiss, { signal: life.signal });
    doc.addEventListener("deviceChanged", ({ detail }) => {
      if (detail.documentId === current.documentId && detail.revision === current.revision
          && detail.deviceId !== current.currentDevice) dismiss();
    }, { signal: life.signal });
    update(context);
    return { update, destroy() {
      life.abort();
      dismiss();
      page.remove();
    } };
  }

  return { version: 1, mount, timeline, delivery, preferenceDraft, parseLine };
});
