"use strict";

WorkspaceRoutes.registerExtension("spectrum", "wire-spectrum-live", (root, initial) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const { signal } = life;
  const host = root.closest("#document");
  const { requests } = initial;
  const stopping = new Set();
  let context = initial, inputs, operations = [], timer, pending = false, stopPending = false;
  let grid, page, slot = "A", latest;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  function button(parent, label, action) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.addEventListener("click", action, { signal });
    return node;
  }

  function choose(parent, title) {
    const select = add(add(parent, "label", title), "select");
    select.addEventListener("change", controls, { signal });
    return select;
  }

  function number(title, value, max) {
    const node = add(add(range, "label", title), "input");
    node.type = "number";
    node.value = value;
    node.min = 1;
    node.max = max;
    node.style.width = "13ch";
    node.addEventListener("input", controls, { signal });
    return node;
  }

  function disable(node, reason) {
    node.disabled = Boolean(reason);
    node.title = reason || "";
  }

  function reason(action) {
    return context.connected === false ? "Offline. Reconnect to refresh." :
      context.registry.reason("spectrum." + action, context);
  }

  root.className = "spectrum";
  const bar = add(root, "div", "", "sp-line");
  const find = button(bar, "Find receivers", () => attempt("receivers"));
  const receiver = choose(bar, "Receiver");
  const range = add(root, "div", "", "sp-line");
  const low = number("From (Hz)", 88000000, 6000000000);
  const high = number("To (Hz)", 108000000, 6000000000);
  const width = number("Bin (Hz)", 100000, 5000000);
  const seconds = number("Timeout (s)", 8, 8);
  const start = button(range, "Start sweep · WRITES", async () => {
    const data = requests["spectrum.measure"];
    pending = true;
    stopPending = false;
    controls();
    const current = context;
    const outcome = await attempt("measure", data);
    if (signal.aborted || current !== context) return;
    pending = false;
    stopPending = false;
    if (outcome.state !== "done" && !operations.length) clearTimeout(timer);
    controls();
  });
  const note = add(root, "p");
  const live = add(root, "div", "", "sp-line");
  const refresh = button(live, "Refresh sweeps", follow);
  const jobs = choose(live, "Running sweep");
  const stop = button(live, "Stop sweep", () => halt(jobs.value));
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const latestView = add(root, "section");
  const library = add(root, "div", "", "sp-line");
  const saved = button(library, "Saved sweeps", () => load(0));
  const newer = button(library, "Newer", () => load(Math.max(0, page.cursor - 50)));
  const older = button(library, "Older", () => load(page.cursor + 50));
  const picker = choose(library, "Saved snapshot");
  const openA = button(library, "Open A", () => open("A"));
  const openB = button(library, "Open B", () => open("B"));
  const libraryNote = add(root, "p", "Power is relative to each receiver.");
  const summary = add(root, "div", "", "sp-library");
  const slots = { A: add(summary, "div", "", "sp-slot"), B: add(summary, "div", "", "sp-slot") };
  const peaks = {};
  const delta = add(root, "p");
  const table = add(root, "div");
  requests["spectrum.library"] = { cursor: 0 };
  requests["spectrum.live"] = {};
  requests["spectrum.receivers"] = {};

  function controls() {
    const input = inputs?.find(item => item.key === receiver.value);
    const invalid = [low, high, width, seconds].some(node => !node.value || !node.validity.valid);
    const span = high.valueAsNumber - low.valueAsNumber;
    const blocked = reason("measure") || (pending ? "Waiting for the sweep result." :
      !inputs ? "Find receivers to choose an RTL-SDR or HackRF." :
      !input ? "No RTL-SDR or HackRF found. Check the USB connection and receiver tools." :
      input.busy || operations.some(op => op.receiver === input.key) ?
        "Receiver in use. Find receivers again when it is free." :
      invalid || span <= 0 || span > 40000000 ?
        "Check the frequency limits, bin width and timeout. Maximum span is 40 MHz." : "");
    note.textContent = blocked || "One receive-only sweep saves a snapshot on this computer.";
    disable(find, reason("receivers") || pending && blocked);
    disable(start, blocked);
    for (const node of [receiver, low, high, width, seconds]) node.disabled = pending;
    disable(refresh, reason("live"));
    disable(stop, context.registry.reason("spectrum.halt", context) || (!jobs.value ? "No sweep is running." :
      stopping.has(jobs.value) ? "Stop requested." : ""));
    disable(saved, reason("library"));
    disable(newer, !page?.cursor && "No newer page.");
    disable(older, !page?.more && "No older page.");
    for (const node of [openA, openB]) disable(node, reason("snapshot") ||
      !picker.value && "Choose a saved sweep.");
    if (!blocked) requests["spectrum.measure"] = { receiver: input.key,
      start_hz: low.valueAsNumber, stop_hz: high.valueAsNumber, bin_hz: width.valueAsNumber,
      seconds: seconds.valueAsNumber };
    else delete requests["spectrum.measure"];
    requests["spectrum.halt"] = { job: jobs.value };
    requests["spectrum.snapshot"] = { id: picker.value };
  }

  async function attempt(action, data = requests["spectrum." + action]) {
    const current = context;
    const reply = await current.attempt("spectrum." + action, data);
    if (!signal.aborted && current === context && reply.state !== "done") {
      status.textContent = reply.state === "unknown" ?
        "State unknown. Refresh sweeps and check saved snapshots." :
        doc.getElementById("command-announcement").textContent || "Request cancelled.";
    }
    return reply;
  }

  function schedule(confirmed = false) {
    clearTimeout(timer);
    if (!signal.aborted && (confirmed || pending || operations.length)) timer = setTimeout(follow, 650);
  }

  async function follow() {
    if (doc.querySelector("dialog[open]")) return schedule();
    await attempt("live");
  }

  async function halt(job) {
    if (!job || stopping.has(job)) return;
    stopping.add(job);
    controls();
    const current = context;
    const reply = await attempt("halt", { job });
    if (signal.aborted || current !== context) return;
    if (reply.state !== "done") stopping.delete(job);
    controls();
  }

  function showLive(rows) {
    operations = rows;
    const selected = jobs.value;
    jobs.replaceChildren();
    for (const op of operations) {
      const option = add(jobs, "option", op.receiver + " · " + op.id);
      option.value = op.id;
      option.selected = op.id === selected;
      if (stopPending && op.receiver === receiver.value) {
        stopPending = false;
        halt(op.id);
      }
    }
    for (const id of stopping) if (!operations.some(op => op.id === id)) stopping.delete(id);
    status.textContent = operations.length ? operations.map(op =>
      (stopping.has(op.id) ? "Stopping " : "Measuring on ") + op.receiver).join(" · ") :
      pending ? "Waiting for receiver data." : "No sweep running.";
    controls();
  }

  function load(cursor) {
    return attempt("library", { cursor });
  }

  function open(name) {
    slot = name;
    return attempt("snapshot");
  }

  const time = stamp => stamp == null ? "Time unknown" : new Date(stamp * 1000).toLocaleString();

  function showLibrary(result) {
    page = result;
    picker.replaceChildren();
    for (const row of result.snapshots) {
      add(picker, "option", [time(row.time_utc), row.receiver, row.start_hz + " to " +
        row.stop_hz + " Hz", row.state, row.id].join(" · ")).value = row.id;
    }
    libraryNote.textContent = (picker.value ? "Open two complete sweeps to compare their peaks." :
      "No saved sweeps on this page.") + (result.dropped ? " Unreadable: " + result.dropped : "");
    controls();
  }

  function showBins(result) {
    grid?.destroy();
    table.replaceChildren();
    const rows = [];
    for (const [timestamp, bins] of result.rows) {
      for (const bin of bins) rows.push({ id: rows.length + 1, timestamp, ...bin });
    }
    if (!rows.length) return;
    add(table, "h3", "Relative power · " + result.id);
    const fields = [["id", "#"], ["freq_hz", "Frequency", "Hz"], ["width_hz", "Width", "Hz"],
      ["power_db", "Power", "dB"], ["timestamp", "Unix time", "s"]]
      .map(([id, label, unit]) => ({ id, label, unit, type: "number", cardinality: "one" }));
    grid = CCGrid.mount(table, { documentId: context.documentId, table: "bins",
      label: "Spectrum bins", revision: context.revision, schemaVersion: 1, rowKey: "id",
      fields, emit() {}, async post(url, query) {
        if (query.expression) return { valid: false, revision: query.revision,
          diagnostic: { message: "Use column sorting for saved bins.", start: 0, end: 0 } };
        const order = query.sort?.[0];
        const sorted = order ? rows.slice().sort((a, b) =>
          (a[order.id] - b[order.id]) * (order.direction === "desc" ? -1 : 1)) : rows;
        const start = Number(query.cursor) || 0;
        const page = sorted.slice(start, start + query.limit);
        return { valid: true, revision: query.revision, page, total: rows.length, matched: rows.length,
          nextCursor: start + page.length < rows.length ? String(start + page.length) : null };
      } });
  }

  function chart(panel, result) {
    const canvas = add(panel, "canvas");
    canvas.width = 960;
    canvas.height = 148;
    canvas.style.width = "100%";
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Relative power by frequency in Hz");
    const pen = canvas.getContext("2d");
    pen.fillStyle = getComputedStyle(root).getPropertyValue("--ws-focus");
    const scale = canvas.width / (result.stop_hz - result.start_hz);
    let floor = result.peaks[0].power_db - 1;
    for (const [, bins] of result.rows) {
      for (const bin of bins) floor = Math.min(floor, bin.power_db - 1);
    }
    const db = canvas.height / (result.peaks[0].power_db - floor);
    for (const [, bins] of result.rows) {
      for (const bin of bins) {
        const x = (bin.freq_hz - bin.width_hz / 2 - result.start_hz) * scale;
        const h = (bin.power_db - floor) * db;
        pen.fillRect(x, canvas.height - h, Math.max(1, scale * bin.width_hz - 1), h);
      }
    }
    const axis = add(panel, "div", "", "sp-axis ws-data");
    add(axis, "span", result.start_hz + " Hz");
    add(axis, "span", floor.toFixed(1) + " to " + result.peaks[0].power_db.toFixed(1) + " dB");
    add(axis, "span", result.stop_hz + " Hz");
  }

  function showSnapshot(result) {
    const measured = result.measured;
    const panel = measured ? latestView : slots[slot];
    const sweep = CCSpectrum.readSweep({ ...result, receiver_id: result.receiver });
    const peak = sweep?.peaks[0];
    panel.replaceChildren();
    add(panel, "h3", [measured ? "Latest" : slot, result.receiver, time(result.rows[0]?.[0]),
      result.start_hz + " to " + result.stop_hz + " Hz", result.id].join(" · "));
    if (result.state !== "ended") add(panel, "p", "Incomplete sweep. " + result.state, "ws-warning");
    if (result.empty_reason) add(panel, "p", result.empty_reason, "ws-warning");
    else if (!peak) add(panel, "p", "No verified peak in this snapshot.", "ws-warning");
    if (peak) {
      add(panel, "p", "Peak " + peak.freq_hz + " Hz · " + peak.power_db + " dB");
      chart(panel, result);
    }
    if (measured) {
      clearTimeout(timer);
      latest = result.id;
      showLive(operations.filter(op => op.id !== latest));
      if (operations.length) schedule();
      status.textContent = result.state === "ended" && peak ? "Sweep complete. Snapshot saved." :
        "Snapshot saved. Check its status before comparing.";
    } else {
      peaks[slot] = result.state === "ended" && peak;
      const { A, B } = peaks;
      delta.textContent = A && B ? "B minus A · " + (B.freq_hz - A.freq_hz) + " Hz · " +
        (B.power_db - A.power_db).toFixed(1) + " dB relative to each receiver." : "";
      slot = "A";
    }
    showBins(result);
  }

  host.addEventListener("result", ({ detail }) => {
    if (detail.kind === "sweepInputs") {
      inputs = detail.receivers;
      receiver.replaceChildren();
      for (const input of inputs) add(receiver, "option", input.key +
        (input.index == null ? "" : " #" + input.index) + (input.busy ? " · In use" : "")).value = input.key;
      controls();
    }
    if (detail.kind === "sweepLive") {
      showLive(detail.operations.filter(op => op.id !== latest));
      schedule();
    }
    if (detail.kind === "sweepStop") status.textContent = "Stop requested. Waiting for the receiver.";
    if (detail.kind === "sweepLibrary") showLibrary(detail);
    if (detail.kind === "sweepSnapshot") showSnapshot(detail);
  }, { signal });

  // A READ during the review would invalidate it. Radio returns bins only after releasing USB.
  doc.addEventListener("close", event => {
    if (event.target.returnValue === "confirm" &&
        event.target.querySelector("h2")?.textContent === "Start sweep") schedule(true);
  }, { capture: true, signal });
  doc.addEventListener("stopRequested", () => {
    stopPending = pending;
    for (const op of operations) halt(op.id);
    if (pending && !operations.length) schedule();
  }, { signal });

  controls();
  if (!reason("live")) follow();
  return {
    update(next) {
      context = next;
      clearTimeout(timer);
      grid?.destroy();
      table.replaceChildren();
      for (const panel of [latestView, slots.A, slots.B, delta, picker]) panel.replaceChildren();
      peaks.A = peaks.B = page = null;
      inputs = null;
      receiver.replaceChildren();
      pending = stopPending = false;
      showLive([]);
    },
    unmount() {
      life.abort();
      clearTimeout(timer);
      grid?.destroy();
    },
  };
});
