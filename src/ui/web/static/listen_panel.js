(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  const doc = root.document;
  const panel = doc.getElementById("listen-root");
  if (!panel) return;
  const listen = root.CCListen = factory().mount(doc, panel, {
    visible: () => !doc.hidden && !!doc.querySelector("#view-radio.on #subpanel-radio-listen.on"),
    fetch: (path, options) => root.fetch(path, options),
    csrf: () => root.CSRF_TOKEN || "",
    storage: () => root.localStorage,
    audio: root.AudioContext && (() => new root.AudioContext()),
    confirm: message => root.confirm(message),
    setTimeout: (fn, ms) => root.setTimeout(fn, ms),
    clearTimeout: id => root.clearTimeout(id),
  });
  doc.addEventListener("keydown", listen.keydown);
  doc.addEventListener("visibilitychange", listen.syncVisibility);
  root.addEventListener("pagehide", listen.close);
  root.addEventListener("pageshow", listen.syncVisibility);
  listen.syncVisibility();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const API = "/api/sdr/listen";
  const LIBRARY = "/api/sdr/recordings";
  const MODES = ["am", "nfm", "wfm"];
  const STEPS = [5000, 8333, 12500, 25000, 100000, 200000, 1000000];
  const GAINS = ["auto", 0, 7.7, 14.4, 19.7, 25.4, 29.7, 33.8, 37.2, 40.2, 44.5, 49.6];
  const VOLUMES = [0.25, 0.6, 1];
  const mhz = hz => (hz / 1e6).toFixed(5).replace(/0{1,2}$/, "");
  const clock = seconds => Math.floor(seconds / 60) + ":" + String(Math.floor(seconds % 60)).padStart(2, "0");

  function fromPreset(preset) {
    return { band: preset.key, freq_hz: preset.start_hz, mode: preset.mode.toLowerCase(),
      step_hz: Math.round(preset.step_hz) };
  }

  function contains(preset, hz) {
    return preset.channels_hz ? preset.channels_hz.includes(hz) : hz >= preset.low_hz && hz <= preset.high_hz;
  }

  function bandLabels(hz, plan) {
    const titles = new Set();
    for (const use of [...plan.presets, ...(plan.label_ranges || [])]) {
      if (contains(use, hz)) titles.add(use.title);
    }
    return [...titles];
  }

  function direct(text, plan) {
    const number = text.trim().replace(",", ".");
    const value = Number(number);
    if (number.length > 10 || !/^\d+(\.\d*)?$/.test(number) || value < 24 || value > 1766) {
      throw new Error("Enter 24 to 1766 MHz using up to 10 characters.");
    }
    return match(Math.round(value * 1e6), plan);
  }

  function match(freq_hz, plan) {
    const value = freq_hz / 1e6;
    const preset = plan.presets.find(p => p.step_hz && contains(p, freq_hz)) ||
      plan.presets.find(p => p.channels_hz?.length > 1 && contains(p, freq_hz));
    if (preset) return { ...fromPreset(preset), freq_hz };
    const fm = plan.presets.find(p => p.key === "fm");
    const air = (value >= 108 && value < 137) || (value >= 225 && value < 400);
    const broadcast = plan.country === "JP" ? value >= 76 && value <= 95 : value >= 87.5 && value < 108;
    return { freq_hz, band: "", mode: air ? "am" : broadcast ? "wfm" : "nfm",
      step_hz: air ? 25000 : broadcast ? fm.step_hz : 12500 };
  }

  function restore(plan, saved) {
    const prefs = { ...plan.defaults, ...saved };
    const hz = prefs.freq_hz;
    const initial = fromPreset(plan.presets.find(p => p.key === "fm") || plan.presets[0]);
    const tuning = Number.isInteger(hz) && hz >= 24e6 && hz <= 1766e6
      ? match(hz, plan) : initial;
    if (hz === tuning.freq_hz) {
      const preset = plan.presets.find(p => p.key === prefs.band && contains(p, hz));
      if (preset) Object.assign(tuning, fromPreset(preset), { freq_hz: hz });
      else if (prefs.band !== undefined) {
        tuning.band = "";
        if (!tuning.step_hz) tuning.step_hz = 12500;
      }
      if (MODES.includes(prefs.mode)) tuning.mode = prefs.mode;
      const sameRegion = !prefs.country || prefs.country === plan.country;
      if (sameRegion && STEPS.includes(prefs.step_hz) && !preset?.channels_hz && preset?.key !== "guard") {
        tuning.step_hz = prefs.step_hz;
      }
    }
    return { ...tuning, gain: GAINS.includes(prefs.gain) ? prefs.gain : "auto",
      volume: VOLUMES.includes(prefs.volume) ? prefs.volume : 0.6,
      squelch: Number.isInteger(prefs.squelch) && prefs.squelch >= 0 && prefs.squelch <= 9 ? prefs.squelch : 0 };
  }

  function channel(hz, preset, step) {
    if (preset?.channels_hz) {
      const index = preset.channels_hz.indexOf(hz);
      if (index >= 0) return "Channel " + (index + 1);
    }
    if (preset?.key === "marine") {
      for (const [first, last, base] of [[1, 28, 156050000], [60, 88, 156025000]]) {
        const n = first + (hz - base) / 50000;
        if (Number.isInteger(n) && n >= first && n <= last) return "Channel " + n;
      }
    }
    if (step === 8333 && hz >= 117975000 && hz <= 137000000) {
      const n = Math.round(hz * 3 / 25000);
      if (Math.abs(hz - n * 25000 / 3) <= 1) {
        return "Channel " + mhz(Math.floor(n / 3) * 25000 + (n % 3 + 1) * 5000);
      }
    }
    return "";
  }

  function playPCM(stream, bytes) {
    if (!bytes.byteLength) return;
    const { audio, output } = stream;
    const view = new DataView(bytes);
    const buffer = audio.createBuffer(1, view.byteLength / 2, 24000);
    const samples = buffer.getChannelData(0);
    for (let i = 0; i < samples.length; i++) samples[i] = view.getInt16(2 * i, true) / 32768;
    const source = audio.createBufferSource();
    source.buffer = buffer;
    source.connect(output);
    const start = Math.max(audio.currentTime + 0.04, stream.nextTime);
    source.start(start);
    stream.nextTime = start + buffer.duration;
  }

  function mount(doc, root, deps) {
    let current;
    let saved;
    try { saved = JSON.parse(deps.storage().getItem("cc.listen")); } catch (_) {}
    function close() {
      current?.close();
      current = null;
    }
    function syncVisibility() {
      if (!deps.visible()) close();
      else if (!current) current = open();
    }

    async function request(path, body, method = "POST") {
      const response = await deps.fetch(path, body ? {
        method, headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf() },
        body: JSON.stringify(body), keepalive: path.endsWith("/stop"),
      } : {});
      if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.message || error.error || "Listen request failed.");
      }
      return response;
    }
    const get = async path => (await request(path)).json();

    function open() {
      let closed = false, busy = false;
      let plan, prefs, stream;
      let page = 0;
      const el = (tag, text, cls) => {
        const node = doc.createElement(tag);
        if (text != null) node.textContent = text;
        if (cls) node.className = cls;
        return node;
      };
      function row(...children) {
        const group = el("div", null, "field-row");
        group.append(...children);
        return group;
      }
      function label(title, control) {
        const wrapper = el("label", title + " ");
        wrapper.append(control);
        return wrapper;
      }
      function button(title, action) {
        const node = el("button", title);
        node.type = "button";
        node.addEventListener("click", () => run(action));
        return node;
      }
      function select(values, title = String) {
        const node = el("select");
        for (const value of values) {
          const option = el("option", title(value));
          option.value = String(value);
          node.append(option);
        }
        return node;
      }

      const notice = el("div", null, "field-card");
      const controls = el("fieldset", null, "field-card");
      const library = el("div", null, "field-card");
      const problem = el("div", "", "field-warn");
      problem.setAttribute("role", "alert");
      const status = el("div", "Stopped", "field-state");
      status.setAttribute("role", "status");
      const signal = el("meter", null, "field-meter");
      signal.max = 100;
      signal.setAttribute("aria-label", "Audio level");
      const level = el("div", "", "field-state");
      const heading = el("h3");
      const uses = el("div", "", "field-state");
      uses.setAttribute("role", "status");
      const warning = el("div", "", "field-warn");
      const actual = el("div", "", "field-state");
      const active = el("div", "", "field-warn");
      const preset = select([""], () => "Free tuning");
      const country = el("input");
      country.size = country.maxLength = 2;
      const mode = select(MODES, m => m.toUpperCase());
      const step = select([0, ...STEPS], s => s ? s / 1000 + " kHz" : "Fixed");
      step.children[0].disabled = true;
      const gain = select(GAINS, g => g === "auto" ? "Automatic" : g + " dB");
      const volume = select(VOLUMES, v => ["Low", "Medium", "High"][VOLUMES.indexOf(v)]);
      const squelch = select(Array.from({ length: 10 }, (_, i) => i));
      const frequency = el("input");
      frequency.inputMode = "decimal";
      frequency.maxLength = 10;
      frequency.size = 10;
      const play = button("Play", () => stream ? stop() : start());
      const record = button("Record", toggleRecord);
      const down = button("− Step", () => move(-1));
      const up = button("+ Step", () => move(1));
      const tune = button("Tune", enter);
      const refresh = button("Refresh", () => recordings(0));
      const list = el("div");
      const accept = button("I understand · Listen", () => {
        remember();
        reveal();
        return start();
      });
      notice.append(el("h3", "Receive only"), el("p",
        "Check local restrictions before listening, recording or sharing radio audio. Recordings stay on this computer."),
        accept);
      const help = el("details");
      help.append(el("summary", "Keyboard shortcuts"), el("p",
        "Enter plays or stops. Z / C step. F / X adjust squelch. P selects a preset. M cycles modes. " +
        "S, G and V select step, gain and volume. R records. L opens recordings. " +
        "D asks to delete the focused recording. O or a digit enters MHz. Esc stops."));
      controls.append(heading, uses, row(play, record, status), signal, level, actual, warning,
        row(label("Country", country), label("Preset", preset), down, up, label("Step", step)),
        row(label("MHz", frequency), tune, label("Mode", mode)),
        row(label("Gain", gain), label("Squelch", squelch), label("Volume", volume)), help);
      library.append(row(el("h3", "Local recordings"), refresh), active, list);
      root.replaceChildren(problem, notice, controls, library);
      controls.hidden = library.hidden = true;
      accept.disabled = true;

      function remember() {
        saved = { ...prefs, country: plan.country, acknowledged: true };
        try { deps.storage().setItem("cc.listen", JSON.stringify(saved)); }
        catch (_) { problem.textContent = "This browser cannot save listening preferences."; }
      }

      function setPlan(data) {
        plan = data;
        preset.replaceChildren(preset.children[0]);
        for (const p of plan.presets) {
          const option = el("option", p.title);
          option.value = p.key;
          preset.append(option);
        }
      }

      function render() {
        const band = plan.presets.find(p => p.key === prefs.band);
        const hz = prefs.freq_hz;
        heading.textContent = [band?.title || "Free tuning", mhz(hz) + " MHz", prefs.mode.toUpperCase(),
          channel(hz, band, prefs.step_hz)].filter(Boolean).join(" · ");
        const labels = bandLabels(hz, plan);
        uses.textContent = labels.length ? "Band uses · " + labels.join(" · ") : "No matching band use";
        country.value = plan.country;
        preset.value = prefs.band;
        for (const [node, value] of [[mode, prefs.mode], [step, prefs.step_hz], [squelch, prefs.squelch],
          [gain, prefs.gain], [volume, prefs.volume]]) node.value = String(value);
        play.textContent = stream ? "Stop" : "Play";
        play.disabled = !!stream?.stopping;
        record.textContent = stream?.since ? "Stop recording" : "Record";
        record.disabled = !stream?.id || !stream.received || !!stream.finishing;
        const locked = !!(stream?.since || stream?.finishing || stream?.file || stream?.stopping);
        for (const node of [country, preset, frequency, tune, mode, gain]) node.disabled = locked;
        down.disabled = up.disabled = locked || band?.key === "guard";
        step.disabled = locked || !prefs.step_hz;
        squelch.disabled = prefs.mode === "wfm" || !!stream?.file;
        signal.low = squelch.disabled ? 0 : prefs.squelch * 10;
        if (!stream) {
          signal.value = 0;
          level.textContent = actual.textContent = active.textContent = "";
          status.textContent = "Stopped";
        }
      }

      async function run(action) {
        if (closed || busy) return;
        busy = controls.disabled = true;
        problem.textContent = "";
        try { await action(); }
        catch (error) { problem.textContent = error.message; }
        finally {
          busy = controls.disabled = false;
          if (prefs) render();
          if (!closed && action === enter) (frequency.value ? frequency : play).focus();
        }
      }

      function reveal() {
        notice.hidden = true;
        controls.hidden = library.hidden = false;
        render();
        recordings(0);
      }

      async function recordings(cursor) {
        try {
          const result = await get(LIBRARY + "?cursor=" + cursor + "&limit=25");
          if (closed) return;
          if (!result.rows.length && cursor) return recordings(0);
          page = cursor;
          const table = el("table", null, "field-table");
          const header = el("tr");
          for (const title of ["Recording", "Duration", "Size", "Actions"]) header.append(el("th", title));
          table.append(header);
          for (const item of result.rows) {
            const tr = el("tr");
            const actions = el("td");
            const playFile = button("Play WAV", () => {
              if (stream) throw new Error("Stop playback first.");
              return start(item.name);
            });
            const remove = button("Delete", async () => {
              if (stream?.file === item.name) throw new Error("Stop this recording before deleting it.");
              if (!deps.confirm("Delete " + item.name + " from this computer?")) return;
              await request(LIBRARY + "/" + encodeURIComponent(item.name), { confirm: true }, "DELETE");
              await recordings(page);
            });
            tr.addEventListener("keydown", event => {
              if (event.key.toLowerCase() === "d" && !event.ctrlKey && !event.altKey && !event.metaKey) {
                event.preventDefault();
                remove.click();
              }
            });
            actions.append(row(playFile, remove));
            tr.append(el("td", item.name), el("td", clock(item.seconds)),
              el("td", Math.ceil(item.bytes / 1024) + " KiB"), actions);
            table.append(tr);
          }
          list.replaceChildren(result.rows.length ? table : el("p", "No finished recordings.", "field-note"));
          if (cursor) list.append(button("Previous", () => recordings(Math.max(0, cursor - 25))));
          if (result.next_cursor < result.total) list.append(button("Next", () => recordings(result.next_cursor)));
        } catch (error) { list.textContent = error.message; }
      }

      function connect(s) {
        s.output?.disconnect();
        s.output = s.audio.createGain();
        s.output.gain.value = prefs.volume;
        s.output.connect(s.audio.destination);
        s.nextTime = 0;
      }

      async function start(file, automatic = false) {
        if (closed) return;
        if (!file && !plan.available) throw new Error("Listening is not available.");
        if (!deps.audio) throw new Error("Web Audio is unavailable.");
        const s = stream = { audio: deps.audio(), cursor: 0, file, received: false };
        status.textContent = "Starting…";
        warning.textContent = "";
        try {
          if (s.audio.state === "suspended" && !automatic) await s.audio.resume();
          if (closed) return;
          if (s.audio.state !== "running") throw new Error("Press Play to enable browser audio.");
          connect(s);
          if (file) {
            const wav = await request(LIBRARY + "/" + encodeURIComponent(file));
            const buffer = await s.audio.decodeAudioData(await wav.arrayBuffer());
            if (closed) return;
            const source = s.audio.createBufferSource();
            source.buffer = buffer;
            source.connect(s.output);
            source.onended = () => { if (stream === s) stop(); };
            source.start();
            status.textContent = "Playing " + file;
            return;
          }
          const { rows } = await get(API + "/state?receivers=1");
          if (closed) return;
          const receiver = rows.find(r => r.index === 0) || rows[0];
          if (!receiver) throw new Error("No RTL-SDR receiver found.");
          const { freq_hz, mode, squelch, gain } = prefs;
          const result = await (await request(API, { receiver_id: receiver.id, acknowledged: true,
            freq_hz, mode, squelch, gain })).json();
          s.id = result.id;
          s.path = API + "/" + encodeURIComponent(s.id);
          if (closed) return request(s.path + "/stop", {});
          s.label = receiver.label + (result.ppm ? " · " + result.ppm + " ppm" : "");
          actual.textContent = s.label;
          poll(s);
          updateStatus(s);
        } catch (error) {
          if (stream === s) await stop();
          throw error;
        }
      }

      async function stop() {
        const s = stream;
        if (!s) return;
        stream = null;
        deps.clearTimeout(s.timer);
        deps.clearTimeout(s.statusTimer);
        if (s.stopping) return;
        s.audio.close();
        render();
        if (s.id) {
          status.textContent = "Stopping…";
          const response = await request(s.path + "/stop", {});
          if (closed) return;
          const result = await response.json();
          if (response.status === 202) {
            stream = s;
            s.stopping = true;
            s.received = false;
            status.textContent = result.progress;
            render();
            updateStatus(s);
            return;
          }
          status.textContent = "Stopped";
          warning.textContent = result.file?.says || "";
          recordings(0);
        }
      }

      async function poll(s) {
        const output = s.output;
        const started = Date.now();
        try {
          const response = await request(s.path + "/pcm?cursor=" + s.cursor);
          const bytes = await response.arrayBuffer();
          if (s !== stream || output !== s.output || s.stopping) return;
          s.cursor = Number(response.headers.get("X-Next-Cursor"));
          const percent = Math.round(100 * Number(response.headers.get("X-Level")));
          const gate = response.headers.get("X-Gate") === "1";
          signal.value = percent;
          level.textContent = percent + "% · Gate " + (gate ? "open" : "closed") +
            (prefs.mode === "wfm" ? "" : " · Threshold " + prefs.squelch * 10 + "%");
          if (bytes.byteLength) {
            playPCM(s, bytes);
            if (!s.received) { s.received = true; render(); }
          }
          if (s.received) status.textContent = gate ? "Playing" : "Quiet";
          if (s.since) {
            const elapsed = Date.now() - s.since;
            active.textContent = (elapsed % 1000 < 500 ? "● " : "○ ") + "Recording " + clock(elapsed / 1000);
          }
        } catch (error) {
          if (s !== stream || output !== s.output || s.stopping) return;
          problem.textContent = error.message;
          await stop().catch(err => { warning.textContent = err.message; });
          return;
        } finally {
          if (s === stream && !s.stopping) s.timer = deps.setTimeout(() => poll(s), Math.max(0, 250 - (Date.now() - started)));
        }
      }

      async function updateStatus(s) {
        const before = s.since;
        try {
          const data = await get(API + "/state?id=" + encodeURIComponent(s.id));
          if (s !== stream) return;
          if (s.stopping && data.released && !data.finishing && !data.recording) {
            stream = null;
            render();
            warning.textContent = data.file?.says || data.warning || "";
            recordings(0);
            return;
          }
          warning.textContent = data.warning || "";
          actual.textContent = s.label + (data.gain == null ? "" :
            " · Gain " + (data.gain === "auto" ? "automatic" : data.gain + " dB"));
          if (!s.received) status.textContent = data.progress;
          if (s.since === before && (s.since || s.finishing) && !data.recording && !data.finishing) {
            s.since = null;
            s.record = null;
            s.finishing = false;
            active.textContent = "";
            render();
            recordings(0);
          }
        } catch (error) {
          if (s === stream) warning.textContent = error.message;
        }
        if (s === stream) s.statusTimer = deps.setTimeout(() => updateStatus(s), 2000);
      }

      async function toggleRecord() {
        const s = stream;
        const on = !s.since;
        const reply = await request(s.path + "/record", on ? { on, acknowledged: true } :
          { on, record: s.record ?? null });
        const result = await reply.json();
        if (s !== stream) return;
        s.record = on ? result.record : null;
        s.since = on ? Date.now() : null;
        s.finishing = !on;
        active.textContent = on ? "● Recording 0:00" : "Finishing recording…";
      }

      async function change(patch) {
        const next = { ...prefs, ...patch };
        const s = stream;
        const restart = s && (prefs.mode !== next.mode || prefs.gain !== next.gain);
        if (s?.stopping) return;
        if (restart) {
          await stop();
          if (stream?.stopping) return;
        }
        else if (s?.id && (next.freq_hz !== prefs.freq_hz || next.squelch !== prefs.squelch)) {
          const retune = next.freq_hz !== prefs.freq_hz;
          if (retune) status.textContent = "Tuning…";
          await request(s.path + "/tune", retune ?
            { freq_hz: next.freq_hz, acknowledged: true, record: s.record ?? null } :
            { squelch: next.squelch });
          if (s !== stream) return;
          if (retune) {
            s.received = false;
            connect(s);
          }
        }
        if (closed) return;
        prefs = next;
        remember();
        if (stream) stream.output.gain.value = prefs.volume;
        if (restart) await start();
      }

      async function move(direction) {
        const { freq_hz, step_hz, band } = prefs;
        const query = new URLSearchParams({ freq_hz, step_hz, band, direction, country: plan.country });
        const result = await get(API + "/state?" + query);
        if (!closed) await change({ freq_hz: result.freq_hz });
      }
      async function enter() {
        await change(direct(frequency.value, plan));
        frequency.value = "";
      }
      async function changeCountry() {
        const code = country.value.trim();
        if (code.toUpperCase() === plan.country) return;
        const data = await get(API + "/state?country=" + encodeURIComponent(code));
        if (closed) return;
        setPlan(data);
        const band = plan.presets.find(p => p.key === prefs.band && contains(p, prefs.freq_hz));
        prefs.band = band ? band.key : "";
        prefs.step_hz = band ? Math.round(band.step_hz) : prefs.step_hz || 12500;
        remember();
      }
      country.addEventListener("change", () => run(changeCountry));
      preset.addEventListener("change", () => run(() => {
        const band = plan.presets.find(p => p.key === preset.value);
        return change(band ? fromPreset(band) : { band: "", step_hz: prefs.step_hz || 12500 });
      }));
      for (const [node, key] of [[mode, "mode"], [step, "step_hz"], [gain, "gain"],
        [squelch, "squelch"], [volume, "volume"]]) {
        node.addEventListener("change", () => run(() => change({
          [key]: node === mode || node.value === "auto" ? node.value : Number(node.value),
        })));
      }

      function keydown(event) {
        if (busy || !notice.hidden || event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
        const key = event.key.toLowerCase();
        if (event.target === country && key === "enter") run(changeCountry);
        else if (event.target === frequency) {
          if (key === "enter") tune.click();
          else if (key === "escape") { frequency.value = ""; play.focus(); }
          else return;
        } else if (/^(INPUT|SELECT|TEXTAREA)$/.test(event.target.tagName) || event.target.isContentEditable) return;
        else if (key === "enter" && event.target.tagName !== "BUTTON") play.click();
        else if (key === "escape" && stream) play.click();
        else if (key === "z" || key === "c") (key === "z" ? down : up).click();
        else if ((key === "f" || key === "x") && !squelch.disabled) {
          run(() => change({ squelch: Math.max(0, Math.min(9, prefs.squelch + (key === "f" ? 1 : -1))) }));
        } else if (key === "m" && !mode.disabled) {
          run(() => change({ mode: MODES[(MODES.indexOf(prefs.mode) + 1) % MODES.length] }));
        } else if (key === "r") record.click();
        else if (key === "l") { refresh.focus(); refresh.click(); }
        else if ((key === "o" || /^[0-9.,]$/.test(key)) && !frequency.disabled) {
          frequency.focus();
          frequency.value = key === "o" ? "" : key;
        } else if (["p", "s", "g", "v"].includes(key)) {
          ({ p: preset, s: step, g: gain, v: volume })[key].focus();
        } else return;
        event.preventDefault();
      }

      get(API + "/state").then(data => {
        if (closed) return;
        setPlan(data);
        prefs = restore(plan, saved);
        accept.disabled = false;
        if (saved?.acknowledged === true) {
          reveal();
          if (!saved.country || saved.country === plan.country) run(() => start(null, true));
        }
      }).catch(error => { problem.textContent = error.message; });

      return { keydown, close() {
        closed = true;
        stop().catch(error => { problem.textContent = error.message; });
      } };
    }
    return { syncVisibility, close, keydown: event => current?.keydown(event) };
  }

  return { mount, direct, channel, restore, bandLabels };
});
