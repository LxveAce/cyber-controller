(function () {
  "use strict";

  const form = document.getElementById("mesh-inbox-form");
  if (!form) return;
  const input = document.getElementById("mesh-inbox-port");
  const submit = document.getElementById("mesh-inbox-read");
  const state = document.getElementById("mesh-inbox-state");
  const gap = document.getElementById("mesh-inbox-gap");
  const actions = document.getElementById("mesh-inbox-actions");
  const table = document.getElementById("mesh-inbox-table");
  const rows = document.getElementById("mesh-inbox-rows");
  const path = "/api/mesh/messages";
  let generation = 0;
  let readyPort = "";
  let sending = false;

  const composer = document.createElement("form");
  composer.className = "field-card";
  composer.hidden = true;
  const title = document.createElement("h4");
  title.textContent = "Send a Meshtastic message";
  composer.appendChild(title);
  const channelLabel = document.createElement("label");
  channelLabel.textContent = "Channel";
  const channelChoice = document.createElement("select");
  channelLabel.appendChild(channelChoice);
  composer.appendChild(channelLabel);
  const destinationLabel = document.createElement("label");
  destinationLabel.textContent = "Destination";
  const destinationChoice = document.createElement("select");
  destinationLabel.appendChild(destinationChoice);
  composer.appendChild(destinationLabel);
  const textLabel = document.createElement("label");
  textLabel.textContent = "Message (up to 233 UTF-8 bytes)";
  const draft = document.createElement("textarea");
  draft.rows = 3;
  textLabel.appendChild(draft);
  composer.appendChild(textLabel);
  const sendButton = document.createElement("button");
  sendButton.type = "submit";
  sendButton.textContent = "Send message";
  composer.appendChild(sendButton);
  const sendState = document.createElement("p");
  sendState.className = "field-note";
  sendState.setAttribute("role", "status");
  composer.appendChild(sendState);
  form.parentNode.appendChild(composer);

  function option(select, value, label) {
    const item = document.createElement("option");
    item.value = value;
    item.textContent = label;
    select.appendChild(item);
  }

  async function loadDestinations(port, mine) {
    try {
      const data = await requestInbox("/api/mesh/nodes?port=" + encodeURIComponent(port));
      if (mine !== generation) return;
      if (!data || data.available !== true || data.port !== port ||
          !Number.isInteger(data.my_node_num) ||
          !Array.isArray(data.channels) || !Array.isArray(data.nodes)) throw new Error();
      channelChoice.textContent = "";
      destinationChoice.textContent = "";
      data.channels.filter(channel => Number.isInteger(channel.index) && channel.index >= 0 &&
        (channel.role === "PRIMARY" || channel.role === "SECONDARY")).forEach(channel => {
        option(channelChoice, String(channel.index), "#" + channel.index + " " + (channel.name || "unnamed"));
      });
      option(destinationChoice, "", "Everyone on this channel");
      data.nodes.filter(node => Number.isInteger(node.num) && node.num >= 4 &&
        node.num <= 0xffffffff && node.num !== data.my_node_num && node.is_local !== true &&
        typeof node.node_id === "string" && /^![0-9a-fA-F]{8}$/.test(node.node_id) &&
        parseInt(node.node_id.slice(1), 16) === node.num).forEach(node => {
        option(destinationChoice, node.node_id, (node.long_name || node.short_name || node.node_id) + " (" + node.node_id + ")");
      });
      readyPort = channelChoice.options.length ? port : "";
      composer.hidden = false;
      sendButton.disabled = !readyPort;
      sendState.textContent = readyPort ? "Sending to the node does not confirm delivery across the mesh." :
        "No active channel was reported for this node.";
    } catch {
      if (mine === generation) {
        composer.hidden = false;
        sendState.textContent = "Could not read destinations. Read messages again to retry.";
      }
    }
  }

  function resetInbox(text, keepComposer = false) {
    generation++;
    if (!keepComposer) {
      readyPort = "";
      composer.hidden = true;
      sendState.textContent = "";
    }
    sendButton.disabled = true;
    state.textContent = text;
    gap.textContent = "";
    actions.textContent = "";
    rows.textContent = "";
    table.hidden = true;
  }

  async function requestInbox(url, method = "GET", body) {
    const headers = { "X-CSRF-Token": window.CSRF_TOKEN || "" };
    if (body) headers["Content-Type"] = "application/json";
    const response = await fetch(url, {
      method, headers, credentials: "same-origin", body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error();
    return response.json();
  }

  function inboxButton(parent, title, onClick) {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = title;
    button.addEventListener("click", onClick);
    parent.appendChild(button);
  }

  async function removeLocal(port, mine, id) {
    if (mine !== generation) return;
    const question = id ? "Remove this message from the local list for " + port + "?" :
      "Clear the local list for " + port + "? This removes all messages, including any new arrivals.";
    if (!window.confirm(question)) return;
    resetInbox("Removing messages…", readyPort === port);
    input.disabled = submit.disabled = true;
    try {
      if (id) {
        await requestInbox(path + "/" + id + "?port=" + encodeURIComponent(port), "DELETE");
      } else {
        await requestInbox(path + "/clear", "POST", { port, confirm: true });
      }
      await readInbox(port);
    } catch {
      state.textContent = "Could not confirm removal. Read messages again to check the list.";
    } finally {
      input.disabled = submit.disabled = false;
      sendButton.disabled = !readyPort;
    }
  }

  function paintInbox(data, mine) {
    const { port, messages, kept, limit, dropped } = data;
    state.textContent = port + " · " + kept + " of " + limit + " kept. " +
      (kept ? "Newest first." : "No messages on this port.");
    if (dropped) gap.textContent = data.message || "Older messages dropped since the last clear: " + dropped;
    if (kept || dropped) inboxButton(actions, "Clear local list", () => removeLocal(port, mine));
    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i];
      const row = document.createElement("tr");
      const route = document.createElement("th");
      route.scope = "row";
      const outgoing = message.direction === "out";
      const from = outgoing ? "You" : message.from_id;
      const to = message.direct ? message.to_id : "everyone";
      route.textContent = window.CCMeshStatus.timestamp(message.at) + "\n" +
        from + " → " + to + " · Channel " + message.channel;
      if (outgoing) route.textContent += message.state === "sent" ?
        "\nSent to node. Delivery unconfirmed." : "\nSend uncertain.";
      row.appendChild(route);
      const text = document.createElement("td");
      text.textContent = message.text;
      row.appendChild(text);
      const action = document.createElement("td");
      inboxButton(action, "Remove", () => removeLocal(port, mine, message.id));
      row.appendChild(action);
      rows.appendChild(row);
    }
    table.hidden = !kept;
  }

  async function readInbox(port) {
    resetInbox("Reading messages…", port === readyPort && !!port);
    const mine = generation;
    try {
      if (!port) {
        const status = await requestInbox("/api/mesh/status");
        if (mine !== generation) return;
        if (status.reason === "port-required") {
          state.textContent = "Choose a port to read its messages.";
          status.ports.forEach(choice => inboxButton(actions, choice, () => {
            if (mine === generation) readInbox(choice);
          }));
          return;
        }
        port = status.port;
        if (!port) {
          state.textContent = "No Meshtastic node found. Enter a known port to read its local list.";
          return;
        }
      }
      input.value = port;
      const data = await requestInbox(path + "?port=" + encodeURIComponent(port));
      if (mine !== generation) return;
      if (data.port !== port || !Array.isArray(data.messages) || data.kept !== data.messages.length ||
          data.messages.some(m => m.port !== port || typeof m.id !== "string" || !/^\d+$/.test(m.id))) {
        throw new Error();
      }
      paintInbox(data, mine);
      await loadDestinations(port, mine);
    } catch {
      if (mine === generation) {
        const keepComposer = port === readyPort && !!port;
        resetInbox("Could not read messages. Check the port and try again.", keepComposer);
        if (keepComposer) {
          readyPort = "";
          sendState.textContent = "Read messages again to refresh destinations before sending.";
        }
      }
    }
  }

  input.addEventListener("input", () => resetInbox(""));
  composer.addEventListener("submit", async event => {
    event.preventDefault();
    const port = readyPort;
    const mine = generation;
    if (!port || sending || input.value.trim() !== port || !channelChoice.value || !draft.value.trim()) {
      sendState.textContent = "Choose a port and channel, then type a message first.";
      return;
    }
    sending = true;
    sendButton.disabled = true;
    input.disabled = submit.disabled = true;
    sendState.textContent = "Submitting to the node…";
    try {
      const response = await fetch(path, {
        method: "POST", credentials: "same-origin",
        headers: { "X-CSRF-Token": window.CSRF_TOKEN || "", "Content-Type": "application/json" },
        body: JSON.stringify({ port, channel: Number(channelChoice.value),
          to: destinationChoice.value || null, text: draft.value }),
      });
      const result = await response.json();
      if (mine !== generation) return;
      if (!response.ok) {
        sendState.textContent = typeof result.error === "string" ? result.error :
          "The node refused the message. Check its state before trying again.";
      } else if (result.state === "sent" || result.state === "uncertain") {
        sendState.textContent = typeof result.words === "string" ? result.words :
          "The app cannot confirm delivery across the mesh.";
        if (result.state === "sent") draft.value = "";
        try {
          const listed = await requestInbox(path + "?port=" + encodeURIComponent(port));
          if (mine === generation && listed.port === port && Array.isArray(listed.messages) &&
              listed.kept === listed.messages.length) {
            actions.textContent = "";
            rows.textContent = "";
            paintInbox(listed, mine);
          } else if (mine === generation) {
            state.textContent = "Could not refresh the local list. Read messages again to check it.";
          }
        } catch {
          if (mine === generation) state.textContent =
            "Could not refresh the local list. Read messages again to check it.";
        }
      } else {
        sendState.textContent = "The app cannot confirm whether the message reached the node.";
      }
    } catch {
      if (mine === generation) sendState.textContent =
        "The app cannot confirm whether the message reached the node. Check the local list before retrying.";
    } finally {
      sending = false;
      input.disabled = submit.disabled = false;
      sendButton.disabled = !readyPort;
    }
  });
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!submit.disabled) readInbox(input.value.trim());
  });
})();
