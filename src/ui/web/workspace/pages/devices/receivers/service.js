"use strict";

WorkspaceRoutes.registerExtension("receivers", "service", (root, initial) => {
  const read = "receivers.service.status";
  const change = "receivers.service.session";
  const life = new AbortController();
  const states = {
    ready: "Ready",
    absent: "No local helper configured",
    missing: "Helper not installed",
    denied: "Helper access refused",
    invalid: "Invalid service description",
    incompatible: "Incompatible version. Requires 1.x",
    unsupported: "Helper does not support Wi-Fi sweeps",
    unavailable: "Helper unavailable"
  };
  let context, blocked, ticket = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "receivers";
  const bar = add(root, "div", "", "rx-bar");
  const status = add(bar, "strong");
  status.setAttribute("role", "status");
  const check = add(bar, "button", "Check service");
  const toggle = add(bar, "button");
  check.type = toggle.type = "button";
  const report = add(root, "div", "", "rx-columns");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Radio service details");
  const note = add(root, "p", "", "rx-result ws-secondary");

  function fact(parent, label, value) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", value);
  }

  function clear(message) {
    report.replaceChildren();
    status.textContent = message;
    note.textContent = "Checking reads the helper description without starting a sweep.";
    toggle.textContent = "Connect helper · WRITES";
    toggle.disabled = true;
    toggle.title = message;
    delete context.requests[change];
  }

  function show(data) {
    const ready = data.state === "ready";
    const connected = data.connected;
    const reason = context.document?.readOnly ? "Saved files are read only." :
      context.role !== "operator" ? "Only a local operator can change the source." :
      context.registry.reason(change, context) ||
      (data.closed ? "The radio service is closed." : data.busy ? "Check again when the radio is idle." :
        !connected && !ready ? "A compatible helper needs permission to run sweeps." : "");
    status.textContent = connected ? "Helper connected" : "Direct desktop";
    toggle.textContent = (connected ? "Disconnect" : "Connect") + " helper · WRITES";
    toggle.disabled = !!reason;
    toggle.title = reason;
    if (reason) delete context.requests[change];
    else context.requests[change] = {connected: !connected};

    report.replaceChildren();
    const left = add(report, "div");
    const right = add(report, "div");
    add(left, "h2", "Optional helper");
    fact(left, "Readiness", states[data.state] || "Unknown");
    fact(left, "Version", data.version || "Unknown");
    fact(left, "Service owner", data.owner);
    fact(left, "Installation", data.installed == null ? "Unknown" :
      data.installed ? "Installed" : "Missing");
    fact(left, "Missing permissions", data.missing_permissions == null ?
      (data.state === "denied" ? "Access refused. Details unknown" : "Unknown") :
      data.missing_permissions.join(", ") || "None reported");
    add(right, "h2", "This session");
    fact(right, "Helper operations", data.operations.includes("sweep") ? "Wi-Fi sweeps" : "None available");
    fact(right, "Desktop operations", data.desktop.map(op =>
      op === "adapters" ? "Adapter checks" : "Wi-Fi sweeps").join(", "));
    fact(right, "Wi-Fi sweeps", connected ? "Local helper" : "Desktop");
    fact(right, "Adapter checks", "Desktop");
    note.textContent = reason || (connected ? "Disconnect to use the desktop for future sweeps." :
      "Connect to use the helper for future sweeps.") + " Permissions stay unchanged.";
  }

  async function run(id) {
    const current = ++ticket;
    check.disabled = toggle.disabled = true;
    status.textContent = id === read ? "Checking service…" : "Review source change…";
    try {
      const answer = await context.attempt(id, context.requests[id]);
      if (ticket !== current) return;
      if (answer.state === "done" && answer.result?.radioService) show(answer.result.radioService);
      else clear(answer.state === "refused" ? "Request cancelled or refused. Check service again." :
        "Source unknown. Check service again.");
    } catch {
      if (ticket === current) clear("Source unknown. Check service again.");
    } finally {
      if (ticket === current) check.disabled = false;
    }
  }

  check.addEventListener("click", () => run(read), {signal: life.signal});
  toggle.addEventListener("click", () => run(change), {signal: life.signal});
  root.closest("#document")?.addEventListener("result", ({detail}) => {
    if (!blocked && !check.disabled && detail?.radioService) show(detail.radioService);
  }, {signal: life.signal});

  function update(next) {
    ++ticket;
    context = next;
    context.requests[read] = {};
    root.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.stale || next.connected === false ?
      "Reconnect to check the service." : next.registry.reason(read, next);
    check.disabled = !!blocked;
    clear(blocked || "Check service to see the current source.");
  }

  update(initial);
  return {update, unmount() {
    ++ticket;
    life.abort();
    delete context.requests[read];
    delete context.requests[change];
    root.replaceChildren();
  }};
});
