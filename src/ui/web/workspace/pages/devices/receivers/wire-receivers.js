"use strict";

WorkspaceRoutes.registerExtension("receivers", "wire-receivers", (root, initial) => {
  const id = "receivers.load";
  const host = root.closest("#document");
  const life = new AbortController();
  let context, blocked, selection = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "receivers";
  root.dataset.workspace = "";
  const form = add(root, "form");
  const fields = add(form, "div", "", "rx-actions");
  const adapter = add(add(fields, "label", "Interface"), "input");
  adapter.maxLength = 128;
  adapter.placeholder = "Optional, for local status";
  const width = add(add(fields, "label", "Window (ms)"), "input");
  width.type = "number";
  width.min = "1";
  width.value = "1000";
  const submit = add(fields, "button");
  submit.type = "submit";
  const guide = add(form, "p", "Paste one row per reading from a single reader, in time order. " +
    "Separate fields with commas. Use cumulative losses in samples. Leave unknowns blank.", "rx-result");
  guide.id = "receiver-load-guide";
  const label = add(form, "label", "Time (ms), receiver loss, forwarding loss, CPU %, queue depth, storage %",
    "rx-result ws-secondary");
  label.htmlFor = "receiver-readings";
  const readings = add(form, "textarea");
  readings.id = label.htmlFor;
  readings.setAttribute("aria-describedby", guide.id);
  readings.spellcheck = false;
  readings.rows = 3;
  readings.maxLength = 32768;
  readings.style.width = "100%";
  readings.style.fontFamily = "var(--ws-font-data)";
  const status = add(root, "p", "", "rx-result ws-secondary");
  status.setAttribute("role", "status");
  const report = add(root, "section", "", "rx-columns");
  report.setAttribute("aria-label", "Receiver load comparison");

  function fact(parent, name, value, warning = false) {
    const row = add(parent, "div", "", "rx-fact");
    add(row, "span", name, "ws-secondary");
    add(row, "span", value, warning ? "ws-warning" : "");
  }

  function loss(parent, name, count, reset) {
    fact(parent, name, reset ? "Unknown · Counter reset" : count == null ? "Unknown" :
      count + " samples", reset || count == null || count > 0);
  }

  function amount(value, suffix = "") {
    return value == null ? "Unknown" : +value.toFixed(2) + suffix;
  }

  function showWindow(parent, row) {
    const load = row.receiver;
    add(parent, "h2", row.start_ms + " to " + row.end_ms + " ms");
    loss(parent, "Receiver loss", load?.reader_loss, load?.counter_reset);
    loss(parent, "Forwarding loss", row.forwarding_loss, row.forwarding_reset);
    fact(parent, "Mean CPU", amount(load?.cpu_percent, "%"));
    fact(parent, "Mean queue depth", amount(load?.queue_depth));
    fact(parent, "Mean storage used", amount(load?.storage_percent, "%"));
  }

  function showState(parent, data) {
    const row = data.adapter;
    add(parent, "h2", "Last local reports");
    const source = {helper: "Local helper", direct: "Desktop"}[data.service?.mode];
    fact(parent, "Radio service", data.wifi ? data.reason || source || "Unknown" : "Unavailable",
      !data.wifi || !!data.reason);
    fact(parent, "SDR decoders", data.sdr ? data.active + " active" : "Unavailable", !data.sdr);
    fact(parent, "Interface", row.interface || "No matching report", !row.available);
    if (row.interface && !row.available) fact(parent, "Inventory", "Adapter unavailable", true);
    if (row.reason) fact(parent, "Adapter", row.reason, true);
    if (row.owner) fact(parent, "In use by", row.owner, true);
    const power = row.power;
    const known = power?.stale === false && power.headroom_ma != null;
    fact(parent, "USB headroom", known ? power.hub + " · " + amount(power.headroom_ma, " mA") :
      power?.stale ? "Stale · Unknown" : "Unknown", !known || power.headroom_ma < 0);
    if (row.power_state) {
      const states = {running: "Running", pausing: "Pausing", paused: "Paused",
        resuming: "Trial pending", verifying: "Waiting for a new measurement", restored: "Load confirmed"};
      fact(parent, "Power guard", states[row.power_state] || "Unknown");
    }
    if (row.uncertain) fact(parent, "Restoration", "Unresolved. Check adapter identity and mode.", true);
    const check = row.check;
    if (!check && !row.restoration && !row.prior_mode) return;
    add(parent, "h2", "Last borrowed adapter");
    fact(parent, "Prior mode", row.prior_mode || "Unknown");
    fact(parent, "Restore check", check?.reason || (check?.verified ? "Passed" : "No verified result"));
    const verified = !row.uncertain && (check ? check.verified === true :
      row.restoration?.restored === true && row.restoration.uncertain === false);
    fact(parent, "Mode at check", verified ? "Managed · Verified" : "Unknown · Unresolved", !verified);
  }

  host.addEventListener("result", ({detail}) => {
    const data = detail?.receiverLoad;
    if (blocked || data?.selection !== selection) return;
    report.replaceChildren();
    status.textContent = "Local status may be newer than the recording. Load and loss in the same interval " +
      "do not establish a cause.";
    const timeline = add(report, "div");
    for (const row of data.windows) showWindow(timeline, row);
    showState(add(report, "div"), data);
  }, {signal: life.signal});

  function draft() {
    selection++;
    report.replaceChildren();
    status.textContent = blocked || "Levels apply until the next reading, up to one window. " +
      "End on a window boundary with the last three fields blank.";
    submit.disabled = !!blocked || !readings.value.trim() || !width.validity.valid || !width.value;
    if (submit.disabled) delete context.requests[id];
    else context.requests[id] = {interface: adapter.value.trim(), readings: readings.value,
      windowMs: width.valueAsNumber, selection};
  }

  form.addEventListener("input", draft, {signal: life.signal});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const request = context.requests[id];
    submit.disabled = true;
    report.replaceChildren();
    status.textContent = "Comparing recorded load…";
    try {
      const result = await context.invoke(id, request);
      if (!result && selection === request.selection) status.textContent = "No comparison. Check the command message.";
    } finally {
      if (selection === request.selection) submit.disabled = false;
    }
  }, {signal: life.signal});

  function update(next) {
    context = next;
    root.dataset.theme = next.theme || "dark";
    const command = next.registry.commands.find(item => item.id === id);
    blocked = next.denied ? "Access denied." : next.connected === false || next.stale ?
      "Reconnect to compare readings." : next.registry.reason(id, next);
    submit.textContent = command?.label || "";
    submit.hidden = !command;
    adapter.disabled = readings.disabled = width.disabled = !!blocked;
    draft();
  }

  update(initial);
  return {update, unmount() {
    selection++;
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
