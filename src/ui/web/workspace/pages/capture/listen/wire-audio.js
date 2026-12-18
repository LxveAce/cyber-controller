"use strict";

WorkspaceRoutes.registerExtension("listen", "wire-audio", (root, initial) => {
  const list = "listen.recordings", play = "listen.previewAudio", save = "listen.exportClip";
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const previous = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const life = new AbortController();
  const options = {signal: life.signal};
  let context = initial;
  let rows = [];
  let audio;
  let generation = 0;

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "Recorded audio");
  const source = add(panel, "div", "", "listen-line listen-bar");
  const refresh = add(source, "button", "List recordings");
  const recording = add(add(source, "label", "Recording "), "select");
  const mode = add(add(source, "label", "Decoder "), "select");
  for (const [key, title] of [["am", "AM"], ["nfm", "Narrow FM"], ["wfm", "Wide FM"]]) {
    add(mode, "option", title).value = key;
  }
  const controls = add(panel, "div", "", "listen-line");
  const start = add(add(controls, "label", "Start sample "), "input");
  const end = add(add(controls, "label", "End sample (exclusive) "), "input");
  start.type = end.type = "number";
  start.min = "0";
  end.min = "1";
  const preview = add(controls, "button", "Play selection");
  const saveClip = add(controls, "button", "Export clip · WRITES");
  const status = add(panel, "div", "", "listen-line listen-monitor");
  status.setAttribute("role", "status");
  add(panel, "div", "Use finished WAV files or paired SigMF files in SDR recordings. " +
    "IQ data limit 16 MiB. Play up to 5 seconds. Export up to 1,000,000 original samples to SDR clips.",
    "listen-line listen-note");

  function silence() {
    if (audio) audio.close();
    audio = null;
  }

  function choose() {
    const row = rows.find(item => item.record === recording.value);
    start.value = row ? "0" : "";
    end.value = row ? String(Math.min(row.samples, Math.floor(row.sampleRate * 5), 1000000)) : "";
    start.max = String((row?.samples || 1) - 1);
    end.max = String(row?.samples || 0);
    mode.parentNode.hidden = row?.format !== "SigMF";
  }

  function publish() {
    const row = rows.find(item => item.record === recording.value);
    const range = {record: recording.value, start: start.valueAsNumber, end: end.valueAsNumber};
    const length = range.end - range.start;
    const invalid = !row || !Number.isSafeInteger(length) || !start.validity.valid ||
      !end.validity.valid || length < 1 || length > 1000000;
    function bind(id, button, data, reason) {
      button.title = context.registry.reason(id, context) ||
        (context.denied || context.connected === false ? "Reconnect to use recordings." : reason) || "";
      button.disabled = !!button.title;
      if (button.disabled) delete context.requests[id];
      else context.requests[id] = data;
    }
    bind(list, refresh, {});
    recording.disabled = !rows.length;
    mode.disabled = !row || row.format !== "SigMF";
    start.disabled = end.disabled = !row;
    const reason = !row ? "Choose a recording." : invalid ? "Select 1 to 1,000,000 existing samples." : "";
    bind(save, saveClip, range, reason);
    bind(play, preview, {...range, mode: mode.disabled ? "pcm" : mode.value},
      reason || (length > row.sampleRate * 5 && "Choose up to five seconds to play."));
    return reason || preview.title;
  }

  function listen(result) {
    silence();
    try {
      const bytes = Uint8Array.from(atob(result.pcm16), char => char.charCodeAt(0));
      const view = new DataView(bytes.buffer);
      audio = new AudioContext();
      const buffer = audio.createBuffer(1, result.frames, result.outputRate);
      const samples = buffer.getChannelData(0);
      for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(i * 2, true) / 32768;
      const source = audio.createBufferSource();
      source.buffer = buffer;
      source.connect(audio.destination);
      const current = audio;
      source.onended = () => { if (audio === current) silence(); };
      source.start();
      if (audio.state === "suspended") status.textContent += " Browser playback is suspended.";
    } catch {
      silence();
      status.textContent += " Audio playback unavailable.";
    }
  }

  function show({detail: result}) {
    if (!["audioLibrary", "audioPreview", "audioClip"].includes(result?.kind)) return;
    raw.style.maxBlockSize = "var(--ws-list-min)";
    raw.style.overflow = "auto";
    raw.scrollTop = 0;
    if (raw.hidden) host.querySelector(".ws-raw-toggle").click();
    if (result.kind === "audioLibrary") {
      silence();
      const selected = recording.value;
      rows = result.recordings;
      recording.replaceChildren();
      for (const row of rows) {
        const signal = row.frequency == null ? "" : row.frequency + " Hz · ";
        const when = row.timeUtc == null ? "" : new Date(row.timeUtc * 1000).toLocaleString() +
          " · " + row.mode.toUpperCase() + " · ";
        const label = row.format + " · " + when + signal + row.samples + " samples at " +
          row.sampleRate + " Hz · " + row.record.slice(0, 8);
        add(recording, "option", label).value = row.record;
      }
      if (rows.some(row => row.record === selected)) recording.value = selected;
      choose();
      publish();
      status.textContent = (rows.length ? rows.length + (rows.length === 1 ? " recording" : " recordings")
        : "No finished recordings available.") +
        (result.withheld ? " · " + result.withheld + " unavailable or beyond the list limit" : "");
      return;
    }
    const loss = result.missing == null ? "Gap count unknown" : result.missing + " missing samples";
    if (result.kind === "audioClip") {
      status.textContent = "Saved " + result.samples + " samples · " + loss +
        " · WRITES · SDR clips / " + result.files.join(", ");
    } else {
      status.textContent = [result.frames + " frames at " + result.outputRate + " Hz",
        result.mode.toUpperCase(), ...result.bands, loss].join(" · ");
      listen(result);
    }
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    const ticket = ++generation;
    const result = await context.invoke(id, request);
    if (!result && ticket === generation && !life.signal.aborted) {
      status.textContent = doc.getElementById("command-announcement").textContent ||
        "No result. Check the selection and try again.";
    }
  }

  for (const [button, id] of [[refresh, list], [preview, play], [saveClip, save]]) {
    button.addEventListener("click", () => submit(id), options);
  }
  panel.addEventListener("input", event => {
    generation++;
    context.emit("cancelConfirmation");
    silence();
    if (event.target === recording) choose();
    status.textContent = publish() || "Selection ready.";
  }, options);
  host.addEventListener("result", show, options);
  doc.addEventListener("stopRequested", silence, options);

  function update(next) {
    generation++;
    silence();
    if (context.document.result?.kind?.startsWith("audio")) raw.textContent = "";
    context = next;
    rows = [];
    recording.replaceChildren();
    choose();
    publish();
    status.textContent = refresh.title || "List recordings to choose local audio.";
  }

  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      silence();
      Object.assign(raw.style, previous);
      for (const id of [list, play, save]) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
