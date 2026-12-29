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
    const files = initial.scope === "firmware-files" && initial.role === "operator";
    const link = add(root, "a", files
      ? "Back up, restore or erase a board in Jobs" : "Review jobs and port ownership");
    link.href = "/work/devices/firmware?pane=jobs";
    if (files) {
      const device = new URLSearchParams(doc.location.search).get("device");
      const panel = add(add(root, "p"), "a", "Detect CYD panel in Jobs · WRITES · ERASES");
      panel.href = link.href + (device ? "&device=" + encodeURIComponent(device) : "");
      panel.after(" · Detection overwrites the firmware.");
    }
    return {update() {}, unmount() { root.replaceChildren(); }};
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  root.className = "firmware-jobs";
  const raw = host.querySelector(".work-results pre");
  const previous = raw && {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const body = add(root, "div", "", "fj-inset");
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
  const manual = add(body, "button", "Choose firmware manually");
  manual.addEventListener("click", () => host.dispatchEvent(new CustomEvent("chooseFirmware")), options);
  add(body, "div", "A write or erase in progress continues. Keep the board connected. " +
    "A tool exit alone cannot verify board contents.", "ws-secondary");

  const tools = add(body, "div", "", "fj-line");
  add(tools, "strong", "Tool output");
  const identity = add(tools, "span", "", "ws-secondary ws-data");
  const omitted = add(tools, "span", "", "ws-warning");
  const search = add(body, "div", "", "fj-line");
  const find = add(add(search, "label", "Find", "fj-field"), "input");
  find.type = "search";
  find.autocomplete = "off";
  const count = add(search, "span", "", "ws-secondary");
  count.setAttribute("role", "status");
  const pause = add(search, "button", "Pause scroll");
  const waiting = add(search, "span", "", "ws-secondary");
  const save = add(search, "button", "Save flash log");
  const output = add(body, "pre", "", "ws-raw");
  output.setAttribute("aria-label", "Tool output");
  output.tabIndex = 0;
  output.style.maxBlockSize = "calc(var(--ws-dock-open) + 2 * var(--ws-raw-line))";
  output.style.whiteSpace = "pre-wrap";
  output.style.margin = "0";
  output.style.padding = "var(--ws-gap-sm)";
  output.style.background = "var(--ws-header)";
  const details = add(body, "details");
  add(details, "summary", "Raw progress");
  const events = add(details, "pre", "", "ws-raw");
  events.setAttribute("aria-label", "Raw progress");
  events.style.maxBlockSize = "var(--ws-dock-open)";
  events.style.whiteSpace = "pre-wrap";

  const logs = new Map();
  const gap = "Connection lost here. Lines may be missing.";
  let shown, pausedAt = null, match = 0;
  let drawing;

  function append(portName, id, line) {
    if (!logs.has(portName)) logs.set(portName, new Map());
    const jobs = logs.get(portName);
    if (!jobs.has(id)) jobs.set(id, {lines: [], dropped: 0});
    const log = jobs.get(id);
    const shape = JSON.stringify(line.split(/0x[0-9a-f]+|\d+/gi));
    if (shape === log.shape && line !== log.lines.at(-1)) log.lines.pop();
    log.shape = shape;
    log.lines.push(line);
    if (log.lines.length > 1000) {
      log.lines.shift();
      ++log.dropped;
    }
  }

  function drawLog(step) {
    const log = logs.get(port.value)?.get(work.value);
    if (shown !== log) {
      shown = log;
      pausedAt = null;
      find.value = "";
      match = 0;
    }
    identity.textContent = log ? port.value + " · " + work.value : "";
    save.disabled = pause.disabled = find.disabled = !log;
    const lines = log?.lines || [];
    const total = (log?.dropped || 0) + lines.length;
    omitted.textContent = log?.dropped ? droppedText(log) : "";
    pause.textContent = pausedAt == null ? "Pause scroll" : "Resume scroll";
    const unread = pausedAt == null ? 0 : total - pausedAt;
    waiting.textContent = unread ? unread + (unread === 1 ? " new line" : " new lines") : "";
    const text = lines.join("\n");
    const query = find.value;
    const hits = [];
    if (query) {
      const literal = new RegExp(query.replace(/[.*+?^$()|[\]{}\\]/g, "\\$&"), "giu");
      for (const hit of text.matchAll(literal)) hits.push(hit.index);
    }
    const top = output.scrollTop;
    count.textContent = query ? "No matches" : "";
    if (hits.length) {
      match = (match + (step ?? 0) + hits.length) % hits.length;
      count.textContent = (match + 1) + " of " + hits.length;
      const start = hits[match];
      output.textContent = text.slice(0, start);
      const mark = add(output, "mark", text.slice(start, start + query.length));
      output.append(text.slice(start + query.length));
      if (step === undefined) output.scrollTop = top;
      else output.scrollTop += mark.getBoundingClientRect().top - output.getBoundingClientRect().top -
        output.clientHeight / 2;
    } else {
      output.textContent = log ? text : "No tool lines received.";
      output.scrollTop = pausedAt == null && !query ? output.scrollHeight : top;
    }
  }

  function droppedText(log) {
    return log.dropped + (log.dropped === 1 ? " earlier line dropped" : " earlier lines dropped");
  }

  find.addEventListener("input", () => { match = 0; drawLog(0); }, options);
  find.addEventListener("keydown", e => {
    if (e.key !== "Enter") return;
    e.preventDefault();
    drawLog(e.shiftKey ? -1 : 1);
  }, options);
  pause.addEventListener("click", () => {
    pausedAt = pausedAt == null ? shown.lines.length + shown.dropped : null;
    if (pausedAt == null) find.value = "";
    drawLog();
  }, options);
  save.addEventListener("click", () => {
    const lines = ["Port " + port.value, "Job ID " + work.value, droppedText(shown),
      ...shown.lines, state.textContent, ""];
    const link = doc.createElement("a");
    link.download = "flash-" + work.value + ".txt";
    link.href = URL.createObjectURL(new Blob([lines.join("\n")], {type: "text/plain;charset=utf-8"}));
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 0);
  }, options);

  const resize = new ResizeObserver(() => {
    if (pausedAt == null && !find.value) output.scrollTop = output.scrollHeight;
  });
  resize.observe(output);

  const endings = new WeakMap();
  const detections = new Map();
  let panels = {};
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

  function panelEnd(data) {
    const variant = typeof data.variant === "string" && Object.hasOwn(panels, data.variant)
      ? panels[data.variant] : "";
    const message = CCFirmwareEnd("cyd-detect", data, "monitor").text;
    let report = "Panel identification is inconclusive.";
    if (data.busy === true || message.startsWith("Port busy.")) report = "Port busy. Detection did not start.";
    else if (message.startsWith("Another program holds the port.")) report = "Another program holds the port.";
    else if (data.success === false || message.startsWith("Detection failed.")) report = "Detection failed.";
    else if (data.status === "cyd" && variant) report = "Panel identified. " + variant + ".";
    else if (data.status === "not_cyd") report = "Probe reported no CYD display.";
    const change = data.firmware_changed === true ? "Firmware changed. Install working firmware again separately." :
      data.firmware_changed === false ? "Firmware did not change." : "Firmware change unknown.";
    return report + " " + change + (data.status === "cyd" && variant ? "" : " Choose the panel manually.");
  }

  function showProgress() {
    events.textContent = frames.map(frame => JSON.stringify(frame)).join("\n");
    const ids = new Set(frames.filter(frame => frame.data.port === port.value)
      .map(frame => frame.data.flash || frame.data.work));
    for (const key of logs.get(port.value)?.keys() || []) ids.add(key);
    choices.replaceChildren();
    for (const id of ids) add(choices, "option").value = id;
    drawLog();
  }

  function controls(empty = false) {
    const selected = port.value && /^[0-9a-f]{8}$/.test(work.value);
    const matches = data => data?.port === port.value && (data.flash || data.work) === work.value;
    const detection = detections.get(port.value);
    const ours = matches(detection);
    const panel = ours || frames.some(frame => frame.event === "cyd_progress" &&
      matches(frame.data));
    const relevant = frame => matches(frame.data) && (!panel || frame.event === "cyd_progress");
    const final = selected && frames.find(frame => relevant(frame) && endings.has(frame));
    const latest = frames.findLast(relevant);
    const last = latest?.data;
    const reply = matches(receipt) ? receipt.receipt : null;
    const outcome = ours ? detection.end : endings.get(final);
    manual.hidden = !panel || !outcome;
    refresh.disabled = !!pending || !context.connected || !!context.registry.reason(refreshId, context);
    stop.disabled = !!pending || !selected || !!final || panel ||
      port.selectedOptions[0]?.dataset.detecting === "yes" || !!context.registry.reason(stopId, context);
    for (const id of [stopId, cancelId]) {
      if (stop.disabled) delete context.requests[id];
      else context.requests[id] = {port: port.value, work: work.value};
    }
    CCFirmwareDisplay.display(state);
    if (outcome) {
      state.textContent = outcome;
    } else if (panel) {
      state.textContent = (last && context.live.connected() ? "Detecting CYD panel. " : "") +
        "No final result. Firmware change unknown. Keep the board connected.";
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
    if (event !== "cyd_progress" && typeof data.masked === "string") {
      for (const line of data.masked.split(/\r\n?|\n/)) append(data.port, data[field], line);
    }
    const kind = kinds[event];
    const end = event === "flash_busy" ? {...data, busy: true} : data;
    const text = event === "flash_busy" || data.done === true ?
      (event === "cyd_progress" ? panelEnd(data) : CCFirmwareEnd(kind, end, "monitor").text) : null;
    const detection = detections.get(data.port);
    if (event === "cyd_progress" && detection?.work === data.work && text) detection.end ||= text;
    // Tool messages can include local paths and board identifiers.
    const log = logs.get(data.port)?.get(data[field]);
    if (text && log) log.finished = true;
    const safe = {};
    for (const [key, value] of Object.entries(data)) {
      if (key === "masked") continue;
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
    controls();
    if (!drawing) drawing = requestAnimationFrame(() => {
      drawing = null;
      showProgress();
    });
  }

  function connect() {
    if (life.signal.aborted || unsubscribe || !context.connected ||
        context.registry.reason(refreshId, context)) return;
    const lost = () => {
      connection.textContent = "Progress lost. Board state unknown.";
      controls();
      for (const [name, jobs] of logs) {
        for (const [id, log] of jobs) {
          if (!log.finished && log.lines.at(-1) !== gap) append(name, id, gap);
        }
      }
      drawLog();
    };
    const events = {
      connect() { connection.textContent = "Progress connected"; },
      disconnect: lost,
      connect_error: lost
    };
    for (const name of Object.keys(kinds)) events[name] = data => receive(name, data);
    unsubscribe = context.live.on(events);
  }

  function result({detail}) {
    if (detail?.kind === "firmware-look") {
      panels = detail.panels;
      return;
    }
    if (detail?.kind === "firmware-start" && /^[0-9a-f]{8}$/.test(detail.work)) {
      started = detail;
      if (detail.job === "cyd-detect") {
        const option = [...port.options].find(item => item.value === detail.port);
        if (option && option.dataset.device !== detail.deviceId) {
          started = null;
          return;
        }
        // The socket can beat the HTTP reply. Keep the first matching end beyond log eviction.
        const early = frames.find(frame => frame.event === "cyd_progress" && endings.has(frame) &&
          frame.data.port === detail.port && frame.data.work === detail.work);
        detections.set(detail.port, {...detail, end: endings.get(early)});
        if (option) {
          port.value = detail.port;
          work.value = detail.work;
          started = null;
          showProgress();
          controls();
          state.scrollIntoView({block: "nearest"});
        }
      }
      const current = context;
      queueMicrotask(() => { if (current === context) invoke(refreshId); });
      return;
    } else if (detail?.receipt && detail.work) {
      receipt = detail;
    } else if (Array.isArray(detail?.ports) && "observed_at" in detail) {
      const selected = port.selectedOptions[0]?.dataset.device;
      const current = new Map(detail.ports.map(item => [item.port, item.id]));
      const removed = new Set([...port.options].filter(option =>
        option.value && current.get(option.value) !== option.dataset.device).map(option => option.value));
      for (const name of removed) {
        logs.delete(name);
        detections.delete(name);
      }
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
        if (item.jobs.some(job => ["detect", "cyd-detect"].includes(job.kind))) {
          option.dataset.detecting = "yes";
        }
        option.selected = item.id === selected;
      }
      if (started) {
        if (current.has(started.port) && (!started.deviceId || current.get(started.port) === started.deviceId)) {
          port.value = started.port;
          work.value = started.work;
        } else detections.delete(started.port);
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
    logs.clear();
    detections.clear();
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
  work.addEventListener("input", () => {
    controls();
    drawLog();
  }, options);
  host.addEventListener("result", result, options);
  refresh.addEventListener("click", () => invoke(refreshId), options);
  stop.addEventListener("click", () => invoke(stopId), options);
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      resize.disconnect();
      cancelAnimationFrame(drawing);
      logs.clear();
      shown = null;
      unsubscribe?.();
      for (const id of [refreshId, stopId, cancelId]) delete context.requests[id];
      if (raw) Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
