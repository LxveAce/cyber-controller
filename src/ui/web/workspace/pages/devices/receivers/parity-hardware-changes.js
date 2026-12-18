"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-hardware-changes", (root, context) => {
  const id = "receivers.hardwareChanges";
  const life = new AbortController();
  const {signal} = life;
  const checks = {
    driver: "Stalled. The driver did not recognize the Blog V4. Recheck after updating the driver.",
    open: "Stalled. Could not open the receiver. Check the driver and other users.",
    transfer: "Stalled. USB transfer failed. Check the cable and USB port.",
    silent: "Stalled. No samples reported. Check the driver and connection.",
    tuner: "Unsupported tuner. Check receiver compatibility.",
    missing: "Missing during the check. Refresh the inventory.",
    cancelled: "Check cancelled. Driver status unknown.",
    pending: "Check may still be running. Wait before checking again.",
    unavailable: "Receiver tool unavailable. Check its installation.",
    failed: "Check failed. Cause unknown. Refresh the inventory and retry.",
    samples: "Samples received.",
    responded: "HackRF responded. Sampling was not tested."
  };
  let current = new Map();
  let history = [];
  let dropped = 0;
  let pending;
  let blocked;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "receivers");
  panel.dataset.workspace = "";
  panel.setAttribute("aria-label", "Receiver changes");
  const bar = add(panel, "div", "", "rx-actions");
  const choice = add(add(bar, "label", "Driver recheck "), "select");
  const action = add(bar, "button");
  action.type = "button";
  const message = add(panel, "p", "", "rx-result");
  const notice = add(panel, "div");
  notice.setAttribute("role", "status");
  notice.setAttribute("aria-atomic", "true");
  const report = add(panel, "div");

  function when(at) {
    return new Date(at * 1000).toLocaleString();
  }

  function draft() {
    context.requests[id] = {receiver: choice.value};
  }

  function options() {
    const previous = choice.value;
    choice.replaceChildren();
    add(choice, "option", "Inventory only").value = "";
    for (const device of current.values()) {
      if (!device.stable) continue;
      const option = add(choice, "option", device.key + (device.busy ? " · In use" : ""));
      option.value = device.key;
      option.disabled = device.busy;
      option.selected = !device.busy && device.key === previous;
    }
    draft();
  }

  function describe(check) {
    if (!check) return "Unknown";
    return when(check.at) + " · " + checks[check.state] +
      (check.loss == null ? "" : " Lost at least " + check.loss + " bytes.");
  }

  function draw(at) {
    report.replaceChildren();
    const groups = new Map();
    for (const event of history) {
      if (!groups.has(event.key)) groups.set(event.key, []);
      groups.get(event.key).push(event);
    }
    message.textContent = when(at) + " · " +
      (current.size ? current.size + " reported" : "No receivers reported. Check the connection.") +
      " · Changes since opening this page" + (dropped ? " · " + dropped + " older changes omitted" : "");
    for (const key of new Set([...current.keys(), ...groups.keys()])) {
      const device = current.get(key);
      const events = groups.get(key) || [];
      const last = events.at(-1);
      const article = add(report, "article");
      const heading = add(article, "h2", key);
      add(heading, "span", !device ? "Missing from inventory" : device.busy ? "In use" :
        !device.stable ? "Index only · Identity unknown" : "Present");
      const check = device ? device.check : last.check;
      add(article, "p", "Last driver check · " + describe(check), "rx-result");
      if (device?.stable && (!check || device.prior)) {
        add(article, "p", "Recheck after attachment to verify this connection.", "rx-result ws-warning");
      }
      for (const event of events) {
        const row = add(article, "div", "", "rx-fact");
        add(row, "span", when(event.at), "ws-secondary");
        add(row, "span", event.text);
      }
    }
  }

  function accept(result) {
    const next = new Map();
    const changes = [];
    function record(device, text) {
      changes.push({key: device.key, at: result.observedAt, check: device.check, text});
    }
    for (const device of result.devices) {
      const before = current.get(device.key);
      const changed = device.check && (device.check.at !== before?.check?.at ||
        device.check.state !== before?.check?.state);
      const rechecked = result.rechecked === device.key;
      const prior = !rechecked && (!before || (before.prior && !changed));
      next.set(device.key, {...device, prior});
      if (!before) {
        const known = history.some(event => event.key === device.key);
        record(device, !device.stable ? "Index appeared" : known ? "Reattached" : "Attached");
      }
      if (changed && (before || rechecked)) record(device, checks[device.check.state]);
      if (before && before.busy !== device.busy) record(device, device.busy ? "In use" : "Reader released");
    }
    for (const device of current.values()) {
      if (!next.has(device.key)) record(device, device.stable ? "Removed from inventory" : "Index absent");
    }
    current = next;
    history.push(...changes);
    const excess = Math.max(0, history.length - 100);
    history.splice(0, excess);
    dropped += excess;
    notice.textContent = changes.map(change => change.key + " · " + change.text).join(" · ");
    options();
    draw(result.observedAt);
  }

  function ready() {
    pending = null;
    action.textContent = "Check receiver changes";
    action.disabled = choice.disabled = !!blocked;
    report.setAttribute("aria-busy", "false");
  }

  function cancel() {
    if (!pending) return;
    context.emit("cancelConfirmation");
    ready();
    message.textContent = "Wait cancelled. The receiver check may still finish. Refresh to see its result.";
  }

  async function run() {
    if (pending) return cancel();
    if (blocked) return;
    choice.disabled = true;
    action.textContent = "Cancel wait";
    report.setAttribute("aria-busy", "true");
    message.textContent = "Reading receivers… Press Escape to cancel the wait.";
    notice.textContent = "";
    const request = context.invoke(id, context.requests[id]);
    pending = request;
    const result = await request;
    if (pending !== request || signal.aborted) return;
    ready();
    if (result) accept(result);
    else message.textContent = "Stale · Check refused or interrupted. Refresh the inventory and retry.";
  }

  action.addEventListener("click", run, {signal});
  choice.addEventListener("change", draft, {signal});
  root.closest("#document").addEventListener("result", ({detail}) => {
    if (!blocked && !pending && detail?.kind === "receiverChanges") accept(detail);
  }, {signal});
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && pending) {
      event.preventDefault();
      cancel();
    }
  }, {signal});

  function update(next) {
    context = next;
    panel.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    const denied = next.denied ? "Access denied." : next.registry.reason(id, next);
    blocked = denied || (next.stale || next.connected === false ?
      "Stale · Reconnect to check receivers." : "");
    if (denied) {
      current = new Map();
      history = [];
      dropped = 0;
      report.replaceChildren();
    }
    ready();
    options();
    notice.textContent = "";
    message.textContent = blocked || (history.length ? "Stale · Refresh the inventory." :
      "Check the inventory, then select a receiver to recheck its driver.");
  }

  update(context);
  return {update, unmount() {
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
