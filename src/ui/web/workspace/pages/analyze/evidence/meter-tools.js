"use strict";

WorkspaceRoutes.registerExtension("evidence", "meter-tools", (root, initial) => {
  const id = "evidence.readMeter";
  const life = new AbortController();
  const options = {signal: life.signal};
  const doc = root.ownerDocument;
  let context, accepted, pending, audio;
  const controls = [];

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function region(parent, name) {
    const section = add(parent, "section");
    section.setAttribute("aria-label", name);
    return section;
  }

  function choose(parent, label, field, choices) {
    const select = add(add(parent, "label", label), "select");
    for (const [value, text] of choices) add(select, "option", text).value = value;
    select.addEventListener("change", () => read({[field]: Number(select.value)}), options);
    controls.push({field, node: select});
  }

  function button(parent, text, perform) {
    const node = add(parent, "button", text);
    node.type = "button";
    node.addEventListener("click", perform, options);
    controls.push({node});
  }

  root.classList.add("evidence");
  const panel = region(root, "Test beacon replay");
  add(panel, "p", "Consented synthetic recording only. A ends at 36 s. B and C share its beacon fields " +
    "from 37 s but their Bluetooth addresses are ambiguous. Each stays separate.");
  const bar = add(panel, "div", "", "ev-line");
  choose(bar, "Test address", "sample", [[0, "A · Calibrated"], [1, "B · Ambiguous"], [2, "C · Ambiguous"]]);
  choose(bar, "Replay time", "second", Array.from({length: 71}, (_, t) => [t, t + " s"]));
  button(bar, "Read test beacon", () => read({}));
  const status = add(panel, "output");
  status.setAttribute("aria-label", "Replay status");
  add(panel, "p", "From either view use [ or ] to adjust scale, R to reset and M to mute or unmute. " +
    "Escape cancels a pending change. Rewind before a reset to restore the trail.", "ws-secondary");

  function view(name) {
    const section = region(panel, name);
    const heading = add(section, "div", "", "ev-line");
    add(heading, "h3", name);
    const value = add(heading, "strong");
    const actions = add(section, "div", "", "ev-line");
    choose(actions, "Scale", "scale", Array.from({length: 9}, (_, i) => {
      const db = i * 5 - 20;
      return [db, (db > 0 ? "+" : "") + db + " dB"];
    }));
    button(actions, "Reset peak and trail", () => read({resetAt: (pending || accepted).second}));
    choose(actions, "Cue volume", "volume", Array.from({length: 11}, (_, i) => [i * 10, i * 10 + "%"]));
    const mute = add(add(actions, "label", "Mute cues"), "input");
    mute.type = "checkbox";
    mute.addEventListener("change", () => read({muted: mute.checked}), options);
    controls.push({field: "muted", node: mute});
    section.addEventListener("keydown", event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
          event.repeat || event.isComposing) return;
      const state = pending || accepted;
      const changes = {
        "[": {scale: Math.max(-20, state.scale - 5)},
        "]": {scale: Math.min(20, state.scale + 5)},
        r: {resetAt: state.second},
        m: {muted: !state.muted}
      };
      const change = changes[event.key];
      if (!change) return;
      event.preventDefault();
      read(change);
    }, options);
    return {section, value};
  }

  const meter = view("Signal meter");
  const gauge = add(meter.value.parentElement, "span", "", "ws-data");
  gauge.setAttribute("role", "meter");
  gauge.setAttribute("aria-label", "Smoothed signal");
  gauge.setAttribute("aria-valuemin", "1");
  gauge.setAttribute("aria-valuemax", "7");
  const trace = add(meter.section, "div", "", "ev-line ws-data");
  const cue = add(meter.section, "div", "", "ev-line");
  const radio = view("Radio detail");
  const fields = add(radio.section, "dl");
  const inputs = region(radio.section, "Input health");
  const history = add(panel, "table", "", "ws-data");
  history.style.minWidth = "0";
  history.tabIndex = 0;
  add(history, "caption", "Signal history · Last 30 seconds");
  const headings = add(add(history, "thead"), "tr");
  for (const label of ["Time (s)", "Combined (dBm)", "Smoothed (dBm)"]) {
    add(headings, "th", label, "ws-number").scope = "col";
  }
  const rows = add(history, "tbody");
  const age = seconds => seconds == null ? "Unknown" : seconds + " s";

  function render(data) {
    const current = data.current;
    const level = current ? "Level " + data.level + " of 7" : "No current signal";
    const peak = data.peak == null ? "Unknown" : data.peak + " dBm";
    status.textContent = "Address " + data.address + " · " + data.second + " s · " + data.state +
      " · Age " + age(data.age) + " · " + data.recorded + " recorded seconds";
    status.className = current ? "" : "ws-warning";
    meter.value.textContent = data.state + " · " + level +
      (current ? " · " + current.smooth + " dBm" : "") + " · Peak " + peak + " · " + data.trend;
    gauge.hidden = !current;
    if (current) {
      gauge.setAttribute("aria-valuenow", data.level);
      gauge.textContent = "■".repeat(data.level) + "□".repeat(7 - data.level);
    }
    const bars = data.replay.history.map(row =>
      "▁▂▃▄▅▆█"[Math.min(6, Math.max(0, Math.floor((row.smooth + 96) / 8)))]).join("");
    trace.textContent = "30 s trail · " + (bars || "No samples") +
      (data.resetAt ? " · Reset at " + data.resetAt + " s" : "");
    cue.textContent = (data.frequency ? "Cue " + data.frequency + " Hz" : "No cue") +
      (data.audible ? " · Volume " + data.volume + "%" : " · Silent");
    radio.value.textContent = "Grade " + data.grade + " · " + level +
      (current ? " · Combined " + current.raw + " dBm" : "") + " · Peak " + peak;
    fields.replaceChildren();
    function metric(label, value) {
      const group = add(fields, "div");
      add(group, "dt", label);
      add(group, "dd", value);
    }
    if (data.fields) {
      const b = data.fields;
      metric("iBeacon proximity UUID", b.uuid);
      metric("Major / minor", b.major + " / " + b.minor);
      metric("Advertised power at 1 m", b.tx_power + " dBm");
    }
    metric("Approximate range", data.range_m == null ? "Unavailable" : "About " + data.range_m + " m");
    metric("Uncertainty", "Reflections can change the estimate. It assumes free space and needs " +
      "three readings from both inputs on recent, calibrated sample A. Unavailable outside this test.");
    inputs.replaceChildren();
    add(inputs, "strong", "Inputs · Rates over 5 s", "ev-line");
    for (const source of data.replay.inputs) {
      add(inputs, "div", source.name + " · " + source.status + " · " + source.rate +
        " readings/s · Age " + age(source.age) + (source.error ? " · " + source.error : ""),
        source.error ? "ev-line ws-danger" : "ev-line");
    }
    rows.replaceChildren();
    for (const point of data.replay.history) {
      const row = add(rows, "tr");
      for (const value of [point.second, point.raw, point.smooth]) {
        add(row, "td", value, "ws-number");
      }
    }
    if (!rows.children.length) add(add(rows, "tr"), "td", "No samples in this window").colSpan = 3;
  }

  function silence() {
    audio?.close().catch(() => {});
    audio = null;
  }

  async function play(data) {
    if (!data.audible) return;
    let active = null;
    try {
      active = audio = new AudioContext();
      await active.resume();
      if (audio !== active) return;
      const tone = active.createOscillator();
      const gain = active.createGain();
      tone.frequency.value = data.frequency;
      gain.gain.value = data.volume / 1000;
      tone.connect(gain).connect(active.destination);
      tone.onended = () => { if (audio === active) silence(); };
      tone.start();
      tone.stop(active.currentTime + 0.12);
    } catch {
      if (audio === active) {
        silence();
        cue.textContent += " · Sound unavailable";
      }
    }
  }

  root.closest("#document").addEventListener("result", ({detail}) => {
    if (!pending && detail === context.document.result && detail?.kind === "beaconReplay") {
      silence();
      render(detail);
      play(detail);
    }
  }, options);

  function sync() {
    const reason = context.registry.reason(id, context);
    for (const {node, field} of controls) {
      node.disabled = Boolean(reason);
      node.title = reason || "";
      if (field === "muted") node.checked = accepted.muted;
      else if (field) node.value = accepted[field];
    }
    context.requests[id] = reason ? undefined : accepted;
    if (reason) status.textContent = reason;
  }

  async function read(change) {
    if (context.registry.reason(id, context)) return;
    silence();
    const next = {...(pending || accepted), ...change};
    if (next.sample !== accepted.sample || next.second < next.resetAt) next.resetAt = 0;
    pending = next;
    status.textContent = "Reading test sample…";
    const data = await context.invoke(id, next).catch(() => null);
    if (pending !== next) return;
    pending = null;
    if (data?.kind === "beaconReplay") {
      accepted = next;
      render(data);
      play(data);
    } else {
      status.textContent = "Change refused or interrupted. Previous view kept. Check access and retry.";
    }
    sync();
  }

  panel.addEventListener("keydown", event => {
    if (event.key !== "Escape" || !pending) return;
    event.preventDefault();
    context.emit("cancelConfirmation");
    pending = null;
    sync();
    status.textContent = "Change cancelled. Previous view kept.";
  }, options);

  function update(snapshot) {
    pending = null;
    silence();
    context = snapshot;
    accepted = {sample: 0, second: 36, resetAt: 0, scale: 0, volume: 30, muted: true};
    gauge.hidden = true;
    for (const node of [meter.value, radio.value, trace, cue, fields, inputs, rows]) node.replaceChildren();
    status.textContent = "Waiting. Read the test beacon or choose a replay time.";
    sync();
  }

  update(initial);
  return {update, unmount() {
    life.abort();
    pending = null;
    silence();
    context.requests[id] = undefined;
    root.replaceChildren();
  }};
});
