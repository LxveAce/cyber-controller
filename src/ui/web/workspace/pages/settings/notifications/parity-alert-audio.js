"use strict";

WorkspaceRoutes.registerExtension("notifications", "parity-alert-audio", (root, initial) => {
  const doc = root.ownerDocument;
  const win = doc.defaultView;
  const life = new AbortController();
  let context = initial, state, audio, playing, busy = false, generation = 0;
  const actions = new Map();
  const waiting = new Map();

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }

  function select(parent, title) {
    const node = add(add(parent, "label", title), "select");
    node.setAttribute("aria-label", title);
    return node;
  }

  function check(parent, title) {
    const label = add(parent, "label", title);
    const input = add(label, "input");
    input.type = "checkbox";
    label.prepend(input);
    return input;
  }

  function button(parent, key, label) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.dataset.command = "alertAudio." + key;
    node.onclick = () => run(key);
    actions.set(key, node);
  }

  const panel = add(root, "section", "", "notifications");
  panel.setAttribute("aria-label", "Alert audio");
  const bar = add(panel, "div", "", "notice-line");
  button(bar, "load", "Load alert audio");
  button(bar, "notices", "Play current notices");
  const status = add(panel, "p", "Load the saved choices to edit or preview them.", "ws-status");
  status.setAttribute("role", "status");
  const faults = add(panel, "div", "", "ws-warning");
  faults.setAttribute("role", "alert");
  const report = add(panel, "div");
  report.setAttribute("aria-live", "polite");
  add(panel, "p", "Play current notices checks the latest notice per category and current Drive warnings. Battery and save failures play first.", "ws-secondary");

  const editor = add(panel, "div");
  editor.hidden = true;
  const settings = add(editor, "section");
  add(settings, "h3", "Sound by category");
  const fields = add(settings, "div", "", "notice-fields");
  const switches = add(fields, "div", "", "notice-line");
  const enabled = check(switches, "Shared sound");
  const volume = select(switches, "Shared volume");
  const survey = check(switches, "Survey audio");
  const row = add(fields, "div", "", "notice-line");
  const category = select(row, "Alert category");
  const choice = select(row, "Alert sound");
  const muted = check(row, "Mute category");
  const level = select(row, "Category volume");
  const meter = add(fields, "p");
  const buttons = add(fields, "div", "", "notice-line");
  const source = select(buttons, "Preview source");
  for (const name of ["Drive", "Survey"]) add(source, "option", name);
  button(buttons, "preview", "Preview alert audio");
  button(buttons, "save", "Save alert audio · WRITES");

  const library = add(editor, "section");
  add(library, "h3", "Local clips");
  const inputs = add(library, "div", "", "notice-fields");
  add(inputs, "p", "Choose a WAV or an MP3 supported by this browser, up to 2 MiB. Save the first five seconds as an 8 kHz mono WAV. If you select both formats with the same name, WAV takes priority. Existing clips stay unchanged.", "ws-secondary");
  const upload = add(inputs, "div", "", "notice-line");
  const file = add(upload, "input");
  file.type = "file";
  file.accept = ".wav,.mp3";
  file.multiple = true;
  file.setAttribute("aria-label", "Local audio file");
  button(upload, "add", "Add local clip · WRITES");
  const usage = add(inputs, "div", "", "notice-line");
  const clip = select(usage, "Saved clip");
  button(usage, "remove", "Remove local clip · ERASES");
  const assigned = add(inputs, "p");

  function refresh() {
    for (const [key, node] of actions) {
      const why = context.registry.reason(node.dataset.command, context) ||
        (busy && "Wait for the current request.") ||
        (key === "remove" && !clip.value && "No clip selected.") ||
        (key === "add" && !file.files.length && "Choose a file first.");
      node.disabled = !!why;
      node.title = why || "";
    }
  }

  function showCategory() {
    const item = state.categories.find(row => row.category === category.value);
    muted.checked = item.muted;
    level.value = String(item.level);
    choice.replaceChildren();
    add(choice, "option", "Default · " + item.fallback).value = "";
    add(choice, "option", "Silence").value = "silent";
    add(choice, "option", "Speech · Uh-oh").value = "speech";
    for (const name of state.tones) add(choice, "option", "Tone · " + name).value = name;
    for (const entry of state.clips) add(choice, "option", entry.clip + ".wav").value = "my:" + entry.clip;
    choice.value = item.choice;
    if (choice.selectedIndex < 0) {
      add(choice, "option", "Unavailable · " + item.choice).value = item.choice;
      choice.value = item.choice;
    }
  }

  function describe() {
    const value = Number(level.value) || state.volumes[volume.value];
    const off = !enabled.checked || volume.value === "off" || muted.checked ||
      choice.value === "silent" || (source.value === "Survey" && !survey.checked);
    meter.textContent = source.value + " · " + choice.selectedOptions[0].text +
      (off ? " · Silent" : " · Test level " + value + "%") + ". Visual notices stay on.";
    const entry = state.clips.find(item => item.clip === clip.value);
    assigned.textContent = !entry ? "No saved clips." : entry.used.length ?
      "Removal restores defaults for " + entry.used.join(", ") + "." : "No assignments.";
    refresh();
  }

  function draw(result, key) {
    const previous = category.value;
    const priorClip = clip.value;
    state = result;
    enabled.checked = state.enabled;
    survey.checked = state.survey;
    category.replaceChildren();
    for (const item of state.categories) add(category, "option", item.label).value = item.category;
    if (previous) category.value = previous;
    volume.replaceChildren();
    for (const [name, value] of Object.entries(state.volumes)) {
      add(volume, "option", value ? value + "%" : "Off").value = name;
    }
    volume.value = state.volume;
    level.replaceChildren();
    add(level, "option", "Shared").value = "0";
    for (const value of state.levels) add(level, "option", value + "%").value = String(value);
    clip.replaceChildren();
    for (const item of state.clips) {
      add(clip, "option", item.clip + ".wav · " + (item.used.join(", ") || "Unused")).value = item.clip;
    }
    if (key === "add") clip.value = result.clips.find(item =>
      item.clip.toLowerCase() === file.files[0].name.slice(0, -4).toLowerCase()).clip;
    else if (state.clips.some(item => item.clip === priorClip)) clip.value = priorClip;
    file.value = "";
    editor.hidden = false;
    showCategory();
    describe();
    status.textContent = result.message || "Audio choices loaded.";
  }

  async function importClip() {
    const files = Array.from(file.files);
    const selected = files.find(item => /\.wav$/i.test(item.name)) || files[0];
    if (!selected) throw Error("Choose an audio file.");
    const stem = selected.name.slice(0, -4).toLowerCase();
    const formats = new Set(files.map(item => item.name.slice(-4).toLowerCase()));
    if (!stem || formats.size !== files.length || files.some(item =>
      item.name.slice(0, -4).toLowerCase() !== stem || !/\.(wav|mp3)$/i.test(item.name))) {
      throw Error("Choose one name in WAV or MP3 format.");
    }
    if (state.clips.some(item => item.clip.toLowerCase() === stem)) throw Error("Name already used. Choose another name.");
    if (!selected.size || selected.size > 2097152) throw Error("Choose a clip up to 2 MiB.");
    const bytes = await selected.arrayBuffer();
    const header = new Uint8Array(bytes, 0, Math.min(bytes.byteLength, 12));
    const tag = String.fromCharCode(...header);
    const wav = /\.wav$/i.test(selected.name);
    if (wav ? !(tag.startsWith("RIFF") && tag.endsWith("WAVE")) :
        !(tag.startsWith("ID3") || (header[0] === 255 && (header[1] & 230) === 226))) {
      throw Error("File contents do not match the audio format.");
    }
    let decoded;
    try {
      const decoder = new win.OfflineAudioContext(1, 40000, 8000);
      decoded = await decoder.decodeAudioData(bytes);
    } catch {
      throw Error("Cannot decode this clip. Check for damage or choose an uncompressed WAV.");
    }
    const left = decoded.getChannelData(0);
    const right = decoded.numberOfChannels > 1 ? decoded.getChannelData(1) : left;
    const samples = new Uint8Array(Math.min(40000, left.length));
    for (let i = 0; i < samples.length; i++) {
      samples[i] = Math.round(128 + 127 * Math.max(-1, Math.min(1, (left[i] + right[i]) / 2)));
    }
    return {stamp: state.stamp, filename: selected.name, content: btoa(String.fromCharCode(...samples))};
  }

  // The two vowels in "uh-oh" use a glottal pulse train and moving vocal resonances.
  function speech(ctx) {
    const buffer = ctx.createBuffer(1, 12800, 16000);
    const output = buffer.getChannelData(0);
    for (const [start, duration, pitch, change, formants] of [
      [0, 0.25, 180, 38, [[680, 80], [1220, 110], [2600, 160]]],
      [0.34, 0.42, 165, -55, [[520, 70], [960, 90], [2400, 150]]]
    ]) {
      let phase = 0;
      const filters = formants.map(([hz, width]) => ({hz, r: Math.exp(-Math.PI * width / 16000), a: 0, b: 0}));
      for (let i = 0; i < duration * 16000; i++) {
        const t = i / (duration * 16000);
        phase += (pitch + change * t) / 16000;
        let sample = phase >= 1 ? 1 : 0;
        phase %= 1;
        for (const filter of filters) {
          const hz = filter.hz * (start && filter.hz < 1000 ? 1 - 0.22 * t : 1);
          const value = sample + 2 * filter.r * Math.cos(Math.PI * hz / 8000) * filter.a -
            filter.r ** 2 * filter.b;
          filter.b = filter.a;
          filter.a = value;
          sample = value;
        }
        output[start * 16000 + i] = sample * Math.min(1, t * 12, (1 - t) * 5);
      }
    }
    const peak = Math.max(...output.map(Math.abs));
    for (let i = 0; i < output.length; i++) output[i] *= 0.85 / peak;
    return buffer;
  }

  function synth(ctx, tone) {
    const patterns = {
      siren: [700, 1400, 700], yelp: [520, 1680, 520, 1680], chirp: [2300, 3000, 1900],
      caw: [520, 380, 490, 320], shutter: [200, 2500, 350], ping: [1320, 1760],
      blip: [830, 1250], scream: [340, 920, 1700], hilo: [990, 660, 990, 660],
      sonar: [1400, 1350, 1320], laser: [3100, 1540, 400], owl: [600, 530, 580],
      horn: [185, 185, 185], whistle: [1140, 2240, 1270], oolala: [390, 520, 430],
      powerup: [330, 440, 550, 660], arcade: [1100, 920, 700, 1600], sprinter: [450, 450, 900],
      boost: [225, 410, 825], beacon: [1200, 1200], wrist: [1750, 1750]
    };
    const notes = patterns[tone];
    const buffer = ctx.createBuffer(1, notes.length * 2400, 16000);
    const samples = buffer.getChannelData(0);
    notes.forEach((hz, index) => {
      for (let i = 0; i < 2400; i++) {
        samples[index * 2400 + i] = 0.55 * Math.sin(Math.PI * hz * i / 8000) *
          Math.min(1, i / 100, (2399 - i) / 600);
      }
    });
    return buffer;
  }

  function bounded(promise, ms) {
    let timer;
    const timeout = new Promise((_, reject) => {
      timer = win.setTimeout(() => reject(Error("Audio timed out.")), ms);
    });
    return Promise.race([promise, timeout]).finally(() => win.clearTimeout(timer));
  }

  async function play(cue, ticket) {
    if (!audio || audio.state === "closed") audio = new win.AudioContext();
    const ctx = audio;
    if (ctx.state === "suspended") await bounded(ctx.resume(), 1500);
    if (ctx.state !== "running") throw Error("Output unavailable.");
    let buffer;
    if (cue.tone.startsWith("my:")) {
      const url = "/api/alerts/sounds/" + encodeURIComponent(cue.tone.slice(3));
      const signal = AbortSignal.any([life.signal, AbortSignal.timeout(5000)]);
      const reply = await win.fetch(url, {signal, cache: "no-store", mode: "same-origin"});
      if (!reply.ok) throw Error("Missing clip.");
      buffer = await bounded(ctx.decodeAudioData(await reply.arrayBuffer()), 5000);
    } else buffer = cue.tone === "speech" ? speech(ctx) : synth(ctx, cue.tone);
    if (ticket !== generation) return;
    const gain = ctx.createGain();
    gain.gain.value = cue.level / 100;
    gain.connect(ctx.destination);
    const player = ctx.createBufferSource();
    player.buffer = buffer;
    player.connect(gain);
    playing = player;
    try {
      await bounded(new Promise(resolve => {
        player.onended = resolve;
        player.start(0, 0, Math.min(buffer.duration, 6));
      }), 7500);
    } finally {
      player.disconnect();
      gain.disconnect();
      playing = null;
    }
  }

  async function present(result, ticket) {
    report.replaceChildren();
    if (result.kind === "currentAudio") faults.replaceChildren();
    const queue = [];
    for (const cue of result.cues) {
      const title = cue.label + " · " + (cue.tone === "speech" ? "Speech · Uh-oh" : cue.tone);
      const line = add(cue.critical ? faults : report, "p", title + " · " + (cue.reason || "Queued"));
      if (!cue.reason) {
        queue.push({cue, line, title});
        waiting.set(line, title);
      }
    }
    queue.sort((a, b) => Number(b.cue.critical) - Number(a.cue.critical));
    status.textContent = result.cues.length ? "Visual notices shown." : "No current notices.";
    for (const {cue, line, title} of queue) {
      for (let attempt = 0; attempt < 2; attempt++) {
        if (generation !== ticket) return;
        line.textContent = title + (attempt ? " · Retrying" : " · Playing");
        try {
          await play(cue, ticket);
          if (generation === ticket) line.textContent = title + " · Played at " + cue.level + "%";
          break;
        } catch {
          if (generation === ticket && attempt) {
            line.textContent = title + " · Sound failed twice. Check the clip and audio output.";
          }
        }
      }
      waiting.delete(line);
    }
  }

  async function run(key) {
    if (busy || actions.get(key).disabled) return;
    const ticket = ++generation;
    const current = context;
    busy = true;
    refresh();
    const confirmation = WorkspaceRoutes.confirmationSignal(doc);
    const cancelled = "Refused or cancelled. Load alert audio to check saved choices.";
    status.textContent = "Checking audio…";
    try {
      let request = {};
      if (key === "preview" || key === "save") {
        request = {stamp: state.stamp, category: category.value, choice: choice.value,
          muted: muted.checked, level: Number(level.value), enabled: enabled.checked,
          volume: volume.value, survey: survey.checked};
        if (key === "preview") request.source = source.value;
        else {
          const latest = await current.attempt("alertAudio.load", {});
          if (ticket !== generation) return;
          if (latest.state !== "done") throw Error("Cannot check saved audio. Load it again.");
          const saved = latest.result;
          const categoryRow = data => data.categories.find(row => row.category === request.category);
          const before = categoryRow(state), after = categoryRow(saved);
          if (!after) throw Error("Audio categories changed. Load them again.");
          for (const field of ["enabled", "volume", "survey"]) {
            if (request[field] === state[field]) request[field] = saved[field];
          }
          for (const field of ["choice", "muted", "level"]) {
            if (request[field] === before[field]) request[field] = after[field];
          }
          request.stamp = saved.stamp;
        }
      } else if (key === "add") request = await importClip();
      else if (key === "remove") request = {stamp: state.stamp, clip: clip.value};
      if (ticket !== generation) return;
      if (confirmation.aborted) {
        status.textContent = cancelled;
        return;
      }
      const reply = await current.attempt("alertAudio." + key, request);
      if (ticket !== generation) return;
      if (reply.state !== "done") {
        status.textContent = reply.state === "unknown" ? "Outcome unknown. Load alert audio to verify." : cancelled;
      } else if (reply.result.cues) await present(reply.result, ticket);
      else draw(reply.result, key);
    } catch (error) {
      if (ticket === generation) status.textContent = error.message;
    } finally {
      busy = false;
      refresh();
      if (doc.activeElement === doc.body && panel.isConnected) {
        (actions.get(key).disabled ? actions.get("load") : actions.get(key)).focus();
      }
    }
  }

  function invalidate() {
    generation++;
    playing?.stop();
    if (busy) {
      context.emit("cancelConfirmation");
      for (const [line, title] of waiting) line.textContent = title + " · Cancelled";
      waiting.clear();
    }
  }

  editor.onchange = event => {
    invalidate();
    if (event.target === category) showCategory();
    describe();
    status.textContent = "Preview uses these choices. Current notices use saved settings.";
  };
  refresh();
  return {
    update(next) {
      invalidate();
      context = next;
      editor.hidden = true;
      status.textContent = "Workspace changed. Load alert audio again.";
      refresh();
    },
    unmount() {
      invalidate();
      life.abort();
      audio?.close();
      panel.remove();
    }
  };
});
