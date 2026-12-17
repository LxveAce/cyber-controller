"use strict";

WorkspaceRoutes.registerExtension("listen", "wire-listen-live", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  let context = initial;
  let run, pending, timer, stream, latest;

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "Live listening");
  const controls = add(panel, "div", "", "listen-line listen-bar");
  const refresh = add(controls, "button", "Refresh receivers");
  const receiver = add(add(controls, "label", "Receiver "), "select");
  const mode = add(add(controls, "label", "Mode "), "select");
  for (const [value, label] of [["wfm", "Wide FM"], ["nfm", "Narrow FM"], ["am", "AM"],
    ["rtl_433", "Sensor decoder (rtl_433)"]]) add(mode, "option", label).value = value;
  const frequency = add(add(controls, "label", "Frequency (Hz) "), "input");
  frequency.type = "number";
  frequency.min = "24000000";
  frequency.max = "1766000000";
  frequency.value = "99500000";
  const notice = add(panel, "div", "", "listen-line listen-note");
  const accept = add(add(notice, "label", "I understand. Check local restrictions before listening, " +
    "recording or sharing radio audio. The decoder saves its output on this computer."), "input");
  accept.type = "checkbox";
  accept.parentNode.prepend(accept);
  const bar = add(panel, "div", "", "listen-line");
  const start = add(bar, "button", "Start receiver · WRITES");
  const tune = add(bar, "button", "Tune · WRITES");
  const stop = add(bar, "button", "Stop receiver");
  const status = add(panel, "p", "Refresh to list RTL-SDR receivers.", "listen-line listen-monitor");
  status.setAttribute("role", "status");
  const audioNote = add(panel, "span", "", "listen-line ws-warning");
  const previous = add(panel, "div", "", "listen-line");
  const found = new Map();
  function results(label, columns) {
    const table = add(panel, "div", "", "listen-table");
    table.hidden = true;
    let rows = [];
    const fields = columns.map(([id, label, type = "number"]) => ({
      id, label, type, cardinality: "one", unit: null, nullable: id !== columns[0][0],
      pinned: id === columns[0][0]
    }));
    const grid = CCGrid.mount(table, { documentId: initial.documentId, revision: initial.revision,
      schemaVersion: 1, table: "listen." + columns[0][0], label, rowKey: columns[0][0],
      fields, emit() {}, async post(url, request) {
        const order = request.sort[0];
        const page = [...rows];
        if (order) page.sort((a, b) => {
          const x = a[order.id], y = b[order.id];
          const delta = typeof x === "number" && typeof y === "number" ? x - y :
            String(x).localeCompare(String(y), undefined, { numeric: true });
          return delta * (order.direction === "desc" ? -1 : 1);
        });
        return { valid: true, revision: request.revision, page, matched: page.length,
          total: page.length, nextCursor: null };
      } });
    return {
      show(next) {
        table.hidden = !next.length;
        rows = next;
        grid.load();
      },
      destroy: () => grid.destroy()
    };
  }

  const state = results("Receiver state", [["runId", "Run", "string"], ["mode", "Mode", "string"],
    ["freq_hz", "Frequency (Hz)"], ["progress", "Status", "string"], ["gain", "Gain (dB)"],
    ["dropped", "Dropped"]]);
  const observations = results("Latest 100 observations", [
    ["seq", "#"], ["model", "Sensor", "string"], ["readings", "Weather readings", "string"],
    ["time_utc", "UTC (epoch s)"], ["frequency_hz", "Frequency (Hz)"], ["rssi_db", "RSSI (dB)"],
    ["snr_db", "SNR (dB)"]]);

  function publish() {
    const requests = context.requests;
    const hz = frequency.valueAsNumber;
    const invalid = !Number.isInteger(hz) || !frequency.validity.valid ?
      "Enter a frequency between 24 and 1766 MHz." : "";
    const wait = pending ? "Waiting for the receiver command." : "";
    const active = run ? "Stop this run first." : "";
    function bind(button, id, data, reason) {
      button.title = context.registry.reason(id, context) ||
        (context.connected === false && button !== stop ? "Reconnect to use the receiver." : reason) || "";
      button.disabled = !!button.title;
      if (button.disabled) delete requests[id];
      else requests[id] = data;
    }
    bind(refresh, "listen.discover", {}, active || wait);
    bind(start, "listen.start", { receiver: receiver.value, freq_hz: hz, mode: mode.value,
      acknowledged: accept.checked }, active || wait || invalid ||
      (!receiver.value && "Refresh and choose a free receiver.") ||
      (!accept.checked && "Acknowledge the notice first."));
    bind(tune, "listen.retune", { runId: run?.runId, freq_hz: hz }, wait || invalid ||
      (!run || run.decoder ? "Start audio to tune." : ""));
    bind(stop, "listen.halt", run, run ? "" : "No active receiver.");
    if (run) requests["listen.follow"] = run;
    else delete requests["listen.follow"];
    receiver.disabled = mode.disabled = accept.disabled = !!run || !!pending;
    frequency.disabled = !!pending || !!run?.decoder;
  }

  function silence() {
    if (!stream) return;
    stream.controller.abort();
    clearTimeout(stream.timer);
    stream.audio.close();
    stream = null;
  }

  async function play(current) {
    const { audio, controller } = current;
    try {
      const path = "/api/sdr/listen/" + encodeURIComponent(run.runId) + "/pcm?cursor=";
      const response = await fetch(path + current.cursor, { cache: "no-store",
        credentials: "same-origin", signal: controller.signal });
      if (!response.ok) throw new Error();
      const next = Number(response.headers.get("X-Next-Cursor"));
      const view = new DataView(await response.arrayBuffer());
      if (stream !== current) return;
      const lost = CCListen.gap(current.cursor, next, view.byteLength);
      if (lost == null) throw new Error();
      current.cursor = next;
      current.lost += lost;
      if (current.lost) audioNote.textContent = current.lost + " audio samples missed.";
      if (view.byteLength) {
        const buffer = audio.createBuffer(1, view.byteLength / 2, 24000);
        const samples = buffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.connect(audio.destination);
        const at = Math.max(audio.currentTime + 0.05, current.at);
        source.start(at);
        current.at = at + buffer.duration;
      }
      current.timer = setTimeout(() => play(current), 90);
    } catch {
      if (stream !== current) return;
      silence();
      audioNote.textContent = "Audio interrupted. Check receiver status or stop the run.";
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (!run || life.signal.aborted || context.denied || context.connected === false) return;
    timer = setTimeout(async () => {
      if (pending || doc.querySelector("dialog[open]")) return schedule();
      const target = run;
      const result = await context.invoke("listen.follow", target);
      if (!result && run === target && !life.signal.aborted) {
        status.textContent = "Receiver status unknown. Trying again.";
        schedule();
      }
    }, 1000);
  }

  function heard({ detail: report }) {
    if (report?.receivers) {
      previous.replaceChildren();
      found.clear();
      receiver.replaceChildren();
      for (const row of report.receivers) {
        const option = add(receiver, "option", row.label + (row.busy ? " (in use)" : ""));
        option.value = row.key;
        option.disabled = row.busy;
        if (row.active && row.active.runId !== run?.runId) {
          const kind = row.active.decoder ? "decoder" : "audio";
          const end = add(previous, "button", "Stop " + kind + " on " + row.label);
          found.set(row.active.runId, { target: row.active, end });
          end.onclick = () => context.attempt("listen.halt", row.active);
        }
      }
      receiver.value = report.receivers.find(row => !row.busy)?.key || "";
      status.textContent = report.reason || (receiver.value ? "Receiver available." :
        "All RTL-SDR receivers are in use.");
    } else if (report?.halted && found.has(report.runId)) {
      found.get(report.runId).end.remove();
      found.delete(report.runId);
      status.textContent = report.progress + " Refresh receivers to check availability.";
    } else if (report?.started) {
      run = { runId: report.runId, decoder: report.decoder };
      latest = { ...report, progress: "Starting" };
      state.show([latest]);
      observations.show([]);
      audioNote.textContent = "";
      status.textContent = "Starting " + report.mode + " at " + report.freq_hz + " Hz.";
      if (pending?.cancelled || context.denied || context.connected === false) return halt();
      if (!run.decoder) {
        try {
          const audio = new AudioContext();
          stream = { audio, cursor: 0, at: 0, lost: 0, controller: new AbortController() };
          if (audio.state === "suspended") audio.resume().catch(() => {
            if (stream?.audio === audio) audioNote.textContent = "Browser audio is suspended.";
          });
          play(stream);
        } catch {
          audioNote.textContent = "Web Audio unavailable. Stop the receiver.";
        }
      }
      schedule();
    } else if (report?.runId && report.runId === run?.runId) {
      if (report.rows) observations.show(report.rows);
      latest = { ...latest, ...report };
      state.show([latest]);
      status.textContent = [report.mode, report.freq_hz && report.freq_hz + " Hz",
        report.progress, report.warning, report.rows &&
        (report.records + " records, " + report.rows.length + " shown, " + report.dropped + " dropped")]
        .filter(Boolean).join(" · ");
      if (["Stopped.", "ended", "failed"].includes(report.progress)) {
        run = null;
        silence();
      }
      schedule();
    } else return;
    publish();
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    pending = {};
    publish();
    const result = await context.attempt(id, request);
    if (life.signal.aborted) return;
    pending = null;
    if (result.state === "unknown") status.textContent = "Receiver state unknown. Check Receivers.";
    if (result.state === "refused") status.textContent =
      doc.getElementById("command-announcement").textContent || "Command cancelled.";
    publish();
  }

  async function halt() {
    if (pending) pending.cancelled = true;
    if (!run) return;
    silence();
    const result = await context.attempt("listen.halt", run);
    if (!life.signal.aborted && result.state !== "done") {
      status.textContent = "Stop not confirmed. Check Receivers.";
    }
  }

  refresh.onclick = () => submit("listen.discover");
  start.onclick = () => submit("listen.start");
  tune.onclick = () => submit("listen.retune");
  stop.onclick = halt;
  mode.onchange = () => {
    frequency.value = mode.value === "rtl_433" ? "433920000" : "99500000";
    publish();
  };
  panel.oninput = publish;
  host.addEventListener("result", heard, { signal: life.signal });
  doc.addEventListener("stopRequested", () => {
    halt();
    for (const { target } of found.values()) context.attempt("listen.halt", target);
  }, { signal: life.signal });
  publish();
  if (refresh.disabled) status.textContent = refresh.title;
  else {
    status.textContent = "Checking receivers…";
    submit("listen.discover");
  }
  return {
    update(next) {
      context = next;
      if (next.denied || next.connected === false) {
        silence();
        found.clear();
        previous.replaceChildren();
        status.textContent = "Receiver status unknown. Reconnect to check.";
        state.show([]);
        observations.show([]);
      }
      schedule();
      publish();
    },
    unmount() {
      life.abort();
      clearTimeout(timer);
      silence();
      state.destroy();
      observations.destroy();
      for (const key of Object.keys(context.requests)) {
        if (key.startsWith("listen.")) delete context.requests[key];
      }
      root.replaceChildren();
    }
  };
});
