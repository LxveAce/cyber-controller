"use strict";

WorkspaceRoutes.registerExtension("listen", "parity-listening-preferences", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  const read = "listen.restoreChoices", check = "listen.bandPlan", write = "listen.saveChoices";
  let context = initial;
  let receiver, frequency, mode;
  let profile = null, ticket = 0, presets = [];
  let applying = false, awaitingDiscovery = false;

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "Listening preferences");
  const tuning = add(panel, "div", "", "listen-line listen-bar");
  function field(row, name) {
    const select = add(add(row, "label", name), "select");
    select.setAttribute("aria-label", name);
    return select;
  }
  const country = field(tuning, "Country");
  const preset = field(tuning, "Preset");
  const step = field(tuning, "Step");
  const inspect = add(tuning, "button", "Check band uses");
  const uses = add(panel, "div", "", "listen-line listen-monitor");
  uses.setAttribute("role", "status");
  const audio = add(panel, "div", "", "listen-line");
  const gain = field(audio, "Gain");
  const volume = field(audio, "Volume");
  const squelch = field(audio, "Squelch");
  for (const level of [0.25, 0.6, 1]) add(volume, "option", level * 100 + "%").value = level;
  for (let n = 0; n <= 9; n++) add(squelch, "option", n).value = n;
  const restore = add(audio, "button", "Restore settings");
  const save = add(audio, "button", "Save settings · WRITES");
  const status = add(panel, "div", "", "listen-line");
  status.setAttribute("role", "status");
  add(panel, "div", "Choose a receiver under Live listening. Presets set its frequency and mode. " +
    "Step, gain, volume and squelch are saved choices only. Restoring never starts audio.",
    "listen-line listen-note");

  function publish() {
    const denied = context.denied || context.stale || context.connected === false;
    const locked = denied ? "Reconnect to use settings." : receiver?.disabled ?
      "Wait for the receiver to stop or finish its request." : "";
    const missing = !receiver?.value && "Refresh and choose a free receiver.";
    const unloaded = !profile && "Restore settings first.";
    const invalid = !Number.isInteger(frequency?.valueAsNumber) || !frequency.validity.valid ?
      "Enter a frequency between 24 and 1766 MHz." : "";
    const decoder = mode?.value === "rtl_433" && "Choose an audio mode to save settings.";
    const plan = {country: country.value || "US", preset: preset.value, freq_hz: frequency?.valueAsNumber};
    const settings = {...profile, ...plan, mode: mode?.value,
      step_hz: Number(step.value), gain: gain.value, volume: Number(volume.value),
      squelch: Number(squelch.value)};
    function bind(button, id, request, reason) {
      button.title = context.registry.reason(id, context) || locked || reason || "";
      button.disabled = !!button.title;
      if (button.disabled) delete context.requests[id];
      else context.requests[id] = request;
    }
    bind(restore, read, {receiver: receiver?.value}, missing);
    bind(inspect, check, plan, !frequency ? "Wait for receiver discovery." : invalid);
    bind(save, write, settings, missing || unloaded || invalid || decoder);
    for (const control of [country, preset, step, gain, volume, squelch]) {
      const regional = control === country || control === preset;
      control.title = locked || (regional ? !country.value && "Load a tuning plan first." :
        missing || unloaded || (control === step && step.value === "0" && "Fixed channel spacing.")) || "";
      control.disabled = !!control.title;
    }
  }

  function show(plan) {
    presets = plan.presets;
    country.replaceChildren();
    for (const code of plan.countries) add(country, "option", code).value = code;
    country.value = plan.country;
    preset.replaceChildren();
    add(preset, "option", "Free tuning").value = "";
    for (const row of presets) add(preset, "option", row.title).value = row.key;
    preset.value = plan.preset;
    uses.textContent = plan.freq_hz / 1e6 + " MHz · " + (plan.uses.length ?
      "Likely uses · " + plan.uses.join(" · ") : "No matching band use");
  }

  function tune(hz, modulation) {
    applying = true;
    frequency.value = hz;
    mode.value = modulation;
    // Refresh the existing draft without triggering the mode control's frequency reset.
    frequency.dispatchEvent(new Event("input", {bubbles: true}));
    applying = false;
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    const current = ++ticket;
    const target = receiver.value;
    status.textContent = id === write ? "Review the settings to save." : "Loading…";
    const outcome = await context.attempt(id, request);
    if (current !== ticket || life.signal.aborted || target !== receiver.value) return;
    if (outcome.state !== "done") {
      status.textContent = outcome.state === "unknown" ? "Save outcome unknown. Restore to check." :
        doc.getElementById("command-announcement").textContent ||
        (id === write ? "Save cancelled." : "No reply. Try again.");
      publish();
      return;
    }
    const result = outcome.result;
    if (id === check) {
      show(result);
      status.textContent = save.title || "Band plan for " + result.country + ".";
    } else {
      if (receiver.disabled) return;
      const data = result.choices;
      profile = {receiver: target, generation: result.generation};
      show(result.plan);
      if (id === read) {
        step.replaceChildren();
        for (const n of result.steps) {
          const option = add(step, "option", n ? n / 1000 + " kHz" : "Fixed");
          option.value = n;
          option.disabled = !n;
        }
        gain.replaceChildren();
        for (const n of result.gains) add(gain, "option", n === "auto" ? "Automatic" : n + " dB").value = n;
        step.value = data.step_hz;
        gain.value = data.gain;
        volume.value = data.volume;
        squelch.value = data.squelch;
        tune(data.freq_hz, data.mode);
      }
      const state = id === write ? "Saved" : profile.generation ? "Restored" : "Defaults";
      status.textContent = [state, receiver.selectedOptions[0].textContent, data.mode.toUpperCase(),
        step.selectedOptions[0].textContent, "Gain " + gain.value, "Volume " + volume.value * 100 + "%",
        "Squelch " + squelch.value].join(" · ");
    }
    publish();
  }

  function load() {
    if (profile && profile.receiver === receiver.value) return publish();
    ticket++;
    profile = null;
    uses.textContent = "";
    for (const field of [country, preset, step, gain, volume, squelch]) field.selectedIndex = -1;
    publish();
    if (!restore.disabled && mode.value !== "rtl_433") return submit(read);
    status.textContent = restore.title || "Restore settings to switch from the decoder to audio.";
    if (!inspect.disabled) status.textContent += " Use Check band uses to see regional presets.";
  }

  function edit(event) {
    if (applying || life.signal.aborted) return;
    const control = event.target;
    context.emit("cancelConfirmation");
    ticket++;
    if (control === receiver) return load();
    if (control === country) preset.value = "";
    const band = presets.find(row => row.key === preset.value);
    if (control === preset && band) {
      step.value = Math.round(band.step_hz);
      tune(band.start_hz, band.mode.toLowerCase());
    } else if (control === frequency || control === mode) {
      const hz = frequency.valueAsNumber;
      if (band && (hz < band.low_hz || hz > band.high_hz ||
          (band.channels_hz && !band.channels_hz.includes(hz)))) preset.value = "";
    }
    if (!preset.value && step.value === "0") step.value = 12500;
    publish();
    status.textContent = save.title || "Unsaved settings.";
    if ([country, preset, frequency, mode].includes(control)) {
      uses.textContent = "";
      if (!inspect.disabled) return submit(check);
    }
  }

  function connect() {
    if (life.signal.aborted) return;
    const live = host.querySelector('[aria-label="Live listening"]');
    if (!live) return;
    if (!receiver) {
      [receiver, mode] = live.querySelectorAll("select");
      frequency = live.querySelector('input[type="number"]');
      for (const control of [receiver, mode, frequency]) control.addEventListener("change", edit, options);
      frequency.addEventListener("input", () => {
        if (applying) return;
        ticket++;
        context.emit("cancelConfirmation");
        uses.textContent = "";
        publish();
        status.textContent = save.title || "Check band uses for this frequency.";
      }, options);
      const observer = new MutationObserver(() => {
        if (awaitingDiscovery && !receiver.disabled) {
          awaitingDiscovery = false;
          load();
        } else publish();
      });
      observer.observe(receiver, {attributes: true, attributeFilter: ["disabled"]});
      life.signal.addEventListener("abort", () => observer.disconnect());
    }
    awaitingDiscovery = receiver.disabled;
    if (!awaitingDiscovery) load();
  }

  host.addEventListener("result", event => {
    // Discovery populates the live selector in another listener on this same event.
    if (event.detail?.receivers) queueMicrotask(connect);
  }, options);
  panel.addEventListener("change", edit, options);
  for (const [button, id] of [[restore, read], [inspect, check], [save, write]]) {
    button.onclick = () => submit(id);
  }
  publish();
  status.textContent = restore.title;
  return {
    update(next) {
      context = next;
      profile = null;
      load();
    },
    unmount() {
      life.abort();
      for (const id of [read, check, write]) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
