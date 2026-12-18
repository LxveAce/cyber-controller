"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-listener-status", (root, context) => {
  const id = "receivers.listenerStatus";
  const life = new AbortController();
  const {signal} = life;
  let pending;
  let blocked;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "receivers");
  panel.dataset.workspace = "";
  panel.setAttribute("aria-label", "Optional Wi-Fi readers");
  add(panel, "h2", "Optional Wi-Fi readers");
  const tools = add(panel, "div", "", "rx-actions");
  const role = add(add(tools, "label", "Reader role "), "select");
  add(role, "option", "Deep scan").value = "deep";
  add(role, "option", "Wi-Fi sweep").value = "sweep";
  const review = add(tools, "button");
  review.type = "button";
  const status = add(panel, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const report = add(panel, "div");
  add(panel, "p", "Saved status only. This review cannot start a reader or change roles.",
    "rx-result ws-secondary");

  function fact(label, text) {
    const row = add(report, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", text);
  }

  function show({inputs, notice, helper, active, limit, readers, scanReason}) {
    report.replaceChildren();
    status.textContent = notice || role.selectedOptions[0].text + " · Saved checks and ownership";
    fact("Sweep helper", helper);
    if (role.value === "deep") {
      fact("Deep scan", (active ?? "Unknown") + " active · Limit " + (limit ?? "unknown") +
        ". A spare adapter must leave every band covered.");
      if (scanReason) fact("Scan status", scanReason);
    }
    for (const row of inputs) fact(row.interface, row.state + " · " + row.reason);
    if (role.value === "deep" && readers.length) {
      add(report, "h2", "Recorded reader input");
      for (const row of readers) {
        const state = row.running == null ? "Previous" : row.running ? "Running" : "Inactive";
        fact(row.interface, [state, row.frames + " frames", row.dropped + " dropped", row.reason]
          .filter(Boolean).join(" · "));
      }
      add(report, "p", "Drops count oversized buffers and lines the reader could not parse. " +
        "The saved count combines both reasons.", "rx-result");
    }
  }

  function sync(message) {
    role.disabled = !!pending || !!blocked;
    review.disabled = !!blocked;
    review.textContent = pending ? "Cancel wait" : "Review reader status";
    review.title = role.title = blocked || "";
    status.textContent = message;
  }

  function draft() {
    context.requests[id] = {role: role.value};
    report.replaceChildren();
    sync(blocked || "Review saved status for the selected role.");
  }

  function cancel() {
    context.emit("cancelConfirmation");
    pending = null;
    sync("Wait cancelled. Review again for updated status.");
  }

  review.addEventListener("click", async () => {
    if (pending) return cancel();
    if (blocked) return;
    const ticket = pending = {...context.requests[id]};
    report.replaceChildren();
    sync("Reading saved status. Press Escape to cancel.");
    const result = await context.invoke(id, ticket);
    if (signal.aborted || pending !== ticket) return;
    pending = null;
    sync(result ? status.textContent : "Refused or interrupted. Reopen Receivers and try again.");
  }, {signal});

  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && pending) {
      event.preventDefault();
      cancel();
    }
  }, {signal});
  role.addEventListener("change", () => {
    context.emit("cancelConfirmation");
    draft();
  }, {signal});
  root.closest("#document").addEventListener("result", ({detail}) => {
    if (!blocked && detail?.kind === "listenerStatus" && detail.role === role.value) show(detail);
  }, {signal});

  function update(next) {
    context = next;
    pending = null;
    panel.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.stale || next.connected === false ?
      "Reconnect to review reader status." : next.registry.reason(id, next);
    draft();
  }

  update(context);
  return {update, unmount() {
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
