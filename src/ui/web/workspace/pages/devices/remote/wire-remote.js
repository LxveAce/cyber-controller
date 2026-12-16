"use strict";

WorkspaceRoutes.registerExtension("remote", "wire-remote", (root, initial) => {
  const id = "remote.view";
  const doc = root.ownerDocument;
  const host = root.closest("#document") || root.parentElement;
  const raw = host.querySelector(".work-results pre");
  const announcement = doc.getElementById("command-announcement");
  const life = new AbortController();
  const options = {signal: life.signal};
  let context;
  let pending;

  function add(parent, tag, text, className = "") {
    const node = doc.createElement(tag);
    node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "remote";
  const bar = add(root, "div", "", "remote-line");
  const refresh = add(bar, "button", "View remote devices");
  refresh.type = "button";
  const role = add(bar, "span", "", "ws-secondary");
  const status = add(root, "p", "", "remote-result");
  status.setAttribute("role", "status");
  const body = add(root, "div", "", "remote-body");
  const previous = raw && {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  if (raw) {
    raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
    raw.style.overflow = "auto";
  }

  function unavailable() {
    if (!context.connected || !doc.defaultView.navigator.onLine) return "Offline. Reconnect to view devices.";
    if (context.denied) return "Access denied. Reopen Remote.";
    return context.registry.reason(id, context);
  }

  function clear(message) {
    body.replaceChildren();
    if (raw) raw.textContent = "";
    if (context.document.result?.readOnly) context.document.result = null;
    status.textContent = message;
  }

  function result({detail}) {
    if (detail?.readOnly !== true || !Array.isArray(detail.devices)) return;
    if (unavailable() || detail.role !== context.role) {
      role.textContent = "";
      clear("Access changed. Reopen Remote.");
      return;
    }
    body.replaceChildren();
    status.textContent = detail.devices.length ? "" : "No devices available to this account.";
    if (detail.withheld.includes("port")) {
      add(body, "p", "Port names are hidden in this view.", "remote-warning");
    }
    for (const device of detail.devices) {
      const article = add(body, "article", "");
      const head = add(article, "div", "", "remote-line remote-head");
      add(head, "h3", device.firmware || "Unknown firmware");
      if (device.port) add(head, "code", device.port);
      if (device.connected) add(head, "span", "Connected", "ws-secondary");
      const report = device.readiness;
      add(head, "strong", report.label, report.state === "ready" ? "ws-valid" : "ws-warning");
      add(article, "p", report.summary);
    }
    if (detail.role === "operator" && !context.registry.reason("remote.open", context)) {
      const route = context.router.resolve("/remote");
      if (route.external && route.href === "/remote") {
        add(body, "a", "Open restricted Remote").href = "/remote";
      }
    }
  }

  async function read() {
    if (pending || unavailable()) return;
    const ticket = {};
    pending = ticket;
    refresh.disabled = true;
    clear("Reading device status…");
    let reply;
    try {
      reply = await context.invoke(id, context.requests[id]);
    } finally {
      if (pending === ticket) {
        pending = null;
        refresh.disabled = Boolean(unavailable());
        if (!reply) clear("Status unavailable. Reopen Remote to refresh access.");
      }
    }
  }

  function update(next) {
    context = next;
    context.requests[id] = {};
    pending = null;
    const reason = unavailable();
    refresh.disabled = Boolean(reason);
    const label = context.role === "operator" ? "Operator" : "Viewer";
    role.textContent = reason ? "" : label + " · Read only";
    clear(reason || "View registered devices without contacting them.");
  }

  refresh.addEventListener("click", read, options);
  host.addEventListener("result", result, options);
  // A refused menu command updates the announcement without a result event.
  const refusal = new MutationObserver(() => {
    if (announcement.textContent && context.document.result?.readOnly) {
      clear("Status unavailable. Reopen Remote to refresh access.");
    }
  });
  if (announcement) refusal.observe(announcement, {childList: true});
  doc.defaultView.addEventListener("offline", () => update(context), options);
  doc.defaultView.addEventListener("online", () => update(context), options);
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      refusal.disconnect();
      pending = null;
      delete context.requests[id];
      if (raw) Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
