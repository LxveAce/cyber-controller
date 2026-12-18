"use strict";

WorkspaceRoutes.registerExtension("aircraft", "wire-receiver-review", (root, context) => {
  const id = "aircraft.receiverReview";
  const win = root.ownerDocument.defaultView;
  root.className = "aircraft";
  const line = root.ownerDocument.createElement("div");
  line.className = "air-bar";
  const status = root.ownerDocument.createElement("p");
  status.className = "air-note";
  status.setAttribute("role", "status");
  const check = root.ownerDocument.createElement("button");
  check.type = "button";
  check.textContent = "Check aircraft selection";
  root.append(line, status);
  const life = new AbortController();
  let selection, expiry;
  try {
    const saved = win.sessionStorage.getItem("workspace.receiverReview");
    win.sessionStorage.removeItem("workspace.receiverReview");
    selection = JSON.parse(saved);
  } catch {
    status.textContent = "Cannot read the receiver selection. Reopen it from Receivers.";
  }

  function clear(message) {
    clearTimeout(expiry);
    line.replaceChildren();
    status.textContent = message;
  }

  function selected(label, value) {
    const field = root.ownerDocument.createElement("select");
    field.setAttribute("aria-label", label);
    field.add(new win.Option(value, value, true, true));
    field.disabled = true;
    field.title = "Change this selection in Receivers.";
    line.append(label + " ", field);
  }

  async function verify() {
    if (check.disabled) return;
    clear("Checking the selected aircraft input…");
    check.disabled = true;
    const result = await context.invoke(id, context.requests[id]);
    if (life.signal.aborted) return;
    check.disabled = false;
    if (!result) {
      return clear("Selection refused. The receiver or source reference is invalid or out of date. Reopen it from Receivers.");
    }
  }

  function display({detail: result}) {
    if (result?.kind !== "receiverSelection" || result.receiver !== selection.receiver ||
        result.source !== selection.source) return;
    clear("");
    const age = Date.now() - result.observedAt * 1000;
    const remaining = result.maxAge * 1000 - age;
    const expire = () => clear("Selection expired. Check readiness again in Receivers.");
    if (age < 0 || remaining <= 0) return expire();
    selected("Receiver", result.receiver);
    selected("Aircraft decoder", result.source);
    const air = result.air;
    status.textContent = [result.reason, air.detail, air.aircraft + " aircraft", air.frames + " frames",
      "Review only. Change the input in Receivers."].filter(Boolean).join(" · ");
    expiry = setTimeout(expire, remaining);
  }

  if (selection) {
    context.requests[id] = selection;
    root.closest("#document").addEventListener("result", display, {signal: life.signal});
    root.append(check);
    check.onclick = verify;
    verify();
  } else if (!status.textContent) {
    status.textContent = "Open an aircraft input from Devices / Receivers to review it here.";
  }

  function close() {
    life.abort();
    delete context.requests[id];
    check.disabled = true;
    clear("Selection changed. Reopen it from Receivers.");
  }
  return {update: close, unmount: close};
});
