"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-host-inputs", (root, context) => {
  const saved = "receivers.inputs.saved";
  const refresh = "receivers.inputs.refresh";
  const compare = "receivers.inputs.compare";
  const life = new AbortController();
  const {signal} = life;
  const buttons = new Map();
  const choices = new Map();
  let pending;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  function fact(parent, label, value) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", value);
  }

  function action(bar, id, label) {
    const button = add(bar, "button", label);
    button.type = "button";
    button.addEventListener("click", () => run(id), {signal});
    buttons.set(id, {button, label});
  }

  const panel = add(root, "section", "", "receivers");
  panel.dataset.workspace = "";
  panel.setAttribute("aria-label", "Host Wi-Fi and saved laps");
  add(panel, "h2", "Host Wi-Fi");
  const tools = add(panel, "div", "", "rx-actions");
  const filter = add(add(tools, "label", "Show adapters "), "select");
  add(filter, "option", "All adapters").value = "all";
  add(filter, "option", "USB only").value = "usb";
  action(tools, saved, "Read saved inputs");
  action(tools, refresh, "Refresh Wi-Fi hardware");
  const status = add(panel, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const inventory = add(panel, "div");
  add(panel, "h2", "Saved Wi-Fi laps");
  const picker = add(panel, "div", "", "rx-actions");
  const controls = add(panel, "div", "", "rx-actions");
  action(controls, compare, "Compare lap groups");
  const summary = add(controls, "span");
  const comparison = add(panel, "div");

  function age(at, now) {
    if (at == null || at > now) return "age unknown";
    const seconds = Math.floor(now - at);
    if (seconds < 60) return seconds + " s old";
    if (seconds < 3600) return Math.floor(seconds / 60) + " min old";
    if (seconds < 86400) return Math.floor(seconds / 3600) + " h old";
    const days = Math.floor(seconds / 86400);
    return days === 1 ? "1 day old" : days + " days old";
  }

  function showHost(data, fresh) {
    inventory.replaceChildren();
    if (!data) return fact(inventory, "Host Wi-Fi", "Unavailable. Check the host service.");
    const stamp = new Date(data.readAt * 1000).toLocaleString();
    fact(inventory, "Service at read", (data.running ? "Running" : "Idle") + " · " + stamp);
    if (!data.checked) return fact(inventory, "No inventory", "Refresh Wi-Fi hardware to check adapters.");
    fact(inventory, fresh ? "Hardware refresh" : "Saved inventory",
      age(data.checkedAt, data.readAt) + " at read · " + data.adapters.length +
      " shown of " + data.total + " · " + data.usb + " USB");
    if (data.hint) fact(inventory, "USB checks", data.hint);
    for (const row of data.adapters) {
      const bands = row.bands.length ? row.bands.join(" / ") + " GHz" : "unknown";
      const kind = row.usb ? "USB" : "USB unconfirmed";
      fact(inventory, row.interface, [kind, row.driver || "Driver unknown",
        (row.enabledKnown ? "Enabled bands " : "Supported bands ") + bands,
        row.busy ? "In use" : "", row.reason].filter(Boolean).join(" · "));
    }
    if (data.adapters.length) add(inventory, "p",
      "Drivers can cache bands. Supported bands alone do not confirm which are enabled.", "rx-result");
  }

  function draft() {
    const usbOnly = filter.value === "usb";
    context.requests[saved] = {usbOnly};
    context.requests[refresh] = {usbOnly};
    const groups = {a: [], b: []};
    for (const [ref, select] of choices) {
      if (select.value) groups[select.value].push(ref);
    }
    context.requests[compare] = {a: groups.a.join(","), b: groups.b.join(",")};
    summary.textContent = "Laps in A · " + groups.a.length + "   Laps in B · " + groups.b.length +
      ". Choose 1 to 16 per group.";
    comparison.replaceChildren();
  }

  function showChoices(laps) {
    const previous = new Map(choices);
    choices.clear();
    picker.replaceChildren();
    if (!laps?.length) add(picker, "span", laps ? "No completed laps with observations." :
      "Saved laps unavailable. Check drive storage.");
    for (const lap of laps || []) {
      const label = add(picker, "label", lap.record + " · " +
        age(lap.ended, Date.now() / 1000) + " ");
      const select = add(label, "select");
      select.setAttribute("aria-label", "Group for " + lap.record);
      add(select, "option", "Skip").value = "";
      add(select, "option", "A").value = "a";
      add(select, "option", "B").value = "b";
      select.value = previous.get(lap.ref)?.value || "";
      choices.set(lap.ref, select);
    }
    draft();
  }

  function measurement({samples, medianSeconds}) {
    return (medianSeconds == null ? "unknown" : Number(medianSeconds.toFixed(3)) + " s") +
      " (" + samples + (samples === 1 ? " sample)" : " samples)");
  }

  function showGroups(data) {
    comparison.replaceChildren();
    add(comparison, "p", "For observations shared by A and B, delay runs from lap start to " +
      "first sighting. Interval runs between first sightings in consecutive laps of the same group. " +
      "Missing times and overlapping intervals are excluded.", "rx-result");
    fact(comparison, "Unknown band", "Wi-Fi rows excluded · A " + data.unknownBandA +
      " · B " + data.unknownBandB);
    for (const band of data.bands) {
      add(comparison, "h2", band.band + " GHz · " + band.shared + " shared of " + band.union);
      for (const key of ["a", "b"]) {
        const row = band[key];
        fact(comparison, key.toUpperCase() + " · " + row.distinct + " distinct",
          "Median delay " + measurement(row.delay) + " · " + row.unknown + " unknown · " +
          "Median interval " + measurement(row.interval) + " · " + row.missing + " missing");
      }
    }
  }

  function blocked(id) {
    if (context.denied) return "Access denied.";
    if (context.stale || context.connected === false) return "Stale. Reconnect to read inputs.";
    return context.registry.reason(id, context);
  }

  function sync() {
    panel.setAttribute("aria-busy", String(!!pending));
    filter.disabled = !!pending || !!(blocked(saved) && blocked(refresh));
    for (const select of choices.values()) select.disabled = !!pending || !!blocked(compare);
    for (const [id, {button, label}] of buttons) {
      button.textContent = pending?.id === id ? "Cancel wait" : label;
      button.disabled = pending ? pending.id !== id : !!blocked(id);
      button.title = blocked(id) || "";
    }
  }

  function cancel() {
    context.emit("cancelConfirmation");
    pending = null;
    sync();
    status.textContent = "Wait cancelled. A hardware refresh already requested may still finish.";
  }

  async function run(id) {
    if (pending) return cancel();
    if (blocked(id)) return;
    const ticket = pending = {id};
    sync();
    status.textContent = buttons.get(id).label + "… Press Escape to cancel the wait.";
    const result = await context.invoke(id, context.requests[id]);
    if (signal.aborted || pending !== ticket) return;
    pending = null;
    sync();
    if (!result) {
      status.textContent = "Refused or interrupted. Earlier results may be stale. Read saved inputs again.";
    }
  }

  root.closest("#document").addEventListener("result", ({detail}) => {
    if (detail?.kind === "lapGroups" && !blocked(compare)) {
      showGroups(detail);
      status.textContent = "Laps compared · A " + detail.a + " · B " + detail.b;
    } else if (detail?.kind === "hostInputs" && !blocked(saved)) {
      showHost(detail.inventory, false);
      showChoices(detail.laps);
      status.textContent = "Read saved inputs without checking hardware.";
    } else if (detail?.kind === "hostInventory" && !blocked(refresh)) {
      showHost(detail.inventory, true);
      status.textContent = "Wi-Fi inventory refreshed.";
    }
  }, {signal});
  panel.addEventListener("change", event => {
    context.emit("cancelConfirmation");
    if (event.target === filter) inventory.replaceChildren();
    draft();
    status.textContent = event.target === filter ? "Read inputs to apply the filter." : summary.textContent;
  }, {signal});
  panel.addEventListener("keydown", event => {
    if (event.key === "Escape" && pending) {
      event.preventDefault();
      cancel();
    }
  }, {signal});

  function update(next) {
    context = next;
    pending = null;
    panel.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    inventory.replaceChildren();
    picker.replaceChildren();
    choices.clear();
    draft();
    sync();
    status.textContent = blocked(saved) || "Read saved inputs to see the last inventory and choose laps.";
  }

  update(context);
  return {update, unmount() {
    life.abort();
    for (const id of buttons.keys()) delete context.requests[id];
    root.replaceChildren();
  }};
});
