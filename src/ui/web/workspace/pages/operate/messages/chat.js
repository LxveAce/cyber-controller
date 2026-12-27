"use strict";

WorkspaceRoutes.registerExtension("messages", "chat", (root, initial) => {
  const id = "messages.history";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const life = new AbortController();
  const networks = new Map([["meshtastic", "Meshtastic"], ["meshcore", "MeshCore"]]);
  let current, request;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "op-messages chat-history";
  host.prepend(root.parentElement);
  const bar = add(root, "div", "", "msg-row msg-head");
  add(bar, "a", "Open Mesh").href = "/work/devices/mesh";
  add(bar, "a", "Open LoRa").href = "/work/devices/lora";
  const read = add(bar, "button");
  read.type = "button";
  const status = add(bar, "span", "", "ws-secondary");
  status.setAttribute("role", "status");
  const count = add(bar, "span", "", "msg-end ws-secondary");
  const feed = add(root, "ol");
  feed.setAttribute("aria-label", "Public chat, newest first");
  feed.tabIndex = 0;
  add(root, "p", "Outgoing history starts with the first read in each listening session. " +
    "A relay copy cannot confirm that a person received a message.", "msg-head ws-secondary");

  function sendStatus(row) {
    const elapsed = Number.isInteger(row.elapsed_s) ? row.elapsed_s + " s" : "Time unknown";
    if (row.state === "queued") return "Pending · Queued for " + elapsed;
    if (row.state === "sending") return "Pending · Sending · " + elapsed + " since queued";
    if (row.state === "failed") {
      if (row.detail === "permission") return "Rejected locally · Permission unavailable";
      if (row.detail === "stopped") return "Stopped locally · Send result unknown";
      if (row.detail === "timeout") return "Timed out · Send result unknown";
      if (row.detail === "expired") return "Expired in queue";
      return "Local send failed";
    }
    if (row.state === "unknown") return "Send result unknown";
    const parts = ["Sent locally", row.elapsed_s == null ? "Completion time unknown" :
      elapsed + " since completion"];
    if (row.repeat_status === "heard") {
      parts.push(row.repeats + (row.repeats === 1 ? " distinct relay" : " distinct relays"));
      parts.push(row.late_repeats == null ? "Late count unknown" : row.late_repeats + " late");
      parts.push(row.duplicates == null ? "Duplicate count unknown" :
        row.duplicates + (row.duplicates === 1 ? " duplicate" : " duplicates"));
    } else if (row.repeat_status === "no_repeat") parts.push("No repeat after 30 s");
    else if (row.repeat_status === "waiting") parts.push("Waiting for a repeat");
    else parts.push("Repeat count unknown");
    return parts.join(" · ");
  }

  function clear(message) {
    request = null;
    feed.replaceChildren();
    count.textContent = "";
    status.textContent = message;
    clearReply(current.document.result);
  }

  function clearReply(result) {
    if (result?.kind !== "chat-history" || current.document.result !== result) return;
    current.document.result = null;
    raw.textContent = "";
  }

  function display(page) {
    if (!page.chat_session) {
      clear("Listening stopped. Start listening in LoRa to receive messages.");
      return;
    }
    feed.replaceChildren();
    const rows = [...page.rows, ...page.outgoing].sort((a, b) => b.time_utc - a.time_utc);
    status.textContent = "Snapshot at " + new Date(page.read_at * 1000).toLocaleTimeString();
    count.textContent = page.rows.length + " incoming · " + page.outgoing.length +
      " outgoing · " + page.dropped + " dropped";
    if (!rows.length) add(feed, "li", "No messages in this session.");
    for (const row of rows) {
      const item = add(feed, "li");
      const header = add(item, "div", "", "msg-row");
      add(header, "strong", row.state ? "You" : row.sender);
      add(header, "span", networks.get(row.network) || "Unknown", "ws-secondary");
      add(header, "span", new Date(row.time_utc * 1000).toLocaleTimeString(), "msg-end ws-data");
      add(item, "div", row.text, "msg-text");
      if (row.state) {
        add(item, "span", sendStatus(row) + " · Delivery unconfirmed", "ws-warning");
      }
    }
    feed.scrollTop = 0;
  }

  function update(next) {
    current = next;
    const reason = next.connected ? next.registry.reason(id, next) : "Offline. Reconnect to read chat.";
    read.textContent = next.registry.commands.find(item => item.id === id)?.label || "Read public chat";
    read.disabled = !!reason;
    clear(reason || "Read messages from the current LoRa listening session.");
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind !== "chat-history" || detail !== current.document.result) return;
    if (!read.disabled) display(detail);
  }, {signal: life.signal});

  read.onclick = async () => {
    clear("Reading public chat…");
    const own = {};
    request = own;
    read.disabled = true;
    const result = await current.invoke(id, own);
    if (own !== request) {
      clearReply(result);
      return;
    }
    request = null;
    read.disabled = false;
    if (result?.kind === "chat-history") display(result);
    else clear("Chat unavailable. Check access or reopen Messages.");
  };

  doc.addEventListener("stopRequested", () => {
    update(current);
    status.textContent = "Stop requested. Read again to check the listener.";
  }, {signal: life.signal});
  update(initial);
  return {update, unmount() {
    life.abort();
    clear("");
    root.replaceChildren();
  }};
});
