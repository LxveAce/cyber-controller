"use strict";

WorkspaceRoutes.registerExtension("lora", "parity-lo-ra-peer-detail", (root, initial) => {
  const id = "lora.peer";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const life = new AbortController();
  const { signal } = life;
  let context = initial;
  let listener = "";
  let generation = 0;

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "lora");
  panel.setAttribute("aria-label", "Node details");
  const bar = add(panel, "div", "", "lr-line lr-top");
  const refresh = add(bar, "button");
  refresh.type = "button";
  const label = add(bar, "label", "Reported node", "lr-line");
  const select = add(label, "select");
  select.setAttribute("aria-label", "Reported node");
  const status = add(bar, "strong");
  status.setAttribute("role", "status");
  const detail = add(panel, "section", "", "lr-details");
  detail.setAttribute("aria-label", "Selected node");

  function clear(message) {
    ++generation;
    detail.replaceChildren();
    detail.hidden = true;
    status.textContent = message;
    if (context.document.result?.kind === "lora-peer") raw.textContent = "";
  }

  function reset(message) {
    clear(message);
    listener = "";
    select.replaceChildren();
    select.disabled = true;
    context.requests[id] = { peer: "", listener: "" };
  }

  function describe(peer) {
    const time = seconds => new Date(seconds * 1000).toISOString();
    const point = coords => coords ? coords.join(", ") : "Unknown";
    const row = text => add(detail, "div", text, "ws-data");
    add(detail, "h2", [peer.name, peer.short, peer.key].filter(Boolean).join(" · "));
    row("Role " + (peer.role || "Unknown") + " · Source " + peer.origin);
    row("First heard " + time(peer.first) + " · Last heard " + time(peer.last) + " · Count " + peer.heard);
    const hops = peer.hops == null ? "Unknown" : peer.hops === 0 ? "0 (direct)"
      : peer.hops + (peer.hops === 1 ? " relay" : " relays");
    const earlier = peer.bestAt != null && peer.bestAt < peer.last;
    row("Hops at best signal " + hops + (earlier ? " · Earlier sighting " + time(peer.bestAt) : ""));
    if ("position" in peer) {
      const when = peer.position ? " · " + time(peer.reported) : "";
      const stale = peer.position && peer.reported < peer.last;
      row("Reported position " + point(peer.position) + when +
        (stale ? " · Stale position from an earlier sighting" : ""));
      row("Receiver at best signal " + point(peer.receiver));
    } else {
      add(detail, "p", "Operator access is required for positions.", "ws-secondary");
    }
    add(detail, "p", "Reports do not verify personal identity. Press Escape to close details.", "ws-secondary");
    detail.hidden = false;
  }

  async function read() {
    const peer = select.value;
    const request = { peer, listener: peer ? listener : "" };
    context.requests[id] = request;
    clear("Reading node reports…");
    const ticket = generation;
    const result = await context.invoke(id, request);
    if (signal.aborted || ticket !== generation) return;
    if (!result) {
      const reason = doc.getElementById("command-announcement").textContent;
      reset(reason || "Node reports unavailable. Refresh to try again.");
      return;
    }
    listener = result.listener;
    const options = doc.createDocumentFragment();
    add(options, "option", "Choose a node").value = "";
    for (const item of result.choices) {
      add(options, "option", [item.name, item.key].filter(Boolean).join(" · ")).value = item.key;
    }
    select.replaceChildren(options);
    select.value = peer;
    select.disabled = !result.choices.length;
    status.textContent = [result.radio, result.choices.length + " of " + result.total +
      (result.total === 1 ? " node" : " nodes"),
      result.total > result.choices.length && "Newest reports only",
      result.dropped && result.dropped + " updates dropped",
      !result.total && "No nodes heard yet. Refresh to check again."].filter(Boolean).join(" · ");
    if (result.detail) describe(result.detail);
  }

  function close() {
    select.value = "";
    context.requests[id] = { peer: "", listener: "" };
    clear("Node details closed. Choose a node to reopen.");
    select.focus();
  }

  refresh.addEventListener("click", read, { signal });
  select.addEventListener("change", () => select.value ? read() : close(), { signal });
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && select.value) {
      event.preventDefault();
      close();
    }
  }, { signal });
  host.addEventListener("result", ({ detail: data }) => {
    if (data?.kind === "lora-peer" && data.detail && data.detail.key !== select.value) {
      raw.textContent = "";
    }
    if (refresh.disabled || !listener) return;
    if (data?.peers && data.listener) {
      if (data.conflict) reset(data.conflict);
      else read();
    } else if (data?.available !== undefined) {
      if (data.available && data.running) read();
      else reset("Listener unavailable. Refresh node details when listening resumes.");
    }
  }, { signal });

  function update(next) {
    context = next;
    const reason = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Stale reports. Reconnect and refresh." : next.registry.reason(id, next);
    const command = next.registry.commands.find(item => item.id === id);
    refresh.textContent = command?.label || "";
    refresh.hidden = !command;
    refresh.disabled = !!reason;
    refresh.title = reason || "";
    if (reason || !listener) reset(reason || "Refresh to choose a reported node.");
    else return read();
  }

  update(initial);
  return { update, unmount() {
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  } };
});
