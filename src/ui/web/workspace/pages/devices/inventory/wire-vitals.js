"use strict";

WorkspaceRoutes.registerExtension("inventory", "wire-vitals", (root, context) => {
  const id = "inventory.vitals";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const { signal } = life;
  const fields = new Map();

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "inventory-vitals";
  add(root, "style", `
    #document > section:has(> .inventory-vitals) > h2 { padding: 4px 12px; }
    .inventory-vitals { padding: 4px 12px; font-size: 13px; }
    .inventory-vitals .inputs { display: grid; gap: 8px; margin: 8px 0;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, 360px), 1fr)); }
    .inventory-vitals .group { display: flex; flex-wrap: wrap; gap: 8px; min-width: 0; }
    .inventory-vitals label { flex: 1 1 0; min-width: 0; color: var(--secondary); }
    .inventory-vitals label:first-child { flex-basis: 100%; }
    .inventory-vitals :is(input, textarea) { display: block; width: 100%; margin-top: 4px;
      font: 13px/20px Consolas, monospace; min-height: var(--control); padding: 0 8px;
      color: var(--text); background: var(--canvas); border: 1px solid var(--secondary);
      border-radius: 3px; }
    .inventory-vitals textarea { resize: vertical; }
    .inventory-vitals [role=region] { margin-top: 12px; }
    .inventory-vitals h3 { background: var(--header); padding: 4px 8px; margin-top: 8px; }
    .inventory-vitals p { padding: 4px 0; }
    .inventory-vitals p:empty { padding: 0; }
    .inventory-vitals .note { color: var(--secondary); }
    .inventory-vitals .caution { color: var(--warning); }
    #document:has(.inventory-vitals [data-reviewed]) > .work-results pre {
      max-height: 144px; overflow: auto; font: 13px/20px Consolas, monospace;
    }
    @media (max-width: 640px) { .inventory-vitals label { flex-basis: 100%; } }
  `);
  add(root, "p", "Leave the saved replies blank for system health alone. " +
    "Use capture times with a UTC offset or leave them blank if unknown.").className = "note";
  const inputs = add(root, "div");
  inputs.className = "inputs";

  function field(group, name, title, hint, multiline = false) {
    const label = add(group, "label", title);
    const input = add(label, multiline ? "textarea" : "input");
    if (multiline) input.rows = 3;
    input.placeholder = hint;
    input.spellcheck = false;
    input.autocomplete = "off";
    fields.set(name, input);
  }

  const clock = add(inputs, "div");
  clock.className = "group";
  field(clock, "clock", "Clock reply", "One CLOCK_STATUS or CLOCK_HARDWARE line", true);
  field(clock, "connection", "Connection label", "Required for a clock reply");
  field(clock, "clockTime", "Clock capture time", "ISO 8601 with offset");
  const peripheral = add(inputs, "div");
  peripheral.className = "group";
  field(peripheral, "peripheral", "Peripheral reply",
    "One JSON health or status line, including its final newline", true);
  field(peripheral, "firmware", "Recorded firmware", "Required for status");
  field(peripheral, "peripheralTime", "Peripheral capture time", "ISO 8601 with offset");

  const button = add(root, "button", context.registry.commands.find(item => item.id === id).label);
  button.type = "button";
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const report = add(root, "div");
  report.setAttribute("role", "region");
  report.setAttribute("aria-label", "Health evidence");

  function draft() {
    context.requests[id] = Object.fromEntries(Array.from(fields, ([name, field]) =>
      [name, name === "clock" ? field.value.replace(/\n$/, "") : field.value]));
  }

  function age(check) {
    if (check.age_ms == null) return "Age unknown";
    return (check.freshness === "stale" ? "Stale" : "Fresh") + " · " + check.age_ms / 1000 + " s old";
  }

  function show({ detail }) {
    report.replaceChildren();
    delete report.dataset.reviewed;
    if (!detail?.system || !Object.hasOwn(detail, "peripheral")) return;
    report.dataset.reviewed = "";
    const { system, clock, peripheral, max_age_ms } = detail;
    status.textContent = detail.error || "";
    add(report, "h3", "System · Reviewed " + system.timestamp);
    const percent = value => value == null ? "Missing" : value + "%";
    const gps = system.gps;
    const fix = gps.stale ? "Stale" : !gps.has_fix ? "No fix" : gps.sure ? "Fix" : "Uncertain fix";
    add(report, "p", [
      "CPU " + (system.cpu_stale ? "Stale" : percent(system.cpu_percent)),
      "Memory " + percent(system.memory_percent),
      "Disk " + (system.disk_total_gb ? percent(system.disk_percent) : "Unknown"),
      "Battery " + percent(system.battery_percent),
      "GPS " + fix + (gps.age_s == null ? "" : " · " + gps.age_s + " s old"),
    ].join("  ·  "));
    if (!clock && !peripheral) return;
    add(report, "p", "Ages at review. Reports older than " + max_age_ms / 1000 +
      " s are stale. Saved readings are unverified.").className = "note";
    if (clock) {
      const [reading] = clock.readings;
      add(report, "h3", "Clock · " + age(clock));
      const match = reading.matches_host == null ? "Host comparison unknown" :
        reading.matches_host ? "Matches host" : "Differs from host";
      const drift = reading.drift_seconds == null ? "" : " · Drift " + reading.drift_seconds + " s";
      const time = reading.device_time || (reading.valid ? "UTC epoch " + reading.epoch : "");
      add(report, "p", reading.valid ? match + drift + " · " + time : "Invalid clock reading");
    }
    if (peripheral) {
      add(report, "h3", "Peripheral " + peripheral.reply + " · " + age(peripheral));
      const values = [];
      const missing = [];
      for (const { field, value } of peripheral.reported) {
        if (value == null) missing.push(field);
        else values.push(field + " " + value);
      }
      if (values.length) add(report, "p", values.join("  ·  "));
      if (missing.length) add(report, "p", "Missing · " + missing.join(", ")).className = "caution";
      add(report, "p", "Experimental firmware. Optical reports cannot identify a device " +
        "or establish that a camera is present.").className = "note";
    }
  }

  function update(next) {
    context = next;
    report.replaceChildren();
    delete report.dataset.reviewed;
    const reason = context.registry.reason(id, context);
    status.textContent = reason || "";
    button.disabled = Boolean(reason);
    draft();
  }

  inputs.addEventListener("input", () => {
    draft();
    if (report.hasAttribute("data-reviewed")) {
      status.textContent = "Inputs changed. Review again to update the results below.";
    }
  }, { signal });
  host.addEventListener("result", show, { signal });
  button.addEventListener("click", async () => {
    const active = context;
    const request = context.requests[id];
    status.textContent = "Checking health…";
    const result = await context.invoke(id, request);
    if (!signal.aborted && active === context && !result) {
      status.textContent = "No new result. Check the workspace message and try again.";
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
