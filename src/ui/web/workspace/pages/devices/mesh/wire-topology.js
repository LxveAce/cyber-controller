"use strict";

WorkspaceRoutes.registerExtension("mesh", "wire-topology", (root, initial) => {
  const host = root.closest("#document");
  const doc = root.ownerDocument;
  const life = new AbortController();
  const options = {signal: life.signal};
  const raw = host.querySelector(".work-results pre");
  const original = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const heading = doc.createElement("h3");
  heading.textContent = "Raw output";
  raw.before(heading);
  const unknown = "Unknown";
  let context;
  let pending;

  function add(parent, tag, text = "", className = "") {
    const element = doc.createElement(tag);
    element.className = className;
    element.textContent = text ?? unknown;
    parent.append(element);
    return element;
  }

  root.className = "mesh-page";
  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
  raw.style.overflow = "auto";
  const bar = add(root, "div", "", "mesh-line");
  add(bar, "a", "Open Messages").href = "/work/operate/messages";
  const recording = add(add(bar, "label", "Recording"), "select");
  const saved = add(bar, "button", "Read saved topology");
  const reload = add(bar, "button", "Refresh list");
  const line = add(root, "div", "", "mesh-line");
  const port = add(add(line, "label", "Meshtastic node"), "select");
  const refresh = add(line, "button", "Refresh status");
  const read = add(line, "button", "Read messages");
  const notice = add(root, "div", "", "ws-secondary");
  notice.setAttribute("role", "status");
  const body = add(root, "div");
  const actions = new Map([
    ["mesh.choose", reload], ["mesh.history", saved], ["mesh.refresh", refresh], ["mesh.inbox", read]
  ]);

  function controls() {
    context.requests["mesh.choose"] = {};
    context.requests["mesh.history"] = {recording: recording.value};
    context.requests["mesh.refresh"] = context.requests["mesh.inbox"] = {port: port.value};
    for (const [id, button] of actions) {
      const reason = context.registry.reason(id, context) || (!context.connected && "Reconnect first.") ||
        (pending && "Reading…") || (button === saved && !recording.value && "Choose a recording.") ||
        ((button === read || button === refresh) && !port.value && "Choose a node.");
      button.disabled = !!reason;
      button.title = reason || "";
    }
  }

  function choices(select, items, title, label) {
    const selected = select.value;
    select.replaceChildren();
    add(select, "option", title).value = "";
    for (const item of items) add(select, "option", label(item)).value = item.ref;
    if (items.some(item => item.ref === selected)) select.value = selected;
    select.disabled = !items.length;
  }

  function table(name, headings) {
    const grid = add(add(body, "div", "", "table-scroll"), "table");
    grid.style.minInlineSize = "var(--ws-list-min)";
    grid.setAttribute("aria-label", name);
    const header = grid.createTHead().insertRow();
    for (const heading of headings) add(header, "th", heading).scope = "col";
    const rows = grid.createTBody();
    return values => {
      const row = rows.insertRow();
      for (const value of values) {
        add(row, "td", value ?? unknown, value == null || value === unknown ? "ws-warning" : "");
      }
    };
  }

  function timestamp(at) {
    return Number.isFinite(at) ? new Date(at * 1000).toISOString().replace("T", " ").replace(".000Z", "Z") : unknown;
  }

  function history(result) {
    const {graph, packetLoss, nodeLoss} = result;
    const [health] = graph.health;
    notice.textContent = "Saved recording · " + health.session + " · " + health.close_state +
      " · End time " + timestamp(result.stopped);
    const facts = add(body, "dl", "", "mesh-facts");
    for (const [label, value, loss] of [
      ["Packets read", health.received], ["Identified events", graph.identified_events],
      ["Observations without ID", graph.unidentified_observations],
      ["Drops across all inputs", result.recordingDrops, true], ["Mesh drops", health.explicit_drops, true],
      ["Write faults", health.write_faults, true], ["Unreadable packets", packetLoss.unreadable, true],
      ["Unreadable nodes", nodeLoss.unreadable, true], ["Packets after end", result.afterEnd, true]
    ]) {
      const pair = add(facts, "div");
      add(pair, "dt", label, "ws-secondary");
      add(pair, "dd", value, value == null || (loss && value > 0) ? "ws-warning" : "");
    }
    if (packetLoss.truncated || nodeLoss.truncated) {
      add(body, "p", "Partial recording. More rows exist beyond the read limit.", "ws-warning");
    }
    const latest = new Map();
    const key = row => row.network + "/" + row.sender;
    for (const edge of graph.edges) latest.set(key(edge), edge);
    for (const node of result.nodes) {
      const prior = latest.get(key(node));
      if (!prior || node.lastSeen > (prior.at ?? prior.lastSeen)) latest.set(key(node), node);
    }
    add(body, "h3", "Latest observations in this read · " + latest.size);
    add(body, "p", "Hop counts do not identify relays. A saved observation cannot confirm a current link.", "ws-secondary");
    if (!latest.size) {
      add(body, "p", "No readable mesh peers in this recording.");
      return;
    }
    const append = table("Saved topology", ["Network", "Sender", "Path", "Hops", "Observed (UTC)", "Age at end"]);
    for (const row of latest.values()) {
      const path = row.path === "direct" ? "Direct" : row.path === "reported" ? "Reported hops" : unknown;
      const at = row.at ?? row.lastSeen;
      const age = result.stopped != null && at <= result.stopped ? Math.floor(result.stopped - at) + " s" : unknown;
      append([row.network, row.sender, path, row.hops, timestamp(at), age]);
    }
  }

  function status({status, nodes}) {
    const report = CCMesh.report(status, nodes, status.port);
    if (!report) {
      notice.textContent = status.message || nodes?.message || "Node unavailable. Refresh the list.";
      return;
    }
    const age = status.freshness.age_s;
    notice.textContent = status.port + " · " + status.identity.name + " · Last heard " +
      (Number.isFinite(age) ? age + " s ago" : unknown) + " · " + CCMesh.battery(status.battery);
    add(body, "h3", "Known neighbours · " + report.peers.length);
    if (!report.peers.length) return;
    const append = table("Node report", ["Node", "Role", "Direct link", "Reported hops", "Last heard (node clock)"]);
    for (const peer of report.peers) {
      append([peer.long_name || peer.node_id, peer.role, CCMesh.direct(peer) ? "Direct" : unknown,
        peer.hops_away, timestamp(peer.last_heard_epoch)]);
    }
  }

  function inbox(data) {
    const messages = CCMesh.inboxRows(data, data.port);
    if (!messages) {
      notice.textContent = "Message list unavailable. Read messages again.";
      return;
    }
    notice.textContent = data.port + " · " + data.kept + " kept · " + data.dropped +
      " dropped since the last clear. Message text withheld.";
    if (!messages.length) {
      add(body, "p", "No messages on this port.");
      return;
    }
    const append = table("Local messages", ["Time (UTC)", "From", "To", "Channel", "State"]);
    for (const item of messages) {
      const outgoing = item.direction === "out";
      append([timestamp(item.at), outgoing ? "You" : item.from_id, item.to_id, item.channel,
        outgoing ? CCMesh.outcome(item) : "Received"]);
    }
  }

  function render({detail}) {
    if (detail !== context.document.result) return;
    heading.textContent = "Raw output";
    raw.scrollTop = 0;
    body.replaceChildren();
    if (detail.kind === "mesh-choices") {
      choices(recording, detail.recordings, !detail.libraryAvailable ? "Library unavailable" :
        detail.recordings.length ? "Choose a recording" : "No saved recordings", row => row.id + " · " + row.state);
      choices(port, detail.ports, detail.ports.length ? "Choose a node" : "No registered nodes", row => row.port);
      notice.textContent = context.registry.reason("mesh.history", context) ||
        "Choose a saved recording or read a registered node’s local reports.";
    } else if (detail.kind === "mesh-history" && detail.ref === recording.value) history(detail);
    else if (detail.kind === "mesh-status" && detail.ref === port.value) status(detail);
    else if (detail.kind === "mesh-inbox" && detail.ref === port.value) inbox(detail.inbox);
    else {
      heading.textContent = "Raw output from previous selection";
      notice.textContent = "Selection changed. Read the selected source again.";
    }
    controls();
  }

  async function invoke(id) {
    if (actions.get(id).disabled) return;
    const request = context.requests[id];
    pending = request;
    if (raw.textContent) heading.textContent = "Previous raw output";
    controls();
    body.replaceChildren();
    notice.textContent = "Reading…";
    try {
      const result = await context.invoke(id, request);
      if (pending === request && !result) notice.textContent = "Read unavailable. Check access or reopen Mesh.";
    } finally {
      if (pending === request) {
        pending = null;
        controls();
      }
    }
  }

  function update(next) {
    context = next;
    pending = null;
    if (raw.textContent) heading.textContent = "Previous raw output";
    choices(port, [], "No node selected");
    choices(recording, [], "No recording selected");
    body.replaceChildren();
    notice.textContent = next.connected ? "Loading choices…" : "Offline. Reconnect to read reports.";
    controls();
    if (next.connected) queueMicrotask(() => {
      if (!life.signal.aborted && next === context) invoke("mesh.choose");
    });
  }

  host.addEventListener("result", render, options);
  for (const [id, button] of actions) button.addEventListener("click", () => invoke(id), options);
  for (const select of [recording, port]) select.addEventListener("change", () => {
    heading.textContent = "Previous raw output";
    body.replaceChildren();
    notice.textContent = select === recording ? "Read the selected recording." : "Refresh status or read messages.";
    controls();
  }, options);
  update(initial);
  return {update, unmount() {
    life.abort();
    pending = null;
    for (const id of actions.keys()) delete context.requests[id];
    heading.remove();
    Object.assign(raw.style, original);
    root.replaceChildren();
  }};
});
