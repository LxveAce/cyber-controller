"use strict";

WorkspaceRoutes.registerExtension("lora-packets", "wire-air-log", (root, initial) => {
  const id = "lora.history";
  const names = new Map([["meshtastic", "Meshtastic"], ["meshcore", "MeshCore"], ["lorawan", "LoRaWAN"]]);
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const previousSize = raw.style.maxBlockSize;
  const life = new AbortController();
  const {signal} = life;
  let context;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "lora-packets";
  raw.style.maxBlockSize = "var(--ws-dock-open)";
  const bar = add(root, "div", "", "lp-heading");
  const button = add(bar, "button");
  add(bar, "a", "Open LoRa").href = "/work/devices/lora";
  const status = add(bar, "span", "", "ws-secondary");
  status.setAttribute("role", "status");
  const body = add(root, "div");

  function display({detail}) {
    if (detail?.kind !== "lora-history") return;
    const {history, summary, readAt} = detail;
    const {recent, malformed, duplicates, missingTime, networks} = summary;
    raw.scrollTop = 0;
    body.replaceChildren();
    const time = new Date(readAt * 1000).toLocaleTimeString();
    status.textContent = recent.length + " shown · Ages at " + time;
    const counts = [malformed + " malformed", duplicates + (duplicates === 1 ? " duplicate" : " duplicates"),
      missingTime + " missing time", history.dropped + " dropped"];
    add(body, "p", counts.join(" · "), "lp-notice");
    if (!recent.length) {
      add(body, "p", history.rows.length ? "No usable records." : "No packets retained.", "lp-notice");
      return;
    }
    add(body, "p", Object.entries(networks).map(([name, count]) =>
      (names.get(name) || name) + " " + count).join(" · "), "lp-notice ws-secondary");
    const scroller = add(body, "div");
    scroller.style.overflowX = "auto";
    const table = add(scroller, "table");
    table.setAttribute("aria-label", "Recent LoRa packets");
    const head = add(add(table, "thead"), "tr");
    for (const title of ["Network", "Kind", "Source", "Signal", "Age"]) {
      const th = add(head, "th", title);
      th.scope = "col";
      if (title === "Signal" || title === "Age") th.className = "ws-number";
    }
    const rows = add(table, "tbody");
    for (const {index, source, age} of recent) {
      const {network, kind, rssi, snr} = history.rows[index];
      const levels = [];
      if (Number.isFinite(rssi)) levels.push(rssi + " dBm");
      if (Number.isFinite(snr)) levels.push(snr + " dB SNR");
      const row = add(rows, "tr");
      add(row, "td", names.get(network) || network);
      add(row, "td", kind);
      add(row, "td", source ?? "Unknown");
      add(row, "td", levels.join(" · ") || "Unknown", "ws-data ws-number");
      const elapsed = add(row, "td", age === null ? "Unknown" : age + " s", "ws-data ws-number");
      elapsed.style.width = "auto";
    }
  }

  function update(next) {
    context = next;
    context.requests[id] = {};
    const reason = context.connected ? context.registry.reason(id, context) : "Offline.";
    button.textContent = context.registry.commands.find(item => item.id === id)?.label || "Read recent packets";
    button.disabled = !!reason;
    body.replaceChildren();
    status.textContent = reason || "Reads retained history without starting the radio.";
  }

  button.addEventListener("click", async () => {
    const request = context.requests[id];
    button.disabled = true;
    body.replaceChildren();
    status.textContent = "Reading history…";
    try {
      const result = await context.invoke(id, request);
      if (!result && !signal.aborted && request === context.requests[id]) {
        status.textContent = raw.textContent ? "History unavailable. Raw shows the previous reply." :
          "History unavailable. Check access or reopen LoRa packets.";
      }
    } finally {
      if (!signal.aborted && request === context.requests[id]) button.disabled = false;
    }
  }, {signal});
  host.addEventListener("result", display, {signal});
  update(initial);
  return {update, unmount() {
    life.abort();
    delete context.requests[id];
    raw.style.maxBlockSize = previousSize;
    root.replaceChildren();
  }};
});
