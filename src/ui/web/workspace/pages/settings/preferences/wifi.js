"use strict";

WorkspaceRoutes.registerExtension("preferences", "wifi", (root, context) => {
  const doc = root.ownerDocument;
  const win = doc.defaultView;
  const refresh = "preferences.wifiStatus";
  const setup = "preferences.wifiSetup";
  const check = "preferences.wifiCheck";
  const outcomes = {
    offline: "Offline. No active address. The check was skipped.",
    reachable: "Reachable.",
    rejected: "Reachable. The service rejected the anonymous check.",
    unavailable: "The service responded but is unavailable.",
    unreachable: "No response. Check the connection or try again later."
  };

  function add(parent, tag, text, style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "preferences");
  panel.setAttribute("aria-label", "Home Wi-Fi");
  const columns = add(panel, "div", "", "pref-grid");
  function group(title) {
    const section = add(columns, "section", "");
    add(section, "h2", title);
    return add(section, "div", "", "pref-fields");
  }

  const local = group("This computer");
  const actions = add(local, "div", "", "pref-actions");
  const read = add(actions, "button", "Refresh Wi-Fi");
  const open = add(actions, "button", "Open Wi-Fi settings");
  add(local, "p", "Choose a network and enter its password only in system settings.", "ws-status");
  const network = add(local, "p", "");
  const address = add(local, "p", "");
  const saved = add(local, "p", "");
  const host = add(local, "p", "");

  const service = group("Upload connection");
  const row = add(service, "label", "Destination", "pref-row");
  const choice = add(row, "select", "");
  choice.setAttribute("aria-label", "Destination");
  for (const [key, name] of [["wigle", "WiGLE"], ["wdgwars", "WDG Wars"], ["wardrift", "Wardrift"]]) {
    add(choice, "option", name).value = key;
  }
  const probe = add(service, "button", "Check destination · SHARES");
  add(service, "p", "The service sees your public IP address. This check sends no files or keys. " +
    "It cannot verify account access.", "ws-status");
  const result = add(service, "p", "");
  result.setAttribute("role", "status");
  const note = add(panel, "p", "", "ws-status");
  note.setAttribute("role", "status");
  const controls = new Map([[refresh, read], [setup, open], [check, probe]]);
  let generation = 0;
  let waiting = false;
  let busy = "";

  function enable() {
    let reason = "";
    for (const [id, button] of controls) {
      button.title = context.registry.reason(id, context) || "";
      button.disabled = !!busy || !!button.title;
      reason ||= button.title;
    }
    choice.disabled = probe.disabled;
    return reason;
  }

  function select() {
    context.requests[check] = {service: choice.value};
    result.textContent = "Destination not checked.";
  }

  function show(data) {
    network.textContent = "Wi-Fi · " + (data?.network === "" ? "Disconnected" : data?.network ?? "Unknown");
    address.textContent = "Wi-Fi address · " + (data?.address || "Unknown");
    saved.textContent = "Saved networks · " + (data?.saved ? data.saved.join(", ") || "None" : "Unknown");
    host.textContent = "Local connection · " + ({
      addressed: "Active address", offline: "Offline", unknown: "Unknown"
    }[data?.host] || "Unknown");
  }

  async function run(id) {
    const button = controls.get(id);
    if (button.disabled) return;
    const ticket = ++generation;
    busy = id;
    enable();
    select();
    waiting = id === setup;
    note.textContent = id === setup ? "Requesting system settings…" :
      id === check ? "Review the destination check or cancel." : "Reading local connections…";
    let answer;
    try {
      answer = await context.attempt(id, context.requests[id]);
    } catch {
      answer = {state: "unknown"};
    }
    if (ticket !== generation) return;
    busy = "";
    enable();
    const reply = answer.result;
    if (answer.state !== "done" || !reply) {
      waiting = false;
      show(null);
      note.textContent = answer.state === "refused" ?
        "Cancelled or refused. Check access and try again." : "Result unknown. Refresh Wi-Fi.";
    } else if (id === setup) {
      show(null);
      waiting = reply.requested;
      note.textContent = waiting ? "Settings requested. Return here to refresh Wi-Fi." :
        "Could not open Wi-Fi settings. Open them on this computer, then refresh Wi-Fi.";
    } else {
      show(reply.local);
      note.textContent = reply.local.network == null ?
        "Wi-Fi details unavailable. Check system settings." : "Local connection updated.";
      if (id === check && reply.service === choice.value) {
        result.textContent = reply.label + " · " + (outcomes[reply.state] || "Unknown.") +
          (reply.status ? " HTTP " + reply.status + "." : "");
      }
    }
    if (id !== setup && doc.activeElement === doc.body) button.focus();
  }

  function returned() {
    if (!waiting || doc.hidden) return;
    waiting = false;
    if (busy === setup) {
      ++generation;
      busy = "";
      enable();
    }
    run(refresh);
  }

  function update(next) {
    ++generation;
    context = next;
    waiting = false;
    busy = "";
    context.requests[setup] = {};
    context.requests[refresh] = {};
    select();
    show(null);
    note.textContent = enable() || "Refresh Wi-Fi to review local connections without contacting a service.";
  }

  for (const [id, button] of controls) {
    button.type = "button";
    button.onclick = () => run(id);
  }
  choice.onchange = select;
  win.addEventListener("focus", returned);
  doc.addEventListener("visibilitychange", returned);
  update(context);
  return {
    update,
    unmount() {
      ++generation;
      win.removeEventListener("focus", returned);
      doc.removeEventListener("visibilitychange", returned);
      for (const [id, button] of controls) {
        button.onclick = null;
        delete context.requests[id];
      }
      choice.onchange = null;
      panel.remove();
    }
  };
});
