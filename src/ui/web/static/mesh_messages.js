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

  function resetInbox(text) {
    generation++;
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
    resetInbox("Removing messages…");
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
    resetInbox("Reading messages…");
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
    } catch {
      if (mine === generation) resetInbox("Could not read messages. Check the port and try again.");
    }
  }

  input.addEventListener("input", () => resetInbox(""));
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (!submit.disabled) readInbox(input.value.trim());
  });
})();
