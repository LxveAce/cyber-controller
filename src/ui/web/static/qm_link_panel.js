(function () {
  "use strict";
  const root = document.getElementById("qm-link-root");
  if (!root) return;
  const el = (parent, tag, value) => {
    const node = document.createElement(tag);
    if (value) node.textContent = value;
    parent.appendChild(node);
    return node;
  };
  const card = el(root, "fieldset");
  card.className = "field-card";
  el(card, "legend", "Handheld setup link");
  el(card, "p", "Open Phone/PC setup on the handheld. Use a trusted local network. Its setup page uses plain HTTP.");
  const row = el(card, "div");
  row.className = "field-row";
  const field = (label, type, value) => {
    const wrap = el(row, "label", label + " ");
    const node = el(wrap, "input");
    node.type = type;
    node.value = value;
    return node;
  };
  const address = field("IPv4 address", "text", "");
  const port = field("Port", "number", "8642");
  const pin = field("PIN", "password", "");
  pin.inputMode = "numeric";
  pin.maxLength = 6;
  const actions = el(card, "div");
  actions.className = "field-actions";
  const status = el(card, "p");
  status.className = "field-note";
  status.setAttribute("role", "status");
  const list = el(card, "div");
  const button = (text, action) => {
    const node = el(actions, "button", text);
    node.type = "button";
    node.addEventListener("click", () => run(action));
  };
  async function api(path, method, body) {
    const options = { method: method || "GET" };
    if (method && method !== "GET") {
      options.headers = { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN };
      options.body = JSON.stringify(body || {});
    }
    const response = await fetch("/api/qm/link" + path, options);
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The handheld did not answer.");
    return result;
  }
  async function run(action) {
    card.disabled = true;
    status.className = "field-note";
    try {
      status.textContent = await action();
    } catch (error) {
      status.className = "field-warn";
      status.textContent = error.message;
    } finally {
      card.disabled = false;
    }
  }
  button("Connect", async () => {
    const result = await api("", "POST", { address: address.value.trim(), port: port.value });
    list.textContent = "";
    return "Connected to " + result.address + ":" + result.port + ". Enter the PIN shown on the handheld.";
  });
  button("Unlock and list logs", async () => {
    await api("/unlock", "POST", { pin: pin.value });
    pin.value = "";
    return refresh();
  });
  async function refresh() {
    const result = await api("/logs");
    list.textContent = "";
    for (const log of result.logs) {
      const row = el(list, "div");
      row.className = "field-row";
      el(row, "span", log.name + " ");
      const fetchButton = el(row, "button", "Preview import");
      fetchButton.type = "button";
      fetchButton.addEventListener("click", () => run(async () => {
        const staged = await api("/fetch", "POST", { name: log.name });
        await window.CCQmImport.addStaged([staged.id]);
        return "Fetched " + log.name + ". Review it below before saving.";
      }));
    }
    return result.logs.length + " logs listed. A file may still be active; review its preview before saving.";
  }
  button("Refresh logs", refresh);
  button("Disconnect", async () => {
    await api("", "DELETE");
    list.textContent = "";
    pin.value = "";
    return "Disconnected.";
  });
  window.CCQmLink = { syncVisibility() {} };
})();
