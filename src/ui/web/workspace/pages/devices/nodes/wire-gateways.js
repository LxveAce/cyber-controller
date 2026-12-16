"use strict";

WorkspaceRoutes.registerExtension("nodes", "wire-gateways", (root, context) => {
  const id = "nodes.gateways";
  const doc = root.ownerDocument;
  const life = new AbortController();
  const { signal } = life;

  function add(parent, tag, text, style) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  root.className = "gateway-review";
  add(root, "style", `
    #document:has(.gateway-review) > .work-results pre {
      max-height: 144px; overflow: auto; font: 13px/20px Consolas, monospace;
    }
    #document > section:has(> .gateway-review) > h2 { padding: 8px 12px; }
    .gateway-review { padding: 0 12px 12px; font-size: 13px; }
    .gateway-review .actions { justify-content: start; }
    .gateway-review p { margin-top: 8px; }
    .gateway-review .note { color: var(--secondary); }
    .gateway-review .uncertain { color: var(--warning); }
    .gateway-review tbody tr td { white-space: normal; width: auto; }
  `);
  const actions = add(root, "div", null, "actions");
  const button = add(actions, "button", context.registry.commands.find(c => c.id === id).label);
  button.type = "button";
  const status = add(actions, "span", null, "note");
  status.setAttribute("role", "status");
  const report = add(root, "div");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Gateway comparison");

  function table(title, fields) {
    const grid = add(add(report, "div", null, "table-scroll"), "table");
    add(grid, "caption", title);
    const header = add(add(grid, "thead"), "tr");
    for (const field of fields) add(header, "th", field).scope = "col";
    const body = add(grid, "tbody");
    return (values, caution) => {
      const row = add(body, "tr");
      values.forEach((value, i) => {
        const cell = add(row, i ? "td" : "th", value ?? "Unknown");
        if (!i) cell.scope = "row";
        if (i === values.length - 1 && caution) cell.className = "uncertain";
      });
    };
  }

  function storedNodes(data, snapshot) {
    if (!snapshot.nodes.size) {
      add(report, "p", "No stored nodes.");
      return;
    }
    const append = table("Stored nodes", ["Node", "Label", "Node port", "Attached", "Gateway", "Contact"]);
    for (const node of data.nodes.rows) {
      const row = snapshot.nodes.get(node.node_id);
      const link = data.attachments[node.port];
      const conflict = link && link.node_id !== node.node_id;
      const stale = row["node.link"] === "Stale";
      const simulated = node.simulated || link?.simulated;
      const contact = [];
      if (stale) contact.push("Stale");
      if (conflict) contact.push("ID conflict with node " + link.node_id);
      if (simulated) contact.push("Simulated");
      const verified = !contact.length && link?.verified === true && row["node.link"] === "Verified";
      contact.push(verified ? "Authenticated" : "Unverified");
      const port = link?.gateway_port;
      const gateway = snapshot.gateways.get(port) || port;
      append([node.node_id, node.label || "Unlabelled", node.port, row["node.attached"],
        node.attached === false ? "None" : gateway, contact.join(" · ")], !verified);
    }
  }

  function farBoards(relays) {
    if (!relays?.length) {
      add(report, "p", relays ? "No registered relays." : "Relay status unavailable. Check Inventory and try again.");
      return;
    }
    const append = table("Far boards", ["Relay", "Connection", "Last link report", "Dropped events / console",
      "Reported firmware", "Selected parser", "Identity"]);
    for (const relay of relays) {
      const last = relay.last_link;
      const age = last ? last.age_s + " s ago" : "Age unknown";
      const loss = [last?.dropped_evt, last?.dropped_conout].map(n => n ?? "Unknown").join(" / ");
      const parser = relay.relayed_firmware;
      const differs = parser && relay.reported && parser !== relay.reported;
      const connection = relay.connected ? "Connected" : "Offline";
      append([relay.port, relay.simulated ? "Simulated · " + connection : connection,
        last?.stale || !relay.connected ? "Stale · " + age : age, loss,
        relay.reported || "Unknown", relay.simulated ? "Unavailable" : parser || "Plain text",
        differs ? "Unverified · Names differ" : "Unverified"], true);
    }
    add(report, "p", "A reported name cannot verify the far board or select a parser.", "note");
  }

  function show({ detail }) {
    report.replaceChildren();
    if (!detail?.attachments || !detail.nodes) {
      status.textContent = button.title || "Compare reports to see the latest gateway evidence.";
      return;
    }
    let snapshot;
    try {
      snapshot = CCNodes.readStatus(detail.nodes);
    } catch {
      status.textContent = "Incomplete or conflicting node records. Check the raw result.";
      return;
    }
    if (!snapshot.unlocked) {
      status.textContent = "Vault locked or unavailable. Unlock it and try again.";
      return;
    }
    status.textContent = "Snapshot only. No status request was sent to a board.";
    add(report, "p", snapshot.readiness, "uncertain");
    storedNodes(detail, snapshot);
    farBoards(detail.relays);
  }

  function update(next) {
    context = next;
    context.requests[id] = {};
    report.replaceChildren();
    const reason = context.registry.reason(id, context) ||
      (context.connected === false ? "Reconnect to compare reports." : "");
    button.disabled = Boolean(reason);
    button.title = reason;
    status.textContent = reason || "Read stored nodes and the latest relay reports.";
  }

  root.closest("#document").addEventListener("result", show, { signal });
  button.addEventListener("click", async () => {
    const active = context;
    status.textContent = "Reading gateway reports…";
    const result = await context.invoke(id, context.requests[id]);
    if (!signal.aborted && active === context && !result) {
      status.textContent = "No new report. Check the workspace message before trying again.";
    }
  }, { signal });
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[id];
      root.replaceChildren();
    },
  };
});
