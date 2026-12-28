"use strict";

WorkspaceRoutes.registerExtension("firmware", "wire-jobs", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document") || root.parentElement;
  const life = new AbortController();
  const options = {signal: life.signal};
  const refreshId = "firmware-jobs.refresh";
  const stopId = "firmware-jobs.stop";
  const cancelId = "firmware-jobs.cancel";
  let context = initial;

  function add(parent, tag, text = "", style = "") {
    const element = doc.createElement(tag);
    element.textContent = text;
    element.className = style;
    parent.append(element);
    return element;
  }

  if (initial.scope !== "firmware-jobs") {
    const link = add(root, "a", initial.scope === "firmware-files" && initial.role === "operator"
      ? "Restore a backup or erase a board in Jobs" : "Review jobs and port ownership");
    link.href = "/work/devices/firmware?pane=jobs";
    return {update() {}, unmount() { root.replaceChildren(); }};
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "firmware-jobs";
  const raw = host.querySelector(".work-results pre");
  const previous = raw && {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const body = add(root, "div", "", "fj-inset");
  const events = add(body, "pre", "", "ws-raw");
  events.setAttribute("aria-label", "Raw progress");
  events.style.maxBlockSize = "var(--ws-dock-open)";
  events.style.whiteSpace = "pre-wrap";
  if (raw) {
    raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
    raw.style.overflow = "auto";
  }
  const bar = add(body, "div", "", "fj-line");
  const refresh = add(bar, "button", "Refresh jobs");
  const observed = add(bar, "span");
  const connection = add(bar, "span", "", "ws-secondary");
  connection.setAttribute("role", "status");
  const loss = add(bar, "span", "", "ws-warning");
  const scroll = add(body, "div");
  scroll.style.overflow = "auto";
  const table = add(scroll, "table");
  table.style.width = "100%";
  table.setAttribute("aria-label", "Port review");
  const header = table.createTHead().insertRow();
  for (const title of ["Port", "Owner", "Port check", "Job phase", "If interrupted"]) {
    add(header, "th", title).scope = "col";
  }
  const rows = table.createTBody();
  const fields = add(body, "div", "", "fj-line");
  const port = add(add(fields, "label", "Job port", "fj-field"), "select");
  const work = add(add(fields, "label", "Job ID", "fj-field"), "input", "", "ws-data");
  work.pattern = "[0-9a-f]{8}";
  work.autocomplete = "off";
  work.placeholder = "From the job receipt";
  const choices = add(fields, "datalist");
  choices.id = "firmware-job-ids";
  work.setAttribute("list", choices.id);
  const stop = add(fields, "button", "Request safe stop · STOP");
  const state = add(body, "div", "", "fj-notice");
  state.setAttribute("role", "status");
  add(body, "div", "A write or erase in progress continues. Keep the board connected. " +
    "A tool exit alone cannot verify board contents.", "ws-secondary");

  const endings = new WeakMap();
  const kinds = {
    flash_progress: "flash", flash_busy: "flash", flash_file_progress: "flash-file",
    restore_progress: "restore", erase_progress: "erase", backup_progress: "backup",
    cyd_progress: "cyd-detect"
  };
  let unsubscribe;
  let pending;
  let receipt;
  // The job this page started last, selected once the job list includes its port.
  let started;
  let dropped = 0;
  let frames = [];

  function phase(job) {
    const command = {flash: "firmware-jobs.flashBuild", "flash-file": "firmware-jobs.flashFile",
      restore: "firmware-jobs.restore",
      "cyd-detect": "firmware-jobs.detect"}[job.kind] || "firmware-jobs." + job.kind;
    const descriptor = context.registry.commands.find(item => item.id === command);
    const badges = descriptor ? [...descriptor.dangerClass, ...descriptor.qualifiers] : [];
    return [job.kind, job.phase, ...badges].join(" · ");
  }

  function showProgress() {
    events.textContent = frames.map(frame => JSON.stringify(frame)).join("\n");
    const ids = new Set(frames.filter(frame => frame.data.port === port.value)
      .map(frame => frame.data.flash || frame.data.work));
    choices.replaceChildren();
    for (const id of ids) add(choices, "option").value = id;
  }

  function controls(empty = false) {
    const selected = port.value && /^[0-9a-f]{8}$/.test(work.value);
    const matches = data => data?.port === port.value && (data.flash || data.work) === work.value;
    const final = selected && frames.find(frame => matches(frame.data) && endings.has(frame));
    const latest = frames.findLast(frame => matches(frame.data));
    const last = latest?.data;
    const reply = matches(receipt) ? receipt.receipt : null;
    refresh.disabled = !!pending || !context.connected || !!context.registry.reason(refreshId, context);
    stop.disabled = !!pending || !selected || !!final || latest?.event === "cyd_progress" ||
      !!context.registry.reason(stopId, context);
    for (const id of [stopId, cancelId]) {
      if (stop.disabled) delete context.requests[id];
      else context.requests[id] = {port: port.value, work: work.value};
    }
    CCFirmwareDisplay.display(state);
    if (final) {
      state.textContent = endings.get(final);
    } else if (empty === true) {
      state.textContent = "No current result. Board state unknown.";
    } else if (reply?.error === "confirm_required") {
      state.textContent = "Stop refused. A write is in progress. Keep the board connected.";
    } else if (reply) {
      state.textContent = reply.cancel_requested === true
        ? "Stop requested. Final state unknown until a matching result arrives."
        : reply.message || "Stop unconfirmed. Board state unknown.";
    } else if (last && Number.isFinite(last.percent)) {
      state.textContent = "Reported progress " + last.percent + "%. Board state unknown.";
    } else {
      state.textContent = selected ? "No matching progress yet. Board state unknown." :
        "Select a port and enter the exact job ID to request a safe stop.";
    }
  }

  function receive(event, data) {
    const field = event === "flash_progress" || event === "flash_busy" ? "flash" : "work";
    if (typeof data?.[field] !== "string" || !/^[0-9a-f]{8}$/.test(data[field]) ||
        ![...port.options].some(item => item.value && item.value === data.port)) return;
    const kind = kinds[event];
    const end = event === "flash_busy" ? {...data, busy: true} : data;
    const text = event === "flash_busy" || data.done === true ?
      CCFirmwareEnd(kind, end, "monitor").text : null;
    // Tool messages can include local paths and board identifiers.
    const safe = {};
    for (const [key, value] of Object.entries(data)) {
      const reason = key === "stopped" && ["", "silent", "cancelled", "timed out",
        "output held", "not gone"].includes(value);
      const scalar = !["serial_number", "path"].includes(key) &&
        (value === null || typeof value === "boolean" || typeof value === "number");
      safe[key] = key === "port" || key === field || reason || scalar ? value : "[withheld]";
    }
    const frame = {event, data: safe};
    if (text) endings.set(frame, text);
    frames.push(frame);
    if (frames.length > 128) {
      frames.shift();
      ++dropped;
      loss.textContent = "Dropped " + dropped + " earlier progress " + (dropped === 1 ? "record" : "records");
    }
    showProgress();
    controls();
  }

  function connect() {
    if (life.signal.aborted || unsubscribe || !context.connected ||
        context.registry.reason(refreshId, context)) return;
    const lost = () => { connection.textContent = "Progress lost. Board state unknown."; };
    const events = {
      connect() { connection.textContent = "Progress connected"; },
      disconnect: lost,
      connect_error: lost
    };
    for (const name of Object.keys(kinds)) events[name] = data => receive(name, data);
    unsubscribe = context.live.on(events);
  }

  function result({detail}) {
    if (detail?.kind === "firmware-start" && /^[0-9a-f]{8}$/.test(detail.work)) {
      // A job started beside this list: show the ports again and select it for its Stop.
      started = {port: detail.port, work: detail.work};
      const current = context;
      queueMicrotask(() => { if (current === context) invoke(refreshId); });
      return;
    } else if (detail?.receipt && detail.work) {
      receipt = detail;
    } else if (Array.isArray(detail?.ports) && "observed_at" in detail) {
      const selected = port.selectedOptions[0]?.dataset.device;
      const current = new Set(detail.ports.map(item => item.id));
      const removed = new Set([...port.options].filter(option =>
        option.value && !current.has(option.dataset.device)).map(option => option.value));
      frames = frames.filter(frame => !removed.has(frame.data.port));
      if (removed.has(receipt?.port)) receipt = null;
      observed.textContent = "Port snapshot at " + new Date(detail.observed_at * 1000).toLocaleTimeString();
      rows.replaceChildren();
      port.replaceChildren();
      add(port, "option", "Choose a port").value = "";
      for (const item of detail.ports) {
        const row = rows.insertRow();
        const name = add(row, "th", item.port);
        name.scope = "row";
        name.style.whiteSpace = "nowrap";
        add(row, "td", item.owners?.join(", ") || "None reported").style.whiteSpace = "nowrap";
        const busy = item.busy || item.owners?.length || item.jobs.length;
        add(row, "td", busy ? "Busy" : item.busy === false ? "No conflict reported" : "Unknown",
          busy ? "ws-warning" : "");
        add(row, "td", item.jobs.map(phase).join(", ") || "None reported");
        add(row, "td", item.jobs.map(job => job.consequence).join(" "));
        const option = add(port, "option", item.port);
        option.dataset.device = item.id;
        option.selected = item.id === selected;
      }
      if (started && [...port.options].some(option => option.value === started.port)) {
        port.value = started.port;
        work.value = started.work;
        started = null;
      }
      if (!port.value) work.value = "";
      showProgress();
      connect();
    } else return;
    controls();
  }

  async function invoke(id) {
    const request = context.requests[id];
    if (!request || pending || life.signal.aborted) return;
    const current = context;
    pending = id;
    controls();
    const reply = await context.invoke(id, request);
    if (current !== context || life.signal.aborted) return;
    pending = null;
    controls(!reply);
  }

  function update(next) {
    context = next;
    pending = null;
    receipt = started = null;
    frames = [];
    dropped = 0;
    observed.textContent = loss.textContent = work.value = "";
    rows.replaceChildren();
    port.replaceChildren();
    showProgress();
    context.requests[refreshId] = {};
    controls();
    if (refresh.disabled) {
      unsubscribe?.();
      unsubscribe = null;
      connection.textContent = context.registry.reason(refreshId, context) || "Offline.";
      return;
    }
    queueMicrotask(() => { if (context === next) invoke(refreshId); });
  }

  port.addEventListener("change", () => {
    work.value = "";
    showProgress();
    controls();
  }, options);
  work.addEventListener("input", controls, options);
  host.addEventListener("result", result, options);
  refresh.addEventListener("click", () => invoke(refreshId), options);
  stop.addEventListener("click", () => invoke(stopId), options);
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      unsubscribe?.();
      for (const id of [refreshId, stopId, cancelId]) delete context.requests[id];
      if (raw) Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
