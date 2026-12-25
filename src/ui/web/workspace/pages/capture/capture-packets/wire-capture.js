"use strict";

WorkspaceRoutes.registerExtension("capture-packets", "wire-capture", (root, context) => {
  const list = "capture-packets.interfaces", start = "capture-packets.record";
  const follow = "capture-packets.follow", stop = "capture-packets.halt";
  const remove = "capture-packets.remove";
  const doc = root.ownerDocument;
  const panel = add(root, "section");
  panel.setAttribute("aria-label", "Live capture");
  Object.assign(panel.style, {display: "grid", gap: "8px", gridTemplateColumns: "minmax(0, 1fr)"});
  const life = new AbortController();
  let revision = 0, version = 1, timer, run, grid, busy = false, blocked = "";
  let rows = [], total = 0;
  let notice = "", destination = "";

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  function line() {
    const node = add(panel, "div");
    node.className = "actions";
    node.style.flexWrap = "wrap";
    return node;
  }

  function button(parent, title, action) {
    const node = add(parent, "button", title);
    node.type = "button";
    node.onclick = action;
    return node;
  }

  function input(parent, name, hint) {
    const node = add(add(parent, "label", name + " "), "input");
    node.placeholder = hint;
    node.autocomplete = "off";
    return node;
  }

  const options = line();
  const adapter = add(add(options, "label", "Interface "), "select");
  adapter.style.maxWidth = "320px";
  const refresh = button(options, "Refresh interfaces", load);
  const filter = input(options, "Capture filter", "Optional, e.g. tcp port 443");
  add(panel, "div", "Combine protocols, numeric hosts, CIDR networks, ports and port ranges " +
    "with and, or, not and parentheses. Try tcp and (port 443 or portrange 8000-8080). " +
    "Each run keeps up to four 2 MiB PCAP files. New frames replace the oldest file when full.");
  const consent = add(panel, "label");
  const ack = add(consent, "input");
  ack.type = "checkbox";
  const warning = add(consent, "span", " I am authorized to record this interface.");
  const controls = line();
  const record = button(controls, "Start capture", () => act(start));
  const halt = button(controls, "Stop capture", () => act(stop));
  const reason = add(controls, "span");
  const status = add(panel, "strong");
  status.setAttribute("role", "status");
  const counts = add(panel, "div");
  const recordings = line();
  const saved = add(add(recordings, "label", "Saved recording "), "select");
  saved.style.maxWidth = "320px";
  const erase = button(recordings, "Remove recording", () => act(remove));
  const capacity = add(recordings, "span");
  const files = line();
  const tools = line();
  const display = input(tools, "Display filter", "frame.len > 100");
  button(tools, "Refresh frames", read);
  const diagnostic = add(tools, "span");
  const frames = add(panel, "div");
  Object.assign(frames.style, {minWidth: "0", height: "clamp(260px, 40vh, 520px)"});

  async function gridEvent(event) {
    if (event.type === "filterByValue" || event.type === "addToFilter") {
      display.value = event.type === "addToFilter" && display.value.trim() ?
        "(" + display.value + ") and " + event.expression : event.expression;
      await read();
    } else if (event.type === "copy") {
      try {
        await navigator.clipboard.writeText(event.text);
      } catch {
        diagnostic.textContent = "Could not copy the selected rows.";
      }
    } else if (event.type === "export") {
      const link = doc.createElement("a");
      link.href = URL.createObjectURL(new Blob([event.text], {type: "text/csv"}));
      link.download = "frames.csv";
      link.click();
      URL.revokeObjectURL(link.href);
    }
  }

  function running() {
    return ["starting", "running", "stopping"].includes(run?.state);
  }

  function ownCount() {
    return run.saved.filter(item => !item.ownerUnknown).length;
  }

  function sync() {
    const active = running();
    adapter.disabled = filter.disabled = ack.disabled = busy || active || !!blocked;
    refresh.disabled = busy;
    const full = run && ownCount() >= run.runLimit;
    const issue = blocked || (full ? "Remove a saved recording to make room." :
      !adapter.value ? "Choose an interface." :
      !ack.checked ? "Acknowledge the recording notice to start." : "");
    record.disabled = busy || active || !!issue;
    halt.disabled = !active || run.state === "stopping";
    reason.textContent = active ? "" : issue;
    saved.disabled = busy || active || !saved.value;
    const selected = run?.saved.find(item => item.runId === saved.value);
    erase.disabled = saved.disabled || !selected || selected.ownerUnknown === true;
    context.requests[list] = {};
    context.requests[follow] = {expression: display.value};
    context.requests[stop] = {runId: active ? run.runId : ""};
    if (!selected || selected.ownerUnknown) delete context.requests[remove];
    else context.requests[remove] = {runId: saved.value};
    context.requests[start] = {interface: adapter.value, notice, destination,
      label: adapter.selectedOptions[0]?.dataset.label || "", filter: filter.value,
      acknowledged: ack.checked && !active && !blocked};
  }

  function showFiles() {
    files.replaceChildren();
    const entry = run.saved.find(item => item.runId === saved.value);
    if (entry) {
      const folder = "captures/live/" + entry.runId;
      add(files, "span", entry.ownerUnknown ?
        "Owner unknown. Cannot open or remove this recording. Check " + folder : "Saved in " + folder);
      for (const file of entry.ownerUnknown ? [] : entry.files) {
        button(files, "Analyze " + file, () => analyze(entry.runId, file));
      }
    }
    sync();
  }
  saved.onchange = showFiles;

  function history() {
    const previous = saved.value;
    saved.replaceChildren();
    for (const item of run.saved) {
      const label = new Date(item.created * 1000).toLocaleString() + " · " + item.runId.slice(0, 8);
      const state = [item.recovered && "Recovered", item.ownerUnknown && "Owner unknown"];
      add(saved, "option", [...state, label].filter(Boolean).join(" · ")).value = item.runId;
    }
    if (run.saved.some(item => item.runId === previous)) saved.value = previous;
    capacity.textContent = ownCount() + " of " + run.runLimit + " recordings";
    showFiles();
  }

  function analyze(runId, file) {
    try {
      sessionStorage.setItem("workspace.localRecording", JSON.stringify({runId, file}));
      location.assign("/work/analyze/packets");
    } catch {
      diagnostic.textContent = "Open this PCAP in Analyze / Packets from the capture folder.";
    }
  }

  async function page(url, request) {
    const order = request.sort[0];
    const sorted = rows.slice();
    if (order) {
      sorted.sort((a, b) => {
        const x = a[order.id], y = b[order.id];
        const delta = typeof x === "number" ? x - y : String(x).localeCompare(String(y));
        return order.direction === "asc" ? delta : -delta;
      });
    }
    return {revision: request.revision, valid: true, page: sorted, matched: rows.length,
      total, nextCursor: null};
  }

  function render(result) {
    if (result?.kind === "captureInterfaces") {
      const previous = adapter.value;
      adapter.replaceChildren();
      for (const item of result.interfaces) {
        const option = add(adapter, "option", item.label + " · " + item.id.slice(0, 8));
        option.value = item.id;
        option.dataset.label = item.label;
      }
      if (result.interfaces.some(item => item.id === previous)) adapter.value = previous;
      blocked = result.reason;
      notice = result.notice;
      destination = result.destination;
      warning.textContent = " I am authorized to record this interface. " + notice;
      sync();
      return;
    }
    if (result?.kind !== "liveCapture") return;
    clearTimeout(timer);
    if (run?.runId !== result.runId) {
      grid?.destroy();
      grid = null;
    }
    run = result;
    if (running()) ack.checked = false;
    sync();
    const idle = run.state === "idle";
    status.textContent = idle ? "No capture running." :
      [run.interface, run.filter || "All frames", run.state, run.message].filter(Boolean).join(" · ");
    counts.textContent = idle ? "" : [run.packets + " packets", run.bytes + " bytes",
      "Kernel drops " + (run.kernelDrops ?? "unknown"), "App drops " + run.appDrops,
      run.expired + " rotated out", run.hidden + " outside the live grid"].join(" · ");
    if (running()) {
      saved.replaceChildren();
      files.replaceChildren();
      recordings.hidden = true;
    } else {
      recordings.hidden = false;
      history();
    }
    diagnostic.textContent = run.diagnostic || "";
    rows = run.rows;
    total = idle ? 0 : run.packets - run.hidden;
    if (!grid) {
      grid = CCGrid.mount(frames, {documentId: context.documentId, table: "live",
        schemaVersion: 1, rowKey: "frame.number", fields: run.fields, revision: 1,
        label: "Recent frames", density: doc.body.dataset.density, post: page, emit: gridEvent});
    } else {
      grid.load({revision: ++version});
    }
    if (running()) timer = setTimeout(read, 1000);
  }

  root.closest("#document").addEventListener("result", event => render(event.detail),
    {signal: life.signal});

  async function read() {
    clearTimeout(timer);
    const current = revision;
    sync();
    const result = await context.invoke(follow, context.requests[follow]);
    if (!result && revision === current && !busy) {
      status.textContent = "Capture state unknown. Refresh frames and check whether recording has stopped.";
      if (running()) timer = setTimeout(read, 2000);
    }
  }

  async function act(id) {
    clearTimeout(timer);
    const current = ++revision;
    busy = true;
    sync();
    const outcome = await context.attempt(id, context.requests[id]);
    if (current !== revision) return;
    busy = false;
    ack.checked = false;
    sync();
    if (outcome.result?.error) {
      status.textContent = outcome.result.error;
    } else if (outcome.state !== "done") {
      status.textContent = outcome.state === "unknown" ?
        "Capture state unknown. Checking recording status." : "Request refused or cancelled.";
      await read();
    } else if (display.value) {
      await read();
    }
  }

  async function load() {
    clearTimeout(timer);
    const current = ++revision;
    ack.checked = false;
    blocked = context.registry.reason(list, context) || context.registry.reason(start, context);
    sync();
    if (blocked) return;
    busy = true;
    sync();
    const result = await context.invoke(list, {});
    if (current !== revision) return;
    busy = false;
    if (!result) blocked = "Cannot list interfaces. Try Refresh interfaces.";
    sync();
    await read();
  }

  adapter.onchange = filter.oninput = () => { ack.checked = false; sync(); };
  ack.onchange = display.oninput = sync;
  display.onkeydown = event => { if (event.key === "Enter") read(); };
  void load();
  return {
    update(next) {
      context = next;
      busy = false;
      void load();
    },
    unmount() {
      ++revision;
      clearTimeout(timer);
      life.abort();
      grid?.destroy();
      for (const id of [list, start, stop, follow, remove]) delete context.requests[id];
      panel.remove();
    }
  };
});
