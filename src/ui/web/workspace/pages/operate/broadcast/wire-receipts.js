WorkspaceRoutes.registerExtension("broadcast", "wire-receipts", (root, context) => {
  "use strict";

  const id = "broadcast.look";
  const host = root.closest("#document");
  const raw = host.querySelector(".work-results pre");
  const listeners = new AbortController();
  const request = {};

  function add(parent, tag, text, className) {
    const node = root.ownerDocument.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    parent.append(node);
    return node;
  }

  function table(parent, title, columns) {
    const wrap = add(parent, "div", null, "table-scroll");
    wrap.tabIndex = 0;
    const grid = add(wrap, "table");
    grid.createCaption().textContent = title;
    const header = grid.createTHead().insertRow();
    for (const label of columns) add(header, "th", label).scope = "col";
    return grid;
  }

  raw.style.maxBlockSize = "144px";
  raw.style.overflow = "auto";
  raw.tabIndex = 0;
  const bar = add(root, "div", null, "caption");
  const look = add(bar, "button");
  add(bar, "span", "Check availability here. Use the Send panel to send and view receipts.");
  const plans = add(root, "div");
  plans.setAttribute("aria-live", "polite");

  function availability(intents) {
    plans.replaceChildren();
    const grid = table(plans, "Last availability check",
      ["Intent", "Class", "Ready", "Held", "Skipped and why"]);
    const body = grid.createTBody();
    for (const intent of intents) {
      const ports = [...intent.plan.boards, ...intent.skipped_boards].map(board => board.port);
      const plan = CCBroadcast.inspectPlan(intent, ports);
      const row = body.insertRow();
      add(row, "th", intent.label).scope = "row";
      row.insertCell().textContent = plan.badge;
      if (plan.ready === null) {
        const reason = row.insertCell();
        reason.colSpan = 3;
        reason.textContent = plan.reason;
        continue;
      }
      const ready = plan.rows.filter(board => board.state === "Ready");
      row.insertCell().textContent = ready.map(board => board.port).join(", ") || "0";
      row.insertCell().textContent = intent.held_ports.join(", ") || "0";
      const skipped = row.insertCell();
      for (const board of intent.skipped_boards) {
        add(skipped, "div", board.port + " · " + board.reason);
      }
      if (!intent.skipped_boards.length) skipped.textContent = "0";
    }
  }

  host.addEventListener("result", event => {
    const result = event.detail;
    raw.scrollTop = 0;
    if (Array.isArray(result)) availability(result);
  }, { signal: listeners.signal });

  look.addEventListener("click", async () => {
    await context.invoke(id, request);
  }, { signal: listeners.signal });

  function update(next) {
    context = next;
    context.requests[id] = request;
    const command = context.registry.commands.find(item => item.id === id);
    const reason = context.registry.reason(id, context);
    look.textContent = command?.label || "Look again";
    look.disabled = !!reason;
    look.title = reason || "Check connected boards without sending anything";
    plans.replaceChildren();
  }

  update(context);
  return {
    update,
    unmount() {
      listeners.abort();
      delete context.requests[id];
      raw.style.maxBlockSize = "";
      raw.style.overflow = "";
      raw.removeAttribute("tabindex");
      root.replaceChildren();
    }
  };
});
