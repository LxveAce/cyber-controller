"use strict";

WorkspaceRoutes.registerExtension("lora", "parity-lo-ra-listener", (root, initial) => {
  const id = "lora.viewer";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const { signal } = life;
  const networks = { meshtastic: "Meshtastic", meshcore: "MeshCore", lorawan: "LoRaWAN" };
  const inspect = { view: "status", listener: "" };
  let context = initial;
  let listener = "";
  let generation = 0;
  let timer;
  let pending = false;
  let lastRecords;

  function add(parent, tag, text = "", cls = "") {
    const el = doc.createElement(tag);
    el.textContent = text;
    el.className = cls;
    parent.append(el);
    return el;
  }

  const panel = add(root, "section", "", "lora");
  panel.setAttribute("aria-label", "Mesh listener");
  const bar = add(panel, "div", "", "lr-line lr-top");
  const check = add(bar, "button");
  check.type = "button";
  const label = add(bar, "label", "Attach viewer", "lr-line");
  const view = add(label, "select");
  for (const [value, text] of [["status", "Detached"], ["packets", "Packets"],
    ["chat", "Chat (decode text)"], ["nodes", "Nodes"]]) {
    add(view, "option", text).value = value;
  }
  const status = add(bar, "strong");
  status.setAttribute("role", "status");
  const facts = add(panel, "div", "", "lr-note");
  const plan = add(panel, "div", "", "lr-note ws-secondary");
  const help = add(panel, "div", "", "lr-note ws-secondary");
  const output = add(panel, "section", "", "lr-details");
  output.setAttribute("aria-label", "Listener records");
  output.tabIndex = 0;

  function stop(message) {
    ++generation;
    clearTimeout(timer);
    pending = false;
    listener = "";
    view.value = "status";
    view.disabled = true;
    view.title = message;
    status.textContent = message;
    help.textContent = "";
    output.replaceChildren();
    lastRecords = null;
    output.hidden = true;
    check.disabled = false;
    check.title = "";
  }

  function describe(row) {
    const parts = [new Date(row.time * 1000).toLocaleTimeString(), networks[row.network],
      row.seq && "#" + row.seq, row.kind, row.node, row.name, row.short_name, row.role];
    if (row.mqtt) parts.push("Forwarded via MQTT");
    if (row.hops > 0) parts.push("Relayed · " + row.hops + (row.hops === 1 ? " hop" : " hops"));
    if (row.hops === 0 && !row.mqtt) parts.push("No radio relays");
    if (row.verified !== undefined) {
      parts.push(row.verified ? "Signature verified" : "Unverified announcement · no peer added");
    }
    if (row.position) {
      parts.push("Reported position " + row.position.join(", "));
      if (row.reportedAt) parts.push(new Date(row.reportedAt * 1000).toLocaleString());
    }
    if (row.origin) parts.push(row.origin, "Heard " + row.heard);
    if (row.rssi != null) parts.push(row.rssi + " dBm");
    if (row.text) parts.push(row.network === "meshcore" ? "Public" : row.to ? "To " + row.to : "Broadcast",
      row.sender || "Unknown sender", row.text);
    return parts.filter(Boolean).join(" · ");
  }

  function show(data) {
    listener = data.listener;
    const attached = data.view !== "status";
    const owner = data.drive == null ? "Standalone" : "Drive " + data.drive;
    facts.textContent = [data.radio || "No selected radio", data.phase, (data.drive != null || data.owner) && owner,
      "Receiver owner " + (data.owner || "unknown"), "Losses " + data.losses, "Resumes " + data.resumes]
      .filter(Boolean).join(" · ");
    plan.textContent = data.profiles.map(p => [p.current && "Now", p.region, networks[p.network],
      p.label, p.frequency / 1e6 + " MHz"].filter(Boolean).join(" ")).join(" · ");
    const message = data.reason || (attached ? "Viewer attached" : "Viewer detached") +
      " · Text decoding " + (data.decoding ? "active" : "off") + (attached ? "" : " at last check");
    if (status.textContent !== message) status.textContent = message;
    view.disabled = !listener;
    view.title = data.reason || "Select Detached or press Escape to leave the listener.";
    check.disabled = attached;
    check.title = attached ? "Detach the viewer to check another listener." : "";
    const policy = context.role !== "operator" ? "Operator access is required for text and positions." :
      data.drive == null ? "Standalone listening decodes text continuously." :
      "Chat enables drive text decoding. It expires three seconds after the last request for decoding.";
    help.textContent = data.reason ? "Check the listener again when reception resumes." :
      policy + " Escape detaches this viewer. The listener keeps running.";
    output.hidden = !attached;
    if (!attached) {
      lastRecords = null;
      return output.replaceChildren();
    }
    const content = JSON.stringify([data.view, data.total, data.dropped, data.records]);
    if (content === lastRecords) return;
    lastRecords = content;
    const fragment = doc.createDocumentFragment();
    add(fragment, "strong", data.records.length + " of " + data.total + " shown · " +
      data.dropped + " dropped · Newest first");
    add(fragment, "p", data.view === "chat" ?
      "Public text and sender names are unverified." :
      "Meshtastic reports are unverified. A MeshCore signature verifies the announcement. Personal identity is unknown.",
      "ws-secondary");
    if (!data.records.length) add(fragment, "p", data.view === "chat" ?
      "No messages received." : "No " + data.view + " received.");
    for (const record of data.records) add(fragment, "div", describe(record), "ws-data");
    output.replaceChildren(fragment);
  }

  async function read() {
    const ticket = ++generation;
    clearTimeout(timer);
    pending = true;
    const selected = view.value;
    if (selected === "status") {
      output.hidden = true;
      output.replaceChildren();
      check.disabled = true;
      view.disabled = true;
      status.textContent = "Checking listener…";
    }
    const result = await context.invoke(id, { view: selected, listener });
    if (ticket !== generation) return;
    pending = false;
    if (!result) {
      const reason = doc.getElementById("command-announcement")?.textContent;
      if (facts.textContent && !facts.textContent.startsWith("Last known")) {
        facts.textContent = "Last known · " + facts.textContent;
      }
      return stop(reason || "Listener stale. Check the listener again.");
    }
    show(result);
    if (selected === "status" && doc.activeElement === doc.body) {
      (listener ? view : check).focus();
    }
    if (selected !== "status") timer = setTimeout(read, 1000);
  }

  check.addEventListener("click", () => {
    listener = "";
    read();
  }, { signal });
  view.addEventListener("change", () => {
    lastRecords = null;
    output.replaceChildren();
    status.textContent = "Updating viewer…";
    read();
  }, { signal });
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && view.value !== "status") {
      event.preventDefault();
      view.value = "status";
      view.focus();
      read();
    }
  }, { signal });
  host.addEventListener("result", ({ detail }) => {
    if (!pending && !check.disabled && detail?.kind === "mesh-viewer" && detail.view === "status") {
      show(detail);
    }
  }, { signal });
  doc.addEventListener("visibilitychange", () => {
    if (doc.hidden && (pending || listener)) {
      stop("Viewer detached. Check the listener again.");
      facts.textContent = plan.textContent = "";
    }
  }, { signal });

  function update(next) {
    context = next;
    const reason = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Reconnect to check the listener." : next.registry.reason(id, next);
    const command = next.registry.commands.find(item => item.id === id);
    stop(reason || "Check the listener before attaching.");
    facts.textContent = plan.textContent = "";
    check.textContent = command?.label || "";
    check.hidden = !command;
    check.disabled = !!reason;
    check.title = reason || "";
    view.querySelector('[value="chat"]').disabled = next.role !== "operator";
    if (next.role !== "operator") help.textContent = "Operator access is required for text and positions.";
    next.requests[id] = inspect;
  }

  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      clearTimeout(timer);
      ++generation;
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
