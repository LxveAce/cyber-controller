"use strict";

WorkspaceRoutes.registerExtension("inventory", "wire-protection-status", (root, context) => {
  const id = "inventory.identityHistory";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector('.work-results pre[aria-label="Result"]');
  const life = new AbortController();
  const {signal} = life;
  const reference = new URL(doc.location.href).searchParams.get("device");
  let displayed;
  let pending = false;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "identity";
  const bar = add(root, "div", "", "identity-row");
  Object.assign(bar.style, {display: "flex", alignItems: "center", flexWrap: "wrap",
    gap: "var(--ws-gap-sm)", padding: "var(--ws-gap-xs) var(--ws-pane-inset)"});
  const button = add(bar, "button");
  button.type = "button";
  const link = add(bar, "a", "Locked and unnamed boards");
  link.style.color = "var(--ws-focus)";
  const status = add(bar, "span");
  status.setAttribute("role", "status");
  const report = add(root, "div");
  Object.assign(report.style, {gap: "var(--ws-gap-md)", overflowWrap: "anywhere",
    padding: "var(--ws-gap-sm) var(--ws-pane-inset)",
    gridTemplateColumns: "repeat(auto-fit, minmax(min(100%, var(--ws-list-min)), 1fr))"});
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Identification evidence");

  function clear() {
    if (displayed && displayed === context.document.result) raw.textContent = "";
    displayed = null;
    report.replaceChildren();
    report.style.display = "none";
  }

  function select() {
    const row = host.querySelector('.inventory tr[data-id][aria-selected="true"]');
    const device = row?.dataset.id || reference;
    const reason = context.registry.reason(id, context) ||
      (!context.connected && "Offline. Reconnect to read history.") ||
      (!device && "Select a registered device above. Refresh port owners if the list is empty.");
    if (reason || device !== context.requests[id]?.device) clear();
    if (reason) delete context.requests[id];
    else context.requests[id] = {device};
    button.disabled = Boolean(reason || pending);
    link.hidden = Boolean(reason || context.scope === "identity");
    if (!link.hidden) link.href = "?pane=identity&device=" + encodeURIComponent(device);
    status.textContent = reason || (pending ? "Reading history…" :
      "Read only. No commands go to the device.");
  }

  function description(item) {
    if (item.action === "device_identify") {
      if (item.gated) return "Gate reported";
      if (item.identified === true) return "Identified";
      return item.identified === false ? "Not identified" : "Identification unknown";
    }
    const action = item.action === "device_firmware_chosen" ? "Manual choice" : "Choice cleared";
    const name = value => value === "" ? "None" : value || "Unknown";
    return action + " · " + name(item.from_firmware) + " → " + name(item.to_firmware);
  }

  function result({detail}) {
    clear();
    select();
    if (!detail?.identity || !Array.isArray(detail.history)) return;
    displayed = detail;
    const {identity, activity, history} = detail;
    if (identity.device !== context.requests[id]?.device) {
      clear();
      return;
    }
    raw.scrollTop = 0;
    report.style.display = "grid";
    const current = add(report, "div", "", "identity-group");
    const states = {identified: "Identified", unknown: "Not identified", gated: "Gate reported"};
    add(current, "strong", identity.port + " · " + (states[identity.state] || "Disconnected"));
    add(current, "p", "Selected firmware · " + (identity.firmware || "Unknown") +
      (identity.forced ? " · Manual choice" : ""));
    if (identity.state !== "identified") {
      add(current, "p", "Firmware unverified on this connection.", "ws-warning");
    }
    add(current, "p", "DTR requested · " + (identity.line_request || "Unknown") +
      " · Adapter result · " + (identity.line_driver || "Unknown"));
    add(current, "p", "Board pin state unverified.", "ws-warning");

    const saved = add(report, "div", "", "identity-group");
    add(saved, "strong", "Recent activity on " + identity.port);
    if (!activity.kept) {
      add(saved, "p", "Activity history is unavailable.", "ws-warning");
      return;
    }
    add(saved, "p", "From the last " + activity.shown + " activity records. " +
      "An earlier connection may have used a different device.");
    if (activity.full || activity.unread || activity.not_written) {
      const loss = activity.not_written;
      add(saved, "p", (activity.full ? "Log full. " : "") + "Unread · " + activity.unread +
        (loss ? " · Not written · " + (loss.records ?? "Unknown") : ""), "ws-warning");
    }
    if (!history.length) add(saved, "p", "No matching records in this view.");
    for (const item of history) {
      const row = add(saved, "p");
      add(row, "time", item.at || "Time unknown");
      add(row, "span", " · " + description(item));
      if (item.withheld) add(row, "span", " · Details withheld", "ws-warning");
    }
  }

  function update(next) {
    clear();
    delete context.requests[id];
    context = next;
    pending = false;
    root.dataset.theme = doc.body.dataset.theme || "dark";
    button.textContent = context.registry.commands.find(item => item.id === id)?.label ||
      "Read identification history";
    select();
  }

  button.addEventListener("click", async () => {
    const request = context.requests[id];
    if (!request || pending) return;
    pending = true;
    clear();
    select();
    const active = context;
    try {
      await context.invoke(id, request);
    } finally {
      if (!signal.aborted && active === context) {
        pending = false;
        select();
      }
    }
  }, {signal});
  host.addEventListener("result", result, {signal});
  function onSelection(event) {
    if (event.target.closest(".inventory tr[data-id]")) select();
  }
  host.addEventListener("click", onSelection, {signal});
  host.addEventListener("keydown", onSelection, {signal});
  const announcement = doc.getElementById("command-announcement");
  const refusal = new MutationObserver(() => {
    if (displayed && announcement.textContent) clear();
  });
  refusal.observe(announcement, {childList: true});
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      refusal.disconnect();
      clear();
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
