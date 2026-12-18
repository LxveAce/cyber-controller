"use strict";

WorkspaceRoutes.registerExtension("drive", "parity-drive-live", (root, context) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const life = new AbortController();
  const command = "drive.recent";
  const soundKey = "workspace.drive.sounds";
  const families = {all: "All", wifi: "Wi-Fi", ble: "BLE", bt: "Classic Bluetooth"};
  const tones = {silent: "Silent", low: "Low", high: "High"};
  const labels = {storage: "Storage", position: "Position"};
  const reasons = {
    missing: "Waiting for a receiver.", idle: "Waiting for a receiver.",
    off: "Position input is off.", silent: "Receiver silent.", stale: "Fix too old.",
    untrusted: "Receiver not trusted.", invalid_location: "Invalid location.",
    invalid_time: "Invalid receiver time.", hdop: "Position uncertainty is too high."
  };
  const utc = seconds => new Date(seconds * 1000).toISOString();
  let record = "";
  let board = "";
  let revision = 0;
  let waitingForPower = false;
  let correction;
  let audio;
  let warnings = new Map();
  let omitted = 0;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  function choice(parent, name, values) {
    const select = add(add(parent, "label", name), "select");
    for (const [value, label] of Object.entries(values)) add(select, "option", label).value = value;
    select.onchange = () => read();
    return select;
  }

  const panel = add(root, "div", "", "ws-drive drive-body");
  const message = add(panel, "p", "Waiting for Drive.");
  message.setAttribute("role", "status");
  const notice = add(panel, "p", "", "ws-warning");
  notice.setAttribute("role", "status");
  const live = add(panel, "div", "", "drive-body");
  const heading = add(live, "div", "", "drive-line drive-heading");
  const family = choice(heading, "Radio family", families);
  const totals = add(heading, "strong");
  const counts = add(live, "p");
  const sources = add(live, "div");
  const fix = add(live, "p");
  const clock = add(live, "p", "", "ws-secondary");
  const entries = add(live, "ul");
  entries.setAttribute("aria-label", "Recent entries");
  const empty = add(live, "p");
  const settings = add(panel, "fieldset", "", "drive-body");
  add(settings, "legend", "Warning sounds for this tab");
  const cues = {};
  const saveError = add(settings, "p", "", "ws-warning");
  const soundError = add(settings, "p", "", "ws-warning");
  const preview = add(settings, "p");
  preview.setAttribute("role", "status");
  for (const [key, name] of Object.entries(labels)) {
    const line = add(settings, "div", "", "drive-line");
    const select = choice(line, name + " sound", tones);
    select.onchange = () => {
      preview.textContent = "";
      saveSounds();
      if (select.value !== "silent") enableSound();
      read();
    };
    const button = add(line, "button", "Preview " + key + " silently");
    button.type = "button";
    button.onclick = () => read(key);
    cues[key] = {select, status: add(line, "span"), fault: add(settings, "p", "", "ws-warning")};
  }
  const history = add(panel, "section");
  add(history, "h3", "Warning history");
  const past = add(history, "div");
  const review = add(panel, "button", "Review recent observations");
  review.type = "button";
  review.onclick = () => read();
  const hint = add(panel, "p", "After a failed start, review again to see which inputs are free.",
    "ws-secondary");

  function saveSounds() {
    const {storage, position} = options();
    try {
      doc.defaultView.sessionStorage.setItem(soundKey,
        JSON.stringify({session: context.receiptKey, storage, position}));
      saveError.textContent = "";
    } catch {
      saveError.textContent = "Sound choices will last only until the page reloads.";
    }
  }

  function restoreSounds() {
    let saved = context.requests[command];
    if (!saved) {
      try {
        const prior = JSON.parse(doc.defaultView.sessionStorage.getItem(soundKey));
        if (prior?.session === context.receiptKey) saved = prior;
      } catch {
        return;
      }
    }
    for (const [key, cue] of Object.entries(cues)) {
      if (Object.hasOwn(tones, saved?.[key])) cue.select.value = saved[key];
    }
    if (Object.values(cues).some(cue => cue.select.value !== "silent")) {
      enableSound();
      if (audio?.state === "suspended") {
        soundError.textContent = "Select a sound to enable audio in this tab.";
      }
    }
  }

  function unavailable() {
    soundError.textContent = "Sound unavailable. Warnings remain visible.";
  }

  function enableSound() {
    try {
      audio ??= new doc.defaultView.AudioContext();
      audio.resume().then(() => { soundError.textContent = ""; }, unavailable);
    } catch {
      unavailable();
    }
  }

  function play(tone) {
    if (tone === "silent") return;
    if (audio?.state !== "running") return unavailable();
    const oscillator = audio.createOscillator();
    const gain = audio.createGain();
    gain.gain.value = 0.05;
    oscillator.frequency.value = tone === "high" ? 880 : 440;
    oscillator.connect(gain);
    gain.connect(audio.destination);
    oscillator.start();
    oscillator.stop(audio.currentTime + 0.18);
  }

  function remember(since, text) {
    const before = Array.from(past.children).find(item => Number(item.dataset.since) <= since);
    const item = add(past, "p", utc(since) + " · " + text, "ws-secondary");
    item.dataset.since = since;
    if (before) past.insertBefore(item, before);
    if (past.childElementCount > 12) {
      past.lastElementChild.remove();
      ++omitted;
    }
    history.hidden = false;
  }

  function showWarnings(data) {
    const next = new Map();
    for (const [key, cue] of Object.entries(cues)) {
      const current = data.warnings.filter(w => w.code === key);
      cue.fault.textContent = current.map(w => w.text + (w.acknowledged ? " Acknowledged." : ""))
        .join(" ");
      for (const warning of current) {
        const prior = warnings.get(warning.occurrence);
        if (!prior) remember(warning.since, warning.text);
        let handled = prior?.handled || warning.acknowledged;
        if (!handled && data.preview !== key) {
          play(data[key]);
          handled = true;
        }
        next.set(warning.occurrence, {key, handled});
      }
      if (!current.length && Array.from(warnings.values()).some(old => old.key === key)) {
        if (key === "position" && data.recovery) remember(data.recovery.since, "Position restored.");
        else remember(data.observed, labels[key] + " cleared.");
      }
    }
    warnings = next;
  }

  function showPosition(gps) {
    const reason = gps.usable ? "Fix eligible." : reasons[gps.reason] || "Waiting for a usable fix.";
    const age = gps.age_seconds == null ? "unknown" : gps.age_seconds.toFixed(1) + " s";
    fix.textContent = [reason, "Source " + (gps.source || "unknown"), "Age " + age,
      "Quality " + (gps.quality || "unknown"), "Satellites " + (gps.satellites ?? "unknown"),
      "HDOP " + (gps.hdop ?? "unknown")].join(" · ");
    fix.className = gps.usable ? "" : "ws-warning";
    if (correction?.source !== gps.source) correction = null;
    if (gps.input != null && gps.receipt != null) {
      correction = {source: gps.source, offset: gps.input - gps.receipt,
        input: gps.input, receipt: gps.receipt};
    }
    const basis = correction ? "Receiver UTC " + utc(correction.input) +
      " · Receipt UTC " + utc(correction.receipt) + " · Display offset " +
      correction.offset.toFixed(2) + " s." : "No dated receiver fix. Using host time.";
    clock.textContent = basis + (gps.usable ? "" : (correction ?
      " Time estimate only. New entries have no location." :
      " New entries stay unplaced until a usable fix arrives."));
  }

  function render(data) {
    notice.textContent = "";
    for (const [key, cue] of Object.entries(cues)) {
      cue.select.value = data[key];
      cue.status.textContent = labels[key] + " sound " + tones[data[key]];
    }
    family.value = data.family;
    if (data.preview) {
      preview.textContent = "Silent preview · " + data.preview + " · " +
        (data.preview === "storage" ? "Low storage." : "Position lost.") +
        " Selected sound " + tones[data[data.preview]] + ".";
    }
    if (!data.record) {
      message.textContent = ["Board feed " + data.inputs.boards,
        "Alert watcher " + data.inputs.alerts, ...data.issues].join(" · ");
      message.className = data.issues.length ? "ws-warning" : "";
      return;
    }
    live.hidden = false;
    showPosition(data.gps);
    showWarnings(data);
    message.className = "";
    message.textContent = data.state + " · Elapsed " + data.elapsed + " s" +
      (omitted ? " · " + omitted + " older warning events outside this view" : "");
    totals.textContent = [families[data.family], data.rows.length + " shown",
      data.window + " recent", data.total + " total"].join(" · ");
    const c = data.counts;
    counts.textContent = [c.placed + " placed", c.unplaced + " unplaced", c.stored + " stored",
      c.pending + " pending", c.ignored + " ignored", c.dropped + " recorder drops",
      data.evicted + " evicted from live history"].join(" · ");
    sources.replaceChildren();
    for (const source of data.sources) {
      add(sources, "p", [source.port, source.gap == null ? "Unavailable" :
        "Silent for " + source.gap + " s", (source.skipped ?? "Unknown") + " skipped"].join(" · "));
    }
    entries.replaceChildren();
    empty.textContent = data.rows.length ? "" : data.window ?
      "No recent matches. Choose All to see every family." : "No observations yet.";
    for (const row of data.rows) {
      const parts = ["#" + row.seq, row.source, families[row.family],
        row.placed ? "placed" : "unplaced", "Heard " + utc(row.heard), "Received " + utc(row.received)];
      if (correction && row.received >= correction.receipt) {
        parts.push("Estimated UTC " + utc(row.received + correction.offset));
      }
      add(entries, "li", parts.join(" · "));
    }
  }

  function reset(next) {
    ++revision;
    waitingForPower = false;
    record = next;
    correction = null;
    warnings.clear();
    notice.textContent = "";
    omitted = 0;
    hint.hidden = !!next;
    history.hidden = true;
    live.hidden = true;
    for (const node of [totals, counts, sources, fix, clock, empty]) node.textContent = "";
    entries.replaceChildren();
    past.replaceChildren();
    preview.textContent = "";
    for (const cue of Object.values(cues)) cue.fault.textContent = "";
    message.textContent = next ? "Reading observations." : "No active recording.";
  }

  function options() {
    return {record, board, family: family.value, storage: cues.storage.select.value,
      position: cues.position.select.value, preview: ""};
  }

  async function read(sample = "") {
    waitingForPower = false;
    const ticket = ++revision;
    context.requests[command] = options();
    const outcome = await context.attempt(command, {...context.requests[command], preview: sample});
    if (ticket !== revision || life.signal.aborted) return;
    if (outcome.state !== "done") {
      // The shell publishes refusal details only in the command announcement.
      const reason = doc.getElementById("command-announcement").textContent;
      if (outcome.state === "refused" && reason === "Refused. Recording changed. Refresh Drive.") {
        reset("");
        notice.textContent = "View refused. Refresh Drive to check the active recording.";
      } else {
        notice.textContent = record ? "Not updated, retrying on the next Drive refresh." :
          "Not updated. Review again to check the inputs.";
      }
    }
  }

  function followDrive() {
    // The shell supersedes an outstanding READ when another command starts.
    // Battery protection reads first on the same preflight and monitor events.
    if (context.requests["drive.power"] && !context.registry.reason("drive.power", context)) {
      if (waitingForPower) notice.textContent = "Not updated. Review recent observations to retry.";
      waitingForPower = true;
    } else read();
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "driveCheck" && !record) {
      board = detail.board;
      followDrive();
    } else if (detail?.kind === "driveStatus") {
      if (detail.record !== record) reset(detail.record);
      if (record) followDrive();
    } else if (detail?.kind === "powerReview" && waitingForPower) {
      read();
    } else if (["driveEnded", "driveHalted"].includes(detail?.kind)) {
      reset("");
    } else if (detail?.kind === "recentObservations" && detail.record === record) {
      render(detail);
    }
  }, {signal: life.signal});

  function update(next) {
    context = next;
    ++revision;
    waitingForPower = false;
    const why = context.registry.reason(command, context);
    settings.disabled = review.disabled = family.disabled = !!why;
    notice.textContent = why || "";
    context.requests[command] = options();
  }

  restoreSounds();
  reset("");
  update(context);
  return {update, unmount() {
    life.abort();
    audio?.close();
    root.replaceChildren();
  }};
});
