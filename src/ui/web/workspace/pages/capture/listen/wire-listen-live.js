"use strict";

WorkspaceRoutes.registerExtension("listen", "wire-listen-live", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  let context = initial;
  let run, pending, timer, stream, latest, tuneNote = "";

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
  const identity = add(panel, "div", "", "listen-line");
  const serial = add(add(identity, "label", "Match serial locally "), "input");
  serial.autocomplete = "off";
  const selected = add(identity, "span");
  const hint = add(identity, "span", "", "ws-warning");
  const settings = add(panel, "div", "", "listen-line");
  const gain = add(add(settings, "label", "Receiver gain "), "select");
  const squelch = add(add(settings, "label", "Receiver squelch "), "select");
  for (let i = 0; i <= 9; i++) add(squelch, "option", i ? String(i) : "Off").value = i;
  const gate = add(settings, "button", "Apply squelch · WRITES");
  const volume = add(add(settings, "label", "Output volume "), "input");
  volume.type = "range";
  volume.value = "60";
  const mute = add(add(settings, "label", "Mute "), "input");
  mute.type = "checkbox";
  const output = add(settings, "span");
  const notice = add(panel, "div", "", "listen-line listen-note");
  // The server compares these words with its own; the acknowledgement names the words shown.
  const words = "Check local restrictions before listening, recording or sharing radio audio. " +
    "The decoder saves its output on this computer.";
  const accept = add(add(notice, "label", "I understand. " + words), "input");
  accept.type = "checkbox";
  accept.parentNode.prepend(accept);
  const withdrawn = add(notice, "span", "", "ws-warning");
  withdrawn.id = "listen-notice-withdrawn";
  withdrawn.setAttribute("aria-live", "polite");
  // A disabled Start cannot take focus, so the reason is tied to the checkbox a keyboard user reaches.
  accept.setAttribute("aria-describedby", withdrawn.id);
  let acknowledgedHz, acknowledgedMode;
  accept.oninput = () => {
    acknowledgedHz = frequency.valueAsNumber;
    acknowledgedMode = mode.value;
  };
  const bar = add(panel, "div", "", "listen-line");
  const start = add(bar, "button", "Start receiver · WRITES");
  const tune = add(bar, "button", "Tune · WRITES");
  const stop = add(bar, "button", "Stop receiver");
  const status = add(panel, "p", "Refresh to list RTL-SDR receivers.", "listen-line listen-monitor");
  status.setAttribute("role", "status");
  const audioNote = add(panel, "span", "", "listen-line ws-warning");
  const monitor = add(panel, "div", "", "listen-line listen-monitor");
  const meter = add(monitor, "meter");
  meter.setAttribute("aria-label", "Signal level");
  const levels = add(monitor, "span");
  monitor.hidden = true;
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

  function acknowledgement() {
    return accept.checked ? { notice: words, acknowledgedHz, acknowledgedMode } : null;
  }

  // The recording panels ask here and send what it returns, so the pair is judged in one place.
  function recordable(hz) {
    return !!run && !run.decoder && accept.checked && hz === acknowledgedHz &&
      latest?.mode === acknowledgedMode ? acknowledgement() : null;
  }

  function publish() {
    const requests = context.requests;
    const hz = frequency.valueAsNumber;
    if (accept.checked && (!Object.is(hz, acknowledgedHz) || mode.value !== acknowledgedMode)) {
      accept.checked = false;
      withdrawn.textContent = "Frequency or mode changed. Acknowledge the notice again to start, tune or record.";
    }
    if (accept.checked) {
      withdrawn.textContent = run && !run.decoder && !recordable(latest.freq_hz) ?
        "This acknowledgement is for " + acknowledgedHz + " Hz. Tune there before recording." : "";
    }
    const invalid = frequency.validationMessage || (!Number.isInteger(hz) || !frequency.validity.valid ?
      "Enter a frequency between 24 and 1766 MHz." : "");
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
    const decoder = mode.value === "rtl_433";
    const gated = !decoder && mode.value !== "wfm";
    const threshold = gated ? Number(squelch.value) : 0;
    const custom = !decoder && (gain.value !== "auto" || threshold !== 0);
    start.dataset.command = custom ? "listen.receive" : "listen.start";
    delete requests[custom ? "listen.start" : "listen.receive"];
    const options = custom ? {gain: gain.value, squelch: threshold} : {};
    bind(start, start.dataset.command, { receiver: receiver.value, freq_hz: hz, mode: mode.value,
      ...acknowledgement(), ...options }, active || wait || invalid ||
      (!receiver.value && "Refresh and choose a free receiver.") ||
      (!accept.checked && "Acknowledge the notice first."));
    tune.textContent = run && latest.phase === "recording" && hz !== latest.freq_hz ?
      "Finish WAV and tune · WRITES" : "Tune · WRITES";
    bind(tune, "listen.retune", { runId: run?.runId, freq_hz: hz, ...acknowledgement() },
      wait || invalid || (!run || run.decoder ? "Start audio to tune." : "") ||
      (latest?.phase === "finishing" && "Still finishing. Review Tune again when the file is ready.") ||
      (!accept.checked && "Acknowledge the notice first."));
    bind(stop, "listen.halt", run, run ? "" : "No active receiver.");
    gate.hidden = !run || !gated;
    bind(gate, "listen.gate", {runId: run?.runId, squelch: threshold},
      wait || (gate.hidden && "Start AM or narrow FM first.") ||
      (latest?.squelch === threshold && "This threshold is already active."));
    if (run) requests["listen.follow"] = run;
    else delete requests["listen.follow"];
    receiver.disabled = mode.disabled = serial.disabled = !!run || !!pending;
    accept.disabled = !!pending;
    gain.disabled = receiver.disabled || decoder;
    squelch.disabled = !gated || !!pending;
    squelch.title = gated ? "" : "Squelch applies to AM and narrow FM only.";
    volume.disabled = mute.disabled = decoder;
    frequency.disabled = !!pending || !!run?.decoder;
    host.dispatchEvent(new CustomEvent("listen-controls",
      {detail: {frequency, mode, publish, recordable, target: latest?.decoder ? null : latest}}));
  }

  function adjust() {
    const value = mute.checked ? 0 : Number(volume.value) / 100;
    if (stream) stream.output.gain.value = value;
    output.textContent = mute.checked ? "Muted" : volume.value + "%";
  }

  function beginAudio(cursor = 0) {
    silence();
    monitor.hidden = true;
    audioNote.textContent = "Waiting for audio samples.";
    try {
      const audio = new AudioContext();
      const output = audio.createGain();
      output.connect(audio.destination);
      stream = {audio, output, cursor, at: 0, lost: 0, gaps: 0, closed: 0,
        controller: new AbortController()};
      adjust();
      if (audio.state === "suspended") audio.resume().catch(() => {
        if (stream?.audio === audio) audioNote.textContent = "Browser audio is suspended.";
      });
      play(stream);
    } catch {
      audioNote.textContent = "Web Audio unavailable. Stop the receiver.";
    }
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
      const now = audio.currentTime;
      if (current.at && now > current.at && !current.empty) {
        current.empty = true;
        current.gaps++;
        audioNote.textContent = "Buffer empty · Output gaps " + current.gaps;
      }
      if (view.byteLength) {
        current.empty = false;
        const level = Number(response.headers.get("X-Level"));
        const closed = response.headers.get("X-Gate") === "0";
        if (closed && !current.gated) current.closed++;
        current.gated = closed;
        monitor.hidden = false;
        meter.value = level;
        const label = {nfm: "Relative quiet", am: "AM signal", wfm: "Audio level"}[latest.mode];
        levels.textContent = [label + " " + Math.round(level * 100) + "%",
          latest.mode === "wfm" ? "Gate off" : "Gate " + (closed ? "closed" : "open") +
            " · Squelch " + latest.squelch,
          "Suppressed intervals observed " + current.closed, "Samples dropped " + current.lost,
          latest.mode === "am" && level >= 1 ? "Overload. Reduce gain." : ""].filter(Boolean).join(" · ");
        const buffer = audio.createBuffer(1, view.byteLength / 2, 24000);
        const samples = buffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
        const source = audio.createBufferSource();
        source.buffer = buffer;
        source.connect(current.output);
        const at = current.at > now ? current.at : now + 0.15;
        source.start(at);
        current.at = at + buffer.duration;
        audioNote.textContent = (audio.state === "running" ? "Mono audio buffered" : "Audio suspended") +
          " · Output gaps " + current.gaps;
      }
      const wait = Math.max(90, (current.at - audio.currentTime - 0.2) * 1000);
      current.timer = setTimeout(() => play(current), wait);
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
      if (pending || frequency.dataset.preview) return schedule();
      const target = run;
      const result = await context.invoke("listen.follow", target);
      if (!result && run === target && !life.signal.aborted) {
        status.textContent = "Receiver status unknown. Trying again.";
        schedule();
      }
    }, 1000);
  }

  function showStatus() {
    const hz = latest.freq_hz + " Hz";
    const receiving = latest.audioReady && latest.progress === "Receiving.";
    const progress = receiving ? "Receiving " + hz + "." :
      "Requested " + hz + " · " + latest.progress;
    const finishing = latest.phase === "finishing";
    status.textContent = [latest.label, latest.mode, progress, latest.warning, tuneNote,
      finishing && "Finishing WAV at " + hz + ". Frequency unchanged.",
      latest.file && (latest.record ? "Previous " : "") + latest.file.says,
      latest.released && "Receiver released.",
      !latest.decoder && "Requested gain " + gainText(latest.requestedGain),
      latest.gain != null && "Reported gain " + gainText(latest.gain),
      latest.rows &&
      (latest.records + " records, " + latest.rows.length + " shown, " + latest.dropped + " dropped")]
      .filter(Boolean).join(" · ");
  }

  function heard({ detail: report }) {
    if (report?.receivers) {
      serial.value = "";
      gain.replaceChildren();
      for (const value of report.gains) {
        add(gain, "option", value === "auto" ? "Automatic" : value + " dB").value = value;
      }
      previous.replaceChildren();
      found.clear();
      receiver.replaceChildren();
      for (const row of report.receivers) {
        const option = add(receiver, "option", row.label + (row.busy ? " (in use)" : ""));
        option.value = row.key;
        option.disabled = row.busy || row.ambiguous;
        option.dataset.hint = row.hint;
        option.dataset.serialId = row.serialId;
        if (row.active && row.active.runId !== run?.runId) {
          const kind = row.active.decoder ? "decoder" : "audio";
          const end = add(previous, "button", "Stop " + kind + " on " + row.label);
          found.set(row.active.runId, { target: row.active, end });
          end.onclick = () => context.attempt("listen.halt", row.active);
        }
      }
      receiver.value = report.receivers.find(row => !row.busy && !row.ambiguous)?.key || "";
      showIdentity();
      hint.textContent = report.receivers.filter(row => row.hint)
        .map(row => row.label + " · " + row.hint).join(" ");
      status.textContent = report.reason || (receiver.value ? "Receiver available." :
        "No unambiguous free receiver. Check driver access and other programs.");
    } else if (report?.runId && found.has(report.runId)) {
      const previousRun = found.get(report.runId);
      if (report.stopping || report.finishing) {
        status.textContent = report.progress;
        previousRun.end.disabled = true;
        setTimeout(() => {
          if (!life.signal.aborted && found.get(report.runId) === previousRun) {
            context.invoke("listen.follow", previousRun.target);
          }
        }, 1000);
      } else if (report.halted || report.released) {
        previousRun.end.remove();
        found.delete(report.runId);
        status.textContent = [report.progress, report.file?.says,
          "Refresh receivers to check availability."].filter(Boolean).join(" ");
      }
    } else if (report?.started) {
      tuneNote = "";
      run = { runId: report.runId, decoder: report.decoder };
      latest = { ...report, progress: "Starting", label: selected.textContent };
      state.show([latest]);
      observations.show([]);
      audioNote.textContent = "";
      status.textContent = latest.label + " · Requested " + report.mode + " at " + report.freq_hz + " Hz.";
      if (pending?.cancelled || context.denied || context.connected === false) return halt();
      if (!run.decoder) {
        beginAudio();
        context.invoke("listen.follow", run);
      }
      schedule();
    } else if (run && report?.session === run.runId && (report.rows || report.logs)) {
      if (report.file) {
        latest.file = report.file;
        latest.phase = "idle";
        latest.record = null;
        showStatus();
      } else {
        const active = (report.rows || report.logs).find(row => row.runId === run.runId &&
          ["recording", "finishing"].includes(row.state.toLowerCase()));
        if (!active) return;
        latest.phase = active.state.toLowerCase();
        latest.record = active.record;
        tuneNote = "";
      }
    } else if (report?.runId && report.runId === run?.runId) {
      if (report.rows) observations.show(report.rows);
      if (report.freq_hz && report.freq_hz !== latest.freq_hz && !run.decoder) {
        latest.progress = "Retuning.";
        latest.audioReady = false;
        latest.warning = "";
        latest.gain = null;
        if (stream) beginAudio(stream.cursor);
      }
      if ("tuned" in report) {
        tuneNote = report.reason;
        if (report.state !== "same") {
          latest.phase = report.state === "finishing" ? "finishing" : "idle";
          if (latest.phase === "idle") latest.record = null;
        }
        if (!report.file) report = {...report, file: latest.file};
      } else if (report.audioReady && latest.tuned) {
        tuneNote = "";
        latest.tuned = false;
      }
      const released = !run.decoder && report.released;
      if (released || report.stopping) tuneNote = "";
      latest = { ...latest, ...report, released };
      state.show([latest]);
      showStatus();
      if (released || report.stopping || (run.decoder && ["ended", "failed"].includes(report.progress))) {
        if (!report.stopping && !report.finishing && !report.recording) run = null;
        silence();
        audioNote.textContent = "Audio stopped.";
        monitor.hidden = true;
      }
      schedule();
    } else return;
    publish();
  }

  function gainText(value) {
    return value === "auto" ? "automatic" : value + " dB";
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    pending = {};
    publish();
    const result = await context.attempt(id, request);
    if (life.signal.aborted) return;
    pending = null;
    if (result.state === "unknown" && id === "listen.retune" && run?.runId === request.runId) {
      tuneNote = "Tune outcome unknown. Check receiver and file before trying again.";
      latest.audioReady = false;
      showStatus();
      context.invoke("listen.follow", run);
    } else if (result.state === "unknown") {
      status.textContent = "Receiver state unknown. Check Receivers.";
    } else if (result.state === "refused") {
      status.textContent = result.reason || "Command cancelled.";
    }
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
  start.onclick = () => submit(start.dataset.command);
  gate.onclick = () => submit("listen.gate");
  volume.oninput = mute.oninput = adjust;
  adjust();
  serial.oninput = async () => {
    context.emit("cancelConfirmation");
    const value = serial.value.trim();
    receiver.value = "";
    showIdentity();
    publish();
    hint.textContent = "Choose a receiver or enter its exact serial.";
    if (!value || !crypto.subtle) return;
    const bytes = new TextEncoder().encode("rtlsdr:" + value);
    const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    if (life.signal.aborted || value !== serial.value.trim() || serial.disabled) return;
    const key = "RTL-SDR " + Array.from(hash.slice(0, 8), n => n.toString(16).padStart(2, "0")).join("");
    const option = Array.from(receiver.options).find(item => !item.disabled && item.value === key);
    if (!option) {
      hint.textContent = "No matching free receiver. Check the serial and refresh.";
      return;
    }
    receiver.value = key;
    receiver.dispatchEvent(new Event("change", {bubbles: true}));
  };
  function showIdentity() {
    const choice = receiver.selectedOptions[0];
    selected.textContent = choice ? choice.textContent + " · Serial ID " + choice.dataset.serialId : "";
  }
  receiver.onchange = () => {
    serial.value = "";
    showIdentity();
    hint.textContent = receiver.selectedOptions[0]?.dataset.hint || "";
    publish();
  };
  tune.onclick = () => submit("listen.retune");
  stop.onclick = halt;
  mode.onchange = () => {
    if (mode.value === "rtl_433") frequency.value = "433920000";
    else if (frequency.value === "433920000") frequency.value = "99500000";
    publish();
  };
  panel.oninput = event => {
    if (event.target === volume || event.target === mute || event.target === serial) return;
    context.emit("cancelConfirmation");
    publish();
  };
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
