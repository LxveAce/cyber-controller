(function (root) {
  "use strict";

  const players = new WeakMap();
  const soundKey = "workspace.drive.sounds";
  const tones = ["silent", "low", "high"];
  const storageKinds = new Set(["storage", "save_failed", "battery_failed", "evidence_failed", "start_failed"]);

  function mount(doc, receiptKey) {
    if (players.has(doc)) return players.get(doc);
    const win = doc.defaultView;
    const choices = {storage: "silent", position: "silent"};
    const listeners = new Set(), playing = new Set();
    let audio, instance, delayed, blocked = false, trusted = false, closed = false;
    let seen = new Set(), open = new Set(), message = "", temporary = !receiptKey;
    const enabled = () => Object.values(choices).some(value => value !== "silent");

    function load(key) {
      if (temporary) return null;
      try { return JSON.parse(win.sessionStorage.getItem(key)); }
      catch { temporary = true; return null; }
    }

    function save(key, value) {
      if (temporary) return;
      try { win.sessionStorage.setItem(key, JSON.stringify(value)); }
      catch { temporary = true; draw(); }
    }

    const saved = load(soundKey);
    if (saved?.session === receiptKey) {
      for (const key of Object.keys(choices)) {
        if (tones.includes(saved[key])) choices[key] = saved[key];
      }
    }

    function draw() {
      const words = [message];
      if (blocked) words.push("Sound unavailable. Warnings remain visible.");
      if (temporary) words.push("Sound choices will last only until the page reloads.");
      for (const fn of listeners) fn({choices: {...choices}, blocked, message: words.filter(Boolean).join(" ")});
    }

    function unavailable() {
      blocked = true;
      draw();
    }

    function enable() {
      if (closed || !trusted || !enabled() || audio?.state === "running" && !blocked) return;
      try {
        audio ??= new win.AudioContext();
        blocked = audio.state !== "running";
        draw();
        if (audio.state === "suspended") audio.resume().then(() => {
          blocked = audio.state !== "running";
          draw();
        }, unavailable);
      } catch { unavailable(); }
    }

    function play(channel) {
      const tone = choices[channel];
      if (closed || !trusted || tone === "silent") return;
      if (audio?.state !== "running") return unavailable();
      try {
        const oscillator = audio.createOscillator();
        const gain = audio.createGain();
        gain.gain.value = 0.05;
        oscillator.frequency.value = tone === "high" ? 880 : 440;
        oscillator.connect(gain);
        gain.connect(audio.destination);
        oscillator.onended = () => playing.delete(oscillator);
        oscillator.start();
        playing.add(oscillator);
        oscillator.stop(audio.currentTime + 0.18);
      } catch { unavailable(); }
    }

    function stop() {
      win.clearTimeout(delayed);
      for (const oscillator of playing) oscillator.stop();
      playing.clear();
      open.clear();
    }

    function accept(alerts, run) {
      if (closed) return;
      trusted = !!run && Array.isArray(alerts?.value);
      if (!trusted) return stop();
      const key = "workspace.faults." + receiptKey + "." + run;
      if (instance !== run) {
        stop();
        instance = run;
        const prior = load(key);
        seen = new Set(Array.isArray(prior) ? prior : []);
        enable();
      }
      const now = Date.now() / 1000;
      const present = new Set(), positions = [];
      let storage = false, changed = false;
      open.clear();
      for (const row of alerts.value) {
        present.add(row.id);
        if (row.state === "new") open.add(row.id);
        const age = now - row.at;
        if (!seen.has(row.id) && row.state === "new" && age <= 15) {
          if (row.kind === "fix_lost" && choices.position !== "silent") positions.push(row.id);
          if (storageKinds.has(row.kind) && choices.storage !== "silent") storage = true;
        }
        // Even a silent or blocked tab has received the occurrence.
        if (!seen.has(row.id)) { seen.add(row.id); changed = true; }
      }
      if (alerts.complete) for (const id of seen) {
        if (!present.has(id)) { seen.delete(id); changed = true; }
      }
      if (changed) save(key, [...seen]);
      if ((storage || positions.length) && audio?.state !== "running") return unavailable();
      if (storage) play("storage");
      if (positions.length) {
        win.clearTimeout(delayed);
        if (!storage) play("position");
        else delayed = win.setTimeout(() => {
          if (positions.some(id => open.has(id))) play("position");
        }, 250);
      }
    }

    doc.addEventListener("pointerdown", enable, true);
    doc.addEventListener("keydown", enable, true);
    const player = {
      choices: () => ({...choices}),
      set(channel, tone) {
        if (!Object.hasOwn(choices, channel) || !tones.includes(tone) || closed) return;
        choices[channel] = tone;
        message = "";
        save(soundKey, {session: receiptKey, ...choices});
        if (enabled()) enable();
        else { blocked = false; stop(); }
        draw();
      },
      preview(channel, audible) {
        if (!trusted || closed || !Object.hasOwn(choices, channel)) return;
        const tone = choices[channel];
        message = tone === "silent" ? "Silent selected." :
          (audible ? "Test requested" : "Silent preview") + " · " + channel + " · " + tone;
        if (audible) { enable(); play(channel); }
        draw();
      },
      enable,
      subscribe(fn) {
        listeners.add(fn);
        draw();
        return () => listeners.delete(fn);
      },
      accept,
      destroy() {
        closed = true;
        stop();
        listeners.clear();
        doc.removeEventListener("pointerdown", enable, true);
        doc.removeEventListener("keydown", enable, true);
        audio?.close();
        players.delete(doc);
      }
    };
    players.set(doc, player);
    return player;
  }

  const api = {mount, forDocument: doc => players.get(doc)};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCNoticeAudio = api;
})(globalThis);
