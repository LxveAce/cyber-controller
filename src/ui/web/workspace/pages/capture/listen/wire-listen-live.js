"use strict";

WorkspaceRoutes.registerExtension("listen", "wire-listen-live", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  let context = initial;
  let run, pending, timer, stream, latest, tuneNote = "", refusal = "";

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
  const leaving = add(panel, "div", "", "listen-line");
  const keep = add(add(leaving, "label", "Keep running when I leave "), "input");
  keep.type = "checkbox";
  keep.parentNode.prepend(keep);
  const explanation = add(leaving, "span");
  const age = add(panel, "p", "", "ws-warning");
  const readiness = add(panel, "p", "", "listen-line");
  const devices = new Map();
  const stopped = new Set();
  const checked = new Set();
  const listening = {signal: life.signal};
  const reasons = {
    active: "Stop this run first.",
    stopping: "The last run still holds this receiver.",
    held: "Tool exit unconfirmed. Receiver still held.",
    occupied: "A different job has this receiver.",
    unknown: "Receiver status unavailable. Refresh to check."
  };
  let targets = [], sequence = 0, complete = true, chosen = false, check, blocked = "";
  let beforeTake, starting, recording, lastGood, ready = "";

  function updateKeep() {
    leaving.hidden = !run || run.decoder;
    if (leaving.hidden) return;
    const take = recording || latest.phase === "recording";
    if (take && beforeTake === undefined) {
      beforeTake = keep.checked;
      keep.checked = true;
    } else if (!take && beforeTake !== undefined) {
      keep.checked = beforeTake;
      beforeTake = undefined;
    }
    explanation.textContent = keep.checked ?
      (take ? "Recording goes on at " + latest.freq_hz + " Hz until you finish it, stop the receiver " +
        "or it reaches 64 MiB, about 23 minutes of heard audio. " : "") +
        "The receiver stays in use until you stop it." :
      "Leaving or reloading this page stops the receiver" +
        (take ? " and ends this recording. Its WAV is finished." : ".");
  }
  keep.onchange = updateKeep;

  function staleTimer() {
    clearTimeout(timer);
    if (doc.hidden || life.signal.aborted || !(starting || run || latest || found.size)) return;
    lastGood ??= Date.now();
    timer = setTimeout(() => {
      age.textContent = "No status since " + new Date(lastGood).toLocaleTimeString() +
        ". The receiver may still be running.";
      complete = false;
      publish();
    }, Math.max(0, lastGood + 5000 - Date.now()));
  }
  doc.addEventListener("visibilitychange", staleTimer, listening);

  function activeFor(key) {
    return targets.find(row => row.receiver === key && row.release !== "released" &&
      row.release !== "occupied") || targets.find(row => row.receiver === key);
  }

  function unavailable() {
    const device = devices.get(receiver.value);
    const conflict = targets.find(row => row.receiver === receiver.value && row.release !== "released");
    return (run && reasons[latest?.release || "active"]) || reasons[conflict?.release] ||
      blocked || (!complete && reasons.unknown) || (device?.busy && reasons.active) ||
      (device?.ambiguous && device.hint) || "";
  }

  function acknowledgement() {
    return accept.checked ? { notice: words, acknowledgedHz, acknowledgedMode } : null;
  }

  // The recording panels ask here and send what it returns, so the pair is judged in one place.
  function recordable(hz) {
    return complete && latest?.release === "active" && !latest.decoder && !frequency.dataset.preview && accept.checked && hz === acknowledgedHz &&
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
    const active = unavailable();
    updateKeep();
    readiness.textContent = active || ready;
    function bind(button, id, data, reason) {
      button.title = context.registry.reason(id, context) ||
        (context.connected === false && button !== stop ? "Reconnect to use the receiver." : reason) || "";
      button.disabled = !!button.title;
      if (button.disabled) delete requests[id];
      else requests[id] = data;
    }
    bind(refresh, "listen.discover", {}, run && reasons.active || wait);
    const decoder = mode.value === "rtl_433";
    const gated = !decoder && mode.value !== "wfm";
    const threshold = gated ? Number(squelch.value) : 0;
    const custom = !decoder && (gain.value !== "auto" || threshold !== 0);
    start.dataset.startCommand = start.dataset.command = custom ? "listen.receive" : "listen.start";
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
    const exact = run || found.get(latest?.runId)?.target ||
      devices.get(receiver.value)?.active;
    bind(stop, "listen.halt", exact, exact ? "" : "No active receiver.");
    gate.hidden = !run || !gated;
    bind(gate, "listen.gate", {runId: run?.runId, squelch: threshold},
      wait || (gate.hidden && "Start AM or narrow FM first.") ||
      (latest?.squelch === threshold && "This threshold is already active."));
    if (exact) requests["listen.follow"] = exact;
    else delete requests["listen.follow"];
    receiver.disabled = mode.disabled = serial.disabled = !!run || !!pending;
    accept.disabled = !!pending;
    gain.disabled = receiver.disabled || decoder;
    squelch.disabled = !gated || !!pending;
    squelch.title = gated ? "" : "Squelch applies to AM and narrow FM only.";
    volume.disabled = mute.disabled = decoder;
    frequency.disabled = !!pending || !!run?.decoder;
    host.dispatchEvent(new CustomEvent("listen-controls",
      {detail: {frequency, mode, publish, recordable, target: context.denied || latest?.decoder ? null : latest || null}}));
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

  function showStatus() {
    const hz = latest.freq_hz + " Hz";
    const progress = latest.audioReady ? "Receiving " + hz + "." :
      "Requested " + hz + " · " + latest.progress;
    status.textContent = [latest.label || latest.receiver, latest.mode, progress, latest.warning, tuneNote, refusal,
      latest.phase === "finishing" && "Finishing WAV at " + hz + ". Frequency unchanged.",
      latest.record && (latest.phase === "finishing" ? "Finishing " : "Recording ") +
        latest.record + ". Dropped blocks " + (latest.dropped ?? 0),
      latest.record && latest.acceptedFrames != null && latest.acceptedFrames + " frames accepted",
      latest.file && (latest.record ? "Previous " : "") + latest.file.says,
      latest.release === "released" && "Receiver released.",
      latest.requestedGain != null && "Requested gain " + gainText(latest.requestedGain),
      latest.gain && latest.gain !== "Unknown" && "Reported gain " + gainText(latest.gain)]
      .filter(Boolean).join(" · ");
  }

  function remember(target) {
    const {runId, decoder, receiver: key} = target;
    if (run?.runId === runId) return;
    const label = "Stop " + (decoder ? "decoder" : "audio") + " on " + (devices.get(key)?.label || key);
    if (found.has(runId)) {
      found.get(runId).end.textContent = label;
      return;
    }
    const end = add(previous, "button", label);
    const request = {runId, decoder};
    found.set(runId, {target: request, end});
    end.onclick = () => halt(request);
  }

  function inventory(report) {
    const prior = receiver.value;
    const savedGain = gain.value;
    devices.clear();
    receiver.replaceChildren();
    gain.replaceChildren();
    for (const value of report.gains) {
      add(gain, "option", value === "auto" ? "Automatic" : value + " dB").value = value;
    }
    if (report.gains.includes(savedGain)) gain.value = savedGain;
    for (const row of report.receivers) {
      devices.set(row.key, row);
      const option = add(receiver, "option", row.label + (row.busy ? " (in use)" : ""));
      option.value = row.key;
      option.disabled = row.ambiguous;
      option.dataset.hint = row.hint;
      option.dataset.serialId = row.serialId;
      if (row.active) remember({...row.active, receiver: row.key});
    }
    const first = report.receivers.find(row => row.active) ||
      devices.get(targets.find(row => row.phase === "finishing")?.receiver) ||
      report.receivers.find(row => !row.busy && !row.ambiguous);
    receiver.value = prior || first?.key || "";
    const current = devices.get(receiver.value);
    if (current?.active && !latest) {
      latest = {...current.active, receiver: current.key, release: "active"};
    }
    staleTimer();
    showIdentity();
    hint.textContent = report.receivers.filter(row => row.hint)
      .map(row => row.label + " · " + row.hint).join(" ");
    blocked = prior && !devices.has(prior) ? "Receiver missing. Refresh or choose another receiver." : "";
    if (!run && !prior) {
      status.textContent = report.reason || (receiver.value ? "Receiver available." :
        "No unambiguous free receiver. Check driver access and other programs.");
    }
    reconcile();
  }

  function invalidate() {
    if (check) {
      check.cancelled = true;
      blocked = "Refresh receivers to check availability.";
    }
    accept.checked = false;
  }

  async function checkFree(target) {
    const key = target.receiver;
    if (checked.has(target.runId) || !key || key !== receiver.value) return;
    checked.add(target.runId);
    invalidate();
    if (context.denied || !context.connected || !complete || stopped.has(target.runId)) {
      blocked = "Refresh receivers to check availability.";
      return;
    }
    const ticket = check = {};
    blocked = "Checking the same receiver…";
    publish();
    const answer = await context.attempt("listen.discover", {});
    if (check !== ticket || life.signal.aborted) return;
    check = null;
    if (ticket.cancelled || receiver.value !== key || latest?.runId !== target.runId ||
        latest.release !== "released") return;
    const rows = answer.result?.receivers?.filter(row => row.key === key);
    const row = rows?.[0];
    if (!row || rows.length !== 1 || row.ambiguous || row.busy) {
      blocked = answer.reason || (!row ? "Receiver missing. Refresh or choose another receiver." :
        row.busy ? reasons.occupied : "Ambiguous receiver. Refresh receivers.");
    } else {
      devices.set(key, row);
      receiver.selectedOptions[0].textContent = row.label;
      showIdentity();
      blocked = "";
      accept.checked = false;
      ready = "Receiver free. Check settings and acknowledge to start.";
    }
    publish();
  }

  function actual(next) {
    const same = next.runId === latest?.runId;
    const old = same && latest.release;
    if (next.release === "active" && old !== "active" && !run) {
      invalidate();
      ready = "";
    }
    if (same && next.release === "active" && next.freq_hz !== latest.freq_hz && stream) beginAudio(stream.cursor);
    latest = same ? {...latest, ...next} : next;
    if (latest.audioReady && latest.tuned) {
      latest.tuned = false;
      tuneNote = "";
    }
    if (next.release !== "active") {
      if (next.release !== old) {
        invalidate();
        ready = "";
      }
      tuneNote = "";
      silence();
      monitor.hidden = true;
      audioNote.textContent = "";
    }
    if (next.phase === "recording" || next.phase === "finishing") recording = false;
    if (next.release === "released" || next.release === "occupied") {
      const device = devices.get(next.receiver);
      if (device?.active?.runId === next.runId) device.active = null;
      found.get(next.runId)?.end.remove();
      found.delete(next.runId);
      if (run?.runId === next.runId) run = null;
      if (old && old !== "released" && next.release === "released") {
        targets = targets.map(item => item.runId === next.runId ? latest : item);
        checkFree(latest);
      }
    }
    showStatus();
  }

  function reconcile() {
    for (const row of targets) {
      if (row.release === "released" || row.release === "occupied") {
        found.get(row.runId)?.end.remove();
        found.delete(row.runId);
      } else remember(row);
    }
    const key = receiver.value;
    const current = run ? targets.find(row => row.runId === run.runId) : activeFor(key);
    if (current && current.receiver === key) actual(current);
    else if (sequence && latest && latest.receiver === key && latest.release !== "released") {
      if (latest.release !== "unknown") invalidate();
      latest.release = "unknown";
      complete = false;
    }
    publish();
  }

  doc.addEventListener("listen-state", ({detail}) => {
    if (detail.sequence <= sequence || context.denied || context.connected === false) return;
    sequence = detail.sequence;
    lastGood = Date.now();
    age.textContent = "";
    complete = detail.complete;
    targets = detail.targets;
    if (!chosen && !run && !latest) {
      const busy = targets.find(row => devices.has(row.receiver) &&
        (row.phase === "finishing" || ["active", "stopping", "held"].includes(row.release)));
      if (busy) {
        receiver.value = busy.receiver;
        showIdentity();
      }
    }
    reconcile();
    staleTimer();
  }, listening);

  function heard({detail: report}) {
    if (report?.receivers) {
      if (!check) inventory(report);
      return;
    }
    if (report?.started) {
      const cancelled = starting?.cancelled || pending?.cancelled;
      starting = null;
      if (cancelled && stopped.has(report.runId)) return;
      chosen = true;
      keep.checked = false;
      recording = beforeTake = undefined;
      refusal = tuneNote = blocked = ready = "";
      run = {runId: report.runId, decoder: report.decoder};
      found.get(run.runId)?.end.remove();
      found.delete(run.runId);
      latest = {...report, release: "active", phase: "idle", progress: "Starting", label: selected.textContent};
      showStatus();
      staleTimer();
      if (cancelled || context.denied || context.connected === false) return halt(run);
      if (!run.decoder) beginAudio();
    } else if (report?.session && report.session === latest?.runId && (report.logs || report.rows)) {
      const row = (report.logs || report.rows).find(item => item.runId === report.session &&
        ["recording", "finishing"].includes(item.state.toLowerCase()));
      if (row && (recording || ("file" in report && row.record === latest.record))) {
        latest.phase = row.state.toLowerCase();
        latest.kind = report.logs ? "logged" : latest.kind || "session";
        latest.record = row.record;
        latest.dropped = row.dropped;
        latest.acceptedFrames = null;
        recording = false;
        tuneNote = "";
      } else if (report.file && report.file.record === latest.record) {
        latest.file = report.file;
        latest.phase = "idle";
        latest.record = latest.kind = null;
      } else return;
      showStatus();
    } else if (report?.runId && found.has(report.runId) && !latest &&
        devices.get(receiver.value)?.active?.runId === report.runId) {
      latest = {...report, receiver: receiver.value, release: "active"};
      actual(report);
    } else if (report?.runId && report.runId === latest?.runId) {
      const next = {...latest, ...report};
      if ("tuned" in report) {
        tuneNote = report.reason;
        if (report.state !== "same") {
          next.phase = report.state === "finishing" ? "finishing" : "idle";
          if (next.phase === "idle") next.record = next.kind = null;
        }
        next.file ||= latest.file;
        if (report.tuned) {
          next.progress = "Retuning.";
          next.audioReady = false;
          next.warning = "";
          next.gain = null;
        }
      }
      actual(next);
    } else return;
    publish();
  }

  function gainText(value) {
    if (value === "auto" || value === "Automatic") return "automatic";
    return typeof value === "number" ? value + " dB" : value;
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    refusal = "";
    pending = {};
    publish();
    const result = await context.attempt(id, request);
    if (life.signal.aborted) return;
    pending = null;
    if (result.state === "unknown" && starts(id)) return publish();
    if (result.state === "unknown" && id === "listen.retune" && run?.runId === request.runId) {
      tuneNote = "Tune outcome unknown. Check receiver and file before trying again.";
      latest.audioReady = false;
      showStatus();
      context.invoke("listen.follow", run);
    } else if (result.state === "unknown") {
      status.textContent = "Receiver state unknown. Check Receivers.";
    } else if (result.state === "refused") {
      refusal = result.reason || "Command cancelled.";
      if (latest) showStatus();
      else status.textContent = refusal;
    }
    publish();
  }

  const stopping = new Set();
  async function halt(target) {
    if (!target || stopping.has(target.runId)) return;
    if (target.runId === run?.runId) {
      if (pending) pending.cancelled = true;
      silence();
    }
    refusal = "";
    stopping.add(target.runId);
    const result = await context.attempt("listen.halt", target);
    stopping.delete(target.runId);
    if (!life.signal.aborted && result.state !== "done") {
      refusal = result.reason || "Stop not confirmed. A recording may still be running.";
      if (latest) showStatus();
      else status.textContent = refusal;
    }
  }

  refresh.onclick = () => submit("listen.discover");
  start.onclick = () => submit(start.dataset.command);
  gate.onclick = () => submit("listen.gate");
  volume.oninput = mute.oninput = adjust;
  adjust();
  serial.oninput = async () => {
    context.emit("cancelConfirmation");
    invalidate();
    chosen = true;
    latest = null;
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
    invalidate();
    chosen = true;
    refusal = blocked = ready = "";
    latest = activeFor(receiver.value);
    if (latest) showStatus();
    else status.textContent = "Receiver available.";
    serial.value = "";
    showIdentity();
    hint.textContent = receiver.selectedOptions[0]?.dataset.hint || "";
    publish();
  };
  tune.onclick = () => submit("listen.retune");
  stop.onclick = () => halt(context.requests["listen.halt"]);
  mode.onchange = () => {
    if (mode.value === "rtl_433") frequency.value = "433920000";
    else if (frequency.value === "433920000") frequency.value = "99500000";
    publish();
  };
  panel.oninput = event => {
    if (event.target === keep || event.target === volume || event.target === mute || event.target === serial) return;
    context.emit("cancelConfirmation");
    publish();
  };
  host.addEventListener("result", heard, listening);
  const starts = id => id === "listen.start" || id === "listen.receive";
  const records = id => id === "listen.beginAudio" || id === "listen.logAudio";
  host.addEventListener("workspaceCommandSent", ({detail: id}) => {
    if (starts(id)) {
      starting = {};
      staleTimer();
    }
    if (run && records(id)) {
      recording = true;
      updateKeep();
    }
  }, listening);
  host.addEventListener("workspaceCommandRefused", ({detail: id}) => {
    if (starts(id)) starting = null;
    if (records(id)) {
      recording = false;
      updateKeep();
    }
  }, listening);
  host.addEventListener("workspaceCommandUnknown", ({detail: id}) => {
    if (starts(id)) {
      blocked = "Start outcome unknown. Check running receivers.";
      status.textContent = blocked;
      publish();
    }
    if (records(id)) {
      recording = false;
      complete = false;
    }
  }, listening);
  doc.addEventListener("stopRequested", () => {
    invalidate();
    if (pending) pending.cancelled = true;
    if (starting) starting.cancelled = true;
    silence();
    for (const target of [run, ...Array.from(found.values(), item => item.target)]) {
      if (!target) continue;
      stopped.add(target.runId);
      halt(target);
    }
    publish();
  }, listening);
  publish();
  if (refresh.disabled) status.textContent = refresh.title;
  else {
    status.textContent = "Checking receivers…";
    submit("listen.discover");
  }
  return {
    update(next) {
      context = next;
      invalidate();
      if (next.denied || next.connected === false) {
        if (starting) starting.cancelled = true;
        silence();
        complete = false;
        status.textContent = "Receiver status unknown. Reconnect to check.";
      }
      publish();
    },
    unmount() {
      life.abort();
      clearTimeout(timer);
      silence();
      if (run && !run.decoder && !keep.checked && !stopping.has(run.runId) && !stopped.has(run.runId)) {
        const leaving = run;
        context.stopOnLeave("listen.halt", leaving, result =>
          result?.runId === leaving.runId && result.released === true);
      }
      for (const id of ["discover", "start", "receive", "retune", "follow", "halt", "gate"]) {
        delete context.requests["listen." + id];
      }
      root.replaceChildren();
    }
  };
});
