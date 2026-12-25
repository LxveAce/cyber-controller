(function (browser) {
  "use strict";

  function empty() {
    return { current: null, waiting: [] };
  }

  function rank(a, b) {
    const urgent = row => Number(row.category === "axon" || row.category === "mine");
    return urgent(b) - urgent(a) || b.priority - a.priority;
  }

  function combine(a, b) {
    const kinds = { ...a.kinds };
    for (const [key, n] of Object.entries(b.kinds)) kinds[key] = (kinds[key] || 0) + n;
    const peaks = [a.rssi_peak, b.rssi_peak].filter(Number.isFinite);
    return { ...a, count: a.count + b.count, ids: a.ids.concat(b.ids), kinds,
      rssi_peak: peaks.length ? Math.max(...peaks) : null };
  }

  function show(row, waiting, now) {
    const hold = row.category === "axon" && Object.keys(row.kinds).length === 1 ? 10000 : 6000;
    return { current: { ...row, started: now, until: now + hold }, waiting };
  }

  function tick(state, now) {
    const { current, waiting } = state;
    if (!current) return state;
    if (now >= current.until) return waiting.length ? show(waiting.reduce(combine), [], now) : empty();
    if (waiting.length && now >= current.started + 3000 && rank(waiting[0], current) <= 0) {
      return show(waiting[0], waiting.slice(1), now);
    }
    return state;
  }

  function present(state, row, now) {
    const { current, waiting } = tick(state, now);
    const notice = { category: row.category, label: row.label || row.category, priority: row.priority || 0,
      rssi_peak: row.rssi_peak, ids: [row.id], count: 1, kinds: { [row.category]: 1 } };
    if (notice.category === current?.category) {
      const until = Math.min(current.started + 12000, current.until + 3000);
      return { current: { ...combine(current, notice), until }, waiting };
    }
    if (!current || rank(notice, current) < 0) return show(notice, waiting, now);
    const next = waiting.slice();
    const i = next.findIndex(item => item.category === notice.category);
    if (i >= 0) next[i] = combine(next[i], notice);
    else next.push(notice);
    return tick({ current, waiting: next.sort(rank).slice(0, 3) }, now);
  }

  // Each note gives starting Hz, duration in ms, and optional ending Hz.
  const recipes = {
    siren: [[750, 1700, 1700], [1700, 1700, 750]],
    yelp: Array(4).fill([[650, 170, 1650], [1650, 170, 650]]).flat(),
    chirp: [[2000, 55, 3400], [0, 45], [2000, 55, 3400], [0, 45], [3300, 180, 1900]],
    caw: [[495, 270, 365], [0, 155], [470, 310, 330]],
    shutter: [[0, 10], [0, 35], [0, 14], [700, 320, 2600]],
    ping: [[2093, 180], [2637, 320]],
    blip: [[880, 50], [0, 35], [1320, 70]],
    scream: [[300, 1700, 440]],
    hilo: Array(3).fill([[932, 220], [698, 220]]).flat(),
    sonar: [[1340, 520, 1318], [1318, 430], [1318, 380]],
    laser: Array(3).fill([3300, 150, 420]),
    owl: [[585, 240, 540], [0, 140], [585, 180, 540], [0, 70], [585, 310, 540]],
    horn: [[185, 1150]],
    whistle: [[1230, 200, 2390], [2390, 330, 1600]],
    oolala: [[330, 230, 523], [440, 150], [392, 300, 330]],
    powerup: [[392, 70], [523, 70], [659, 70], [784, 200]],
    arcade: [[988, 85], [740, 85], [494, 85], [1480, 180]],
    sprinter: [[440, 90], [0, 55], [440, 90], [0, 55], [880, 230]],
    boost: [[220, 100, 440], [330, 100, 660], [440, 190, 1320]],
    beacon: [[1175, 250], [0, 200], [1175, 250]],
    wrist: [[1760, 60], [0, 40], [1760, 60]]
  };
  const tones = Object.keys(recipes);
  const defaults = new Map([["axon", "siren"], ["flock", "caw"], ["glasses", "ping"], ["adult", "oolala"]]);
  const defaultTone = kind => defaults.get(kind) || "blip";
  const shares = { high: 1, kinda: 0.70, medium: 0.45, low: 0.20, off: 0 };
  const amplitude = volume => 0.95 * Math.pow(shares[volume] ?? shares.medium, 1 / 0.6);
  const validTone = tone => tones.includes(tone) ||
    typeof tone === "string" && /^my:(?![.\s])[^/\\:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]{1,48}$/u.test(tone);

  function synth(context, tone) {
    const rate = 22050;
    const frames = ms => Math.round(ms * rate / 1000);
    const notes = recipes[tone];
    const buffer = context.createBuffer(1, notes.reduce((n, note) => n + frames(note[1]), 0), rate);
    const samples = buffer.getChannelData(0);
    let offset = 0;
    for (const [hz, ms, end = hz] of notes) {
      const length = frames(ms);
      let phase = 0;
      for (let i = 0; i < length; i++) {
        const t = i / length;
        phase += 2 * Math.PI * (hz + (end - hz) * t) / rate;
        let sample = Math.sin(phase);
        if (tone === "shutter" && ms < 20) sample = 2 * Math.random() - 1;
        if (tone === "yelp") sample = 2 * Math.asin(sample) / Math.PI;
        if (["horn", "oolala", "caw", "scream"].includes(tone)) sample = (sample + 0.5 * Math.sin(3 * phase)) / 1.5;
        if (tone === "sonar" || tone === "ping") sample *= Math.exp(-3 * t);
        samples[offset++] = sample * Math.min(1, i / 80, (length - i - 1) / 180);
      }
    }
    return buffer;
  }

  async function clip(context, name) {
    const response = await browser.fetch("/api/alerts/sounds/" + encodeURIComponent(name), { mode: "same-origin" });
    if (!response.ok) throw new Error("Sound unavailable.");
    const audio = await context.decodeAudioData(await response.arrayBuffer());
    const rate = audio.sampleRate;
    const mono = context.createBuffer(1, Math.min(audio.length, 6 * rate), rate);
    const data = mono.getChannelData(0);
    const left = audio.getChannelData(0);
    const right = audio.numberOfChannels > 1 ? audio.getChannelData(1) : left;
    let peak = 0;
    for (let i = 0; i < data.length; i++) {
      data[i] = (left[i] + right[i]) / 2;
      peak = Math.max(peak, Math.abs(data[i]));
    }
    if (!peak) throw new Error("Silent clip.");
    const fade = Math.min(rate / 100, data.length / 2);
    for (let i = 0; i < data.length; i++) {
      data[i] *= Math.min(1, i / fade, (data.length - i - 1) / fade) / peak;
    }
    return mono;
  }

  if (!browser) {
    module.exports = { empty, present, tick, dismiss: empty, tones, defaultTone, amplitude, synth };
    return;
  }

  const root = document.getElementById("field-banner-root");
  if (!root) return;
  const lastTone = new Map();
  const soundWarning = "Sound unavailable. Try a preview in Preferences.";
  let prefs = {}, state = empty(), quietUntil = 0;
  let context, playing, generation = 0, previewing = false;
  let failures = 0, retryAt = 0;
  let cursor = null, session = "", timer, version = 0;
  let gracePage, graceUntil = 0, warning = "";

  function hush() {
    generation++;
    if (playing) playing.stop();
    playing = null;
    previewing = false;
  }

  async function play(tone, volume, preview) {
    if (quietUntil > Date.now()) throw new Error("End quiet mode to play a sound.");
    if (prefs.tones === false || tone === "silent") throw new Error("Alert sounds are off.");
    if (!amplitude(volume)) throw new Error("Turn up alert volume to play a sound.");
    if (!validTone(tone)) throw new Error("Choose an available sound.");
    if (previewing && !preview) return;
    if (!browser.AudioContext) throw new Error("Audio is unavailable in this browser.");
    hush();
    const ticket = generation;
    previewing = preview;
    try {
      if (!context) context = new browser.AudioContext({ sampleRate: 22050 });
      if (context.state === "suspended") {
        if (!preview && !browser.navigator.userActivation?.hasBeenActive) throw new Error("Audio needs interaction.");
        await context.resume();
      }
      if (ticket !== generation) return;
      const buffer = tones.includes(tone) ? synth(context, tone) : await clip(context, tone.slice(3));
      if (ticket !== generation) return;
      const gain = context.createGain();
      gain.gain.value = amplitude(volume);
      gain.connect(context.destination);
      playing = context.createBufferSource();
      playing.buffer = buffer;
      playing.connect(gain);
      playing.onended = () => {
        gain.disconnect();
        if (ticket === generation) {
          playing = null;
          previewing = false;
        }
      };
      playing.start();
      failures = retryAt = 0;
    } catch (error) {
      if (ticket === generation) previewing = false;
      throw error;
    }
  }

  function announce(row) {
    if (!row || (prefs.mute || []).includes(row.category) || prefs.tones === false || !amplitude(prefs.volume)) return;
    const tone = prefs.sounds?.[row.category];
    if (tone === "silent" || previewing || Date.now() - lastTone.get(row.category) < 4000) return;
    if (Date.now() < retryAt) {
      warning = soundWarning;
      return;
    }
    lastTone.set(row.category, Date.now());
    play(validTone(tone) ? tone : defaultTone(row.category), prefs.volume, false).catch(() => {
      if (state.current?.ids[0] === row.ids[0]) {
        warning = soundWarning;
        retryAt = Date.now() + [2000, 10000, 60000][Math.min(failures++, 2)];
        render();
      }
    });
  }

  async function request(path, data) {
    const options = data ? { method: "POST", headers: {
      "Content-Type": "application/json", "X-CSRF-Token": browser.CSRF_TOKEN
    }, body: JSON.stringify(data) } : {};
    const response = await browser.fetch("/api/alerts/" + path, options);
    if (!response.ok) throw new Error("Could not update alerts.");
    return response.json();
  }

  function openFeed() {
    document.getElementById("railtab-alerts").click();
    document.getElementById("subtab-alerts-feed").click();
  }

  const page = () => document.querySelector(".view.on .sub.on") || document.querySelector(".view.on");
  const modal = () => document.querySelector('dialog[open], [aria-modal="true"]:not([hidden])');
  const quiet = () => quietUntil > Date.now();

  function render() {
    const row = state.current;
    const remaining = Math.ceil((quietUntil - Date.now()) / 1000);
    if (document.hidden || modal() || document.querySelector("#view-alerts.on #subpanel-alerts-feed.on")
        || (!row && !quiet() && !warning)) {
      root.replaceChildren();
      return;
    }
    const bar = document.createElement("div");
    bar.className = "alert-banner";
    bar.classList.toggle("is-top", prefs.placement === "top");
    bar.classList.toggle("is-quiet", quiet());
    function add(tag, text, action) {
      const el = document.createElement(tag);
      el.textContent = text;
      if (action) el.addEventListener("click", action);
      bar.appendChild(el);
      return el;
    }
    if (quiet()) {
      const time = "Quiet " + Math.floor(remaining / 60) + ":" + String(remaining % 60).padStart(2, "0");
      if (!warning && root.firstChild?.className === bar.className && root.firstChild.children.length === 2) {
        root.firstChild.firstChild.textContent = time;
        return;
      }
      add("strong", time).setAttribute("role", "timer");
      add("button", "Resume", toggleQuiet);
    } else if (row) {
      const kinds = Object.entries(row.kinds);
      add("strong", kinds.length > 1 ? row.count + " alerts" : row.label + (row.count > 1 ? " × " + row.count : ""));
      if (kinds.length > 1) add("span", kinds.map(([kind, n]) => n + " " + kind).join(", "));
      if (Number.isFinite(row.rssi_peak)) add("span", row.rssi_peak + " dBm");
      add("button", "View alerts", openFeed);
      add("button", "Quiet 10 min", toggleQuiet);
      add("button", "Dismiss", dismiss);
    }
    if (warning) {
      add("span", warning).className = "field-warn";
      if (!row) add("button", "Close", () => { warning = ""; render(); });
    }
    if (bar.textContent !== root.textContent || bar.className !== root.firstChild?.className) {
      root.replaceChildren(bar);
    }
  }

  function fail() {
    warning = "Could not update alerts.";
    render();
  }

  function grace() {
    gracePage = page();
    graceUntil = Date.now() + 1000;
  }

  async function dismiss() {
    if (!state.current) return;
    const notices = [state.current, ...state.waiting];
    grace();
    state = empty();
    warning = "";
    hush();
    render();
    for (const id of notices.flatMap(row => row.ids)) {
      await request(encodeURIComponent(id) + "/dismiss", {}).catch(fail);
    }
  }

  function applyQuiet(data) {
    const temporary = data.temporary_quiet ?? data.quiet;
    quietUntil = temporary ? Date.now() + data.quiet_seconds * 1000 : 0;
    if (temporary || data.quiet_hours_until) {
      if (temporary || !previewing) hush();
      state = empty();
      warning = "";
    }
  }

  async function setQuiet(value) {
    const data = await request("quiet", { quiet: value });
    applyQuiet(data);
    refresh();
    return data;
  }

  function toggleQuiet() {
    setQuiet(!quiet()).catch(fail);
  }

  async function refresh() {
    clearTimeout(timer);
    const pending = ++version;
    render();
    if (document.hidden) return;
    try {
      const query = new URLSearchParams({ cursor: cursor || 0, session_id: session });
      const data = await request("feed?" + query);
      if (pending !== version) return;
      const now = Date.now();
      prefs = data.prefs;
      applyQuiet(data);
      if (session !== (data.session_id || "") || prefs.enabled === false) {
        state = empty();
        warning = "";
        lastTone.clear();
        if (!previewing) hush();
      }
      const previous = state.current;
      state = tick(state, now);
      if (cursor !== null && !quiet() && !data.quiet_hours_until && prefs.enabled !== false) {
        for (const row of data.rows) {
          if (row.state === "new") state = present(state, row, now);
        }
      }
      cursor = data.next_cursor;
      session = data.session_id || "";
      if (previous && !state.current) grace();
      if (previous?.ids[0] !== state.current?.ids[0]) {
        warning = "";
        announce(state.current);
      }
    } catch {
      if (pending !== version) return;
      state = tick(state, Date.now());
      if (!state.current && warning === soundWarning) warning = "";
    }
    render();
    timer = setTimeout(refresh, 1000);
  }

  function syncVisibility() {
    if (document.hidden) {
      state = empty();
      warning = "";
      cursor = null;
      hush();
    }
    refresh();
  }

  document.addEventListener("keydown", event => {
    if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey || modal() ||
        event.isComposing || event.target.closest?.("input, textarea, select, [contenteditable], [role=textbox]")) return;
    const key = event.key.toLowerCase();
    if (key === "backspace" || key === "delete") {
      if (state.current && root.firstChild) dismiss();
      else if (Date.now() >= graceUntil || page() !== gracePage) return;
    } else if (key === "q" && !event.repeat) toggleQuiet();
    else if (key === "a" && !event.repeat && !document.querySelector("#view-alerts.on #subpanel-alerts-prefs.on")) openFeed();
    else return;
    event.preventDefault();
  });
  browser.CCAlertBanner = {
    tones, defaultTone, preview: (tone, volume) => play(tone, volume, true),
    setQuiet, dismiss, refresh, syncVisibility
  };
  document.addEventListener("visibilitychange", syncVisibility);
  refresh();
})(typeof window === "undefined" ? null : window);
