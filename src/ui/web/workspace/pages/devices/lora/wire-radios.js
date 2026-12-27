"use strict";

WorkspaceRoutes.registerExtension("lora", "wire-radios", (root, initial) => {
  const id = "lora.peers";
  const host = root.closest("#document") || root.parentElement;
  const life = new AbortController();
  const { signal } = life;
  let context = initial;
  let blocked;

  function add(parent, tag, text = "", className = "") {
    const element = root.ownerDocument.createElement(tag);
    element.textContent = text;
    element.className = className;
    parent.append(element);
    return element;
  }

  root.dataset.workspace = "";
  root.className = "lora";
  const bar = add(root, "div", "", "lr-line lr-top");
  const refresh = add(bar, "button");
  refresh.type = "button";
  add(bar, "a", "Open Messages").href = "/work/operate/messages";
  add(bar, "a", "Open LoRa packets").href = "/work/scan/lora-packets";
  add(bar, "a", "Open Drive").href = "/work/capture/drive";
  const label = add(bar, "label", "", "lr-line");
  const pin = add(label, "input");
  pin.type = "checkbox";
  const target = add(label, "span");
  const status = add(bar, "strong");
  status.setAttribute("role", "status");
  const report = add(root, "section");
  report.setAttribute("aria-label", "LoRa session report");
  const raw = host.querySelector(".work-results pre");
  const previous = raw && { maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow };
  if (raw) {
    raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
    raw.style.overflow = "auto";
  }

  function clear(message) {
    status.textContent = message;
    report.replaceChildren();
  }

  function render({ listener, radios, owners_known, conflict, peers, observed_at }) {
    const time = new Date(observed_at * 1000);
    const lost = listener.health.phase === "selection";
    const description = conflict ? ["Reception unverified", listener.radio_id, listener.reason].filter(Boolean).join(" · ") :
      CCLora.listeningStatus({ ...listener, available: true }, lost);
    clear(description + " · Snapshot " + time.toLocaleTimeString());
    if (!pin.checked) {
      label.hidden = !listener.running || !!conflict;
      pin.value = listener.radio_id;
      target.textContent = "Require listener on " + pin.value;
    }
    if (conflict) add(report, "p", conflict, "lr-note ws-warning");
    if (listener.session_id != null) {
      add(report, "p", "Drive controls this radio.", "lr-note ws-warning");
    }
    if (!radios) {
      add(report, "p", "USB radio inventory unavailable.", "lr-note ws-warning");
    } else {
      if (!radios.length) add(report, "p", "No USB radios reported.", "lr-note ws-secondary");
      for (const radio of radios) {
        const row = add(report, "div", "", "lr-line");
        add(row, "span", radio.id, "ws-data");
        add(row, "span", radio.label);
        const owner = radio.owner ? "In use by " + radio.owner + "." :
          owners_known ? "No owner reported" : "Owner unknown";
        add(row, "span", owner, radio.owner || !owners_known ? "ws-warning" : "ws-secondary");
      }
    }
    const count = peers.rows.length;
    const summary = add(report, "div", "", "lr-line lr-top");
    add(summary, "strong", count + " of " + listener.nodes + (listener.nodes === 1 ? " peer shown" : " peers shown"));
    add(summary, "span", listener.packets + (listener.packets === 1 ? " packet" : " packets"));
    add(summary, "span", peers.dropped + (peers.dropped === 1 ? " update dropped" : " updates dropped"),
      peers.dropped ? "ws-warning" : "");
    if (!count) return add(report, "p", "No peers reported.", "lr-note");
    if (count < listener.nodes) add(report, "p", "Only the most recent peers are shown.", "lr-note ws-warning");

    const table = add(add(report, "div", "", "table-scroll"), "table");
    table.setAttribute("aria-label", "Reported peers");
    const header = table.createTHead().insertRow();
    for (const title of ["Node", "Network", "Origin", "Heard", "Age at snapshot", "Best signal"]) {
      add(header, "th", title).scope = "col";
    }
    const body = table.createTBody();
    for (const peer of peers.rows) {
      const fields = CCLora.peerRow(peer, time.getTime());
      const row = body.insertRow();
      row.dataset.key = fields["peer.key"];
      add(row, "th", peer.name ? peer.name + " · " + peer.node_id : peer.node_id).scope = "row";
      add(row, "td", fields["peer.network"]);
      add(row, "td", fields["peer.origin"] ?? "Unknown");
      add(row, "td", peer.heard, "ws-number");
      add(row, "td", fields["peer.age"] ?? "Unknown");
      add(row, "td", fields["peer.signal"] ?? "Unknown");
    }
  }

  function update(next) {
    context = next;
    root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.connected === false || next.stale
      ? "Reconnect and refresh." : next.registry.reason(id, next);
    const command = next.registry.commands.find(item => item.id === id);
    refresh.hidden = !command;
    refresh.textContent = command?.label || "";
    refresh.title = blocked || "";
    refresh.disabled = !!blocked;
    label.hidden = true;
    pin.disabled = false;
    pin.checked = false;
    next.requests[id] = { radio_id: "" };
    clear(blocked || "Refresh to check radio owners and reported peers.");
  }

  pin.addEventListener("change", () => {
    context.requests[id] = { radio_id: pin.checked ? pin.value : "" };
    clear("Selection changed. Refresh radios and peers.");
  }, { signal });

  host.addEventListener("result", ({ detail }) => {
    if (blocked) return;
    if (detail?.listener && detail.peers) render(detail);
    else if (detail?.available !== undefined) clear("Refresh radios and peers to check ownership.");
  }, { signal });

  refresh.addEventListener("click", async () => {
    const snapshot = context;
    refresh.disabled = true;
    pin.disabled = true;
    clear("Reading the LoRa session…");
    try {
      const result = await context.invoke(id, context.requests[id]);
      if (!result && !signal.aborted && snapshot === context) clear("Session unknown. Refresh to try again.");
    } finally {
      if (!signal.aborted && snapshot === context) refresh.disabled = pin.disabled = false;
    }
  }, { signal });

  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[id];
      if (raw) Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
