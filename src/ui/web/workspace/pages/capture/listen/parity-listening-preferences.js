"use strict";

WorkspaceRoutes.registerExtension("listen", "parity-listening-preferences", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  const read = "listen.restoreChoices", check = "listen.bandPlan", write = "listen.saveChoices";
  let context = initial;
  let live, draft, selectionEdit, attempted, starts = 0, blocked = "";
  const tickets = new Map();
  const names = {country: "Country", preset: "Preset", freq_hz: "Frequency (Hz)", mode: "Mode",
    step_hz: "Step", gain: "Gain", volume: "Volume", squelch: "Squelch"};
  const stepName = n => n === 8333 ? "25/3 kHz" : n ? n / 1000 + " kHz" : "Fixed";
  const percent = n => Math.round(n * 100) + "%";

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
  const restore = add(audio, "button", "Restore settings");
  const undo = add(audio, "button", "Undo edits");
  const save = add(audio, "button", "Save settings · WRITES");
  const changes = add(audio, "span");
  const status = add(panel, "div", "", "listen-line");
  status.setAttribute("role", "status");
  add(panel, "div", "Choose a receiver under Live listening. Presets set its frequency, mode and step. " +
    "Restoring never starts audio.", "listen-line listen-note");

  function validPlan(plan, data) {
    if (!plan || plan.country !== data.country || plan.freq_hz !== data.freq_hz ||
        plan.preset !== data.preset || !Array.isArray(plan.countries) ||
        !plan.countries.every(code => typeof code === "string" && /^[A-Z]{2}$/.test(code)) ||
        !plan.countries.includes(data.country) || !Array.isArray(plan.uses) ||
        !plan.uses.every(use => typeof use === "string") || !Array.isArray(plan.presets) ||
        !plan.presets.length) return false;
    const hz = n => Number.isSafeInteger(n) && n >= 24000000 && n <= 1766000000;
    const keys = new Set();
    for (const row of plan.presets) {
      if (!row || typeof row.key !== "string" || !row.key || keys.has(row.key) ||
          typeof row.title !== "string" || !row.title || !["AM", "NFM", "WFM"].includes(row.mode) ||
          !hz(row.low_hz) || !hz(row.high_hz) || !hz(row.start_hz) ||
          row.low_hz > row.start_hz || row.start_hz > row.high_hz ||
          !Number.isFinite(row.step_hz) || row.step_hz < 0 ||
          ("channels_hz" in row && (!Array.isArray(row.channels_hz) ||
            !row.channels_hz.every(hz) || !row.channels_hz.includes(row.start_hz)))) return false;
      keys.add(row.key);
    }
    const band = plan.presets.find(row => row.key === data.preset);
    return hz(data.freq_hz) && (data.preset === "" || (band && data.freq_hz >= band.low_hz &&
      data.freq_hz <= band.high_hz && (!band.channels_hz || band.channels_hz.includes(data.freq_hz))));
  }

  function profileFor(result, ticket) {
    if (!result) return;
    const {generation, choices, plan} = result;
    const {gains, steps} = ticket.id === write ? ticket.base : result;
    if (!Number.isSafeInteger(generation) || generation < 0 || !choices ||
        Object.keys(choices).length !== Object.keys(names).length || !validPlan(plan, choices) ||
        !["am", "nfm", "wfm"].includes(choices.mode) ||
        !Array.isArray(gains) || !gains.includes("auto") || !gains.includes(choices.gain) ||
        !gains.every(n => typeof n === "string" && (n === "auto" || /^\d+(\.\d+)?$/.test(n))) ||
        !Array.isArray(steps) || !steps.every(n => Number.isSafeInteger(n) && n >= 0) ||
        !steps.includes(choices.step_hz) || !steps.includes(12500) ||
        !Number.isFinite(choices.volume) || choices.volume < 0 || choices.volume > 1 ||
        Math.round(choices.volume * 100) / 100 !== choices.volume ||
        !Number.isInteger(choices.squelch) || choices.squelch < 0 || choices.squelch > 9) return;
    const band = plan.presets.find(row => row.key === choices.preset);
    if ((band?.step_hz === 0) !== (choices.step_hz === 0)) return;
    if (ticket.id === write && (generation !== ticket.request.generation + 1 ||
        Object.keys(names).some(k => choices[k] !== ticket.request[k]))) return;
    return {receiver: ticket.receiver, epoch: ticket.epoch, generation, choices, plan, gains, steps};
  }

  function publish() {
    if (!draft) return;
    const {receiver, base, choices, preview} = draft;
    const {country: code, preset: band, freq_hz} = choices;
    const denied = context.denied || context.stale || context.connected === false;
    const locked = denied ? "Reconnect to use settings." : live.locked;
    const missing = !receiver && "Refresh and choose a free receiver.";
    const invalid = preview || (!Number.isInteger(freq_hz) || !live.frequency.validity.valid ?
      "Enter a frequency between 24 and 1766 MHz." : "");
    const decoder = live.mode.value === "rtl_433" && "Choose an audio mode to save settings.";
    function bind(button, id, request, reason) {
      button.title = context.registry.reason(id, context) || reason || "";
      button.disabled = !!button.title;
      if (button.disabled) delete context.requests[id];
      else context.requests[id] = request;
    }
    bind(restore, read, {receiver}, locked || missing);
    bind(inspect, check, {country: code, preset: band, freq_hz}, denied && locked || invalid);
    bind(save, write, {receiver, generation: base?.generation, ...choices},
      locked || missing || blocked || (!base && "Restore settings first.") || invalid || decoder ||
      (tickets.has(write) && "Wait for the save to finish."));
    undo.disabled = !base || live.running || !!locked;
    step.disabled = !base || !choices.step_hz || !!locked || !!decoder;
    country.disabled = !live.plan || live.running || denied;
    preset.disabled = country.disabled || live.plan.country !== code;
  }

  function show(plan) {
    live.plan = plan;
    country.replaceChildren();
    for (const code of plan.countries) add(country, "option", code).value = code;
    preset.replaceChildren();
    add(preset, "option", "Free tuning").value = "";
    for (const row of plan.presets) add(preset, "option", row.title).value = row.key;
    country.value = plan.country;
    preset.value = plan.preset;
    uses.textContent = plan.freq_hz / 1e6 + " MHz · " + (plan.uses.length ?
      "Likely uses · " + plan.uses.join(" · ") : "No matching band use");
  }

  function value(key, n) {
    if (key === "volume") return percent(n);
    if (key === "step_hz") return stepName(n);
    if (key === "mode") return n.toUpperCase();
    if (key === "freq_hz" && !Number.isFinite(n)) return "Invalid";
    return n === "" ? "Free tuning" : n;
  }

  function sync(next) {
    const {base, choices} = next;
    if (next.epoch !== draft?.epoch) {
      selectionEdit = next.edit;
      blocked = "";
      tickets.clear();
      uses.textContent = "";
      status.textContent = next.receiver ? "Loading settings…" : "Refresh and choose a free receiver.";
      country.replaceChildren();
      add(country, "option", choices.country);
      preset.replaceChildren();
      add(preset, "option", "Free tuning").value = "";
      step.replaceChildren();
      add(step, "option", stepName(choices.step_hz)).value = choices.step_hz;
    } else if (next.edit !== draft.edit) {
      status.textContent = blocked || (next.dirty ? "Unsaved settings." : "");
      if (next.preview || ["freq_hz", "country", "preset"].some(k => choices[k] !== draft.choices[k])) {
        uses.textContent = "";
      }
    }
    if (base && (!draft?.base || base.steps.join() !== draft.base.steps.join())) {
      step.replaceChildren();
      for (const number of base.steps) {
        const option = add(step, "option", stepName(number));
        option.value = number;
        option.disabled = !number;
      }
    }
    draft = next;
    country.value = choices.country;
    preset.value = choices.preset;
    step.value = choices.step_hz;
    changes.textContent = base ? Object.keys(names).filter(k => choices[k] !== base.choices[k])
      .map(k => names[k] + " " + value(k, base.choices[k]) + " → " + value(k, choices[k])).join(" · ") : "";
    publish();
    if (draft.preview || !live.frequency.validity.valid || !Number.isInteger(choices.freq_hz)) {
      status.textContent = inspect.title;
    }
  }

  function summary(state, profile) {
    const data = profile.choices;
    status.textContent = [state, live.label, data.mode.toUpperCase(), stepName(data.step_hz),
      "Gain " + data.gain, "Volume " + percent(data.volume), "Squelch " + data.squelch].join(" · ");
  }

  function stamp(id, request) {
    const {documentId, revision} = context;
    const {receiver, epoch, edit, base} = draft;
    const ticket = {id, request, documentId, revision, receiver, epoch, edit, base, starts};
    tickets.set(id, ticket);
    return ticket;
  }

  function finish(ticket, outcome) {
    const {id, request, documentId, revision, receiver, epoch, edit} = ticket;
    if (life.signal.aborted || tickets.get(id) !== ticket || context.documentId !== documentId ||
        context.revision !== revision || draft.receiver !== receiver || draft.epoch !== epoch) return;
    tickets.delete(id);
    if (id === check) {
      if (draft.edit !== edit || starts !== ticket.starts) return;
      if (outcome.state === "done" && validPlan(outcome.result, request)) {
        show(outcome.result);
        publish();
        status.textContent = "Band plan for " + request.country + ".";
      } else if (outcome.reason) status.textContent = outcome.reason;
      return;
    }
    if (outcome.state !== "done") {
      if (id === write && outcome.state === "unknown") {
        blocked = "Save outcome unknown. Restore to check.";
      } else if (id === read && outcome.reason) {
        blocked = outcome.reason;
      }
      status.textContent = blocked || outcome.reason || (id === write ? "Save cancelled." :
        "No settings received. Restore settings to try again.");
      publish();
      return;
    }
    const profile = profileFor(outcome.result, ticket);
    if (!profile) {
      status.textContent = blocked = "Invalid saved settings. Restore settings to check.";
      publish();
      return;
    }
    if (profile.generation < draft.base?.generation) return publish();
    blocked = "";
    if (id === write) {
      live.saved(profile, edit);
      summary("Saved", profile);
    } else {
      const state = live.restore(profile, starts === ticket.starts ? edit : -1);
      if (state === "edited") {
        status.textContent = "Edits kept. Restore settings to use the saved values.";
      } else if (state === "applied") {
        show(profile.plan);
        summary(profile.generation ? "Restored" : "Defaults", profile);
      }
    }
  }

  async function submit(id, automatic = false) {
    const request = context.requests[id];
    if (!request) return;
    const ticket = stamp(id, request);
    if (automatic) {
      // A running receiver may become free long after the operator selected it.
      ticket.edit = selectionEdit;
      ticket.automatic = true;
    }
    if (id !== check) status.textContent = id === write ? "Review the settings to save." : "Loading settings…";
    if (id === write) publish();
    finish(ticket, await context.attempt(id, request));
  }

  function inspectBand() {
    if (!inspect.disabled) submit(check);
  }
  country.onchange = () => {
    live.edit({country: country.value, preset: ""});
    inspectBand();
  };
  preset.onchange = () => {
    const band = live.plan.presets.find(row => row.key === preset.value);
    live.edit(band ? {preset: band.key, freq_hz: band.start_hz, mode: band.mode.toLowerCase(),
      step_hz: Math.round(band.step_hz)} : {preset: ""});
    inspectBand();
  };
  step.onchange = () => live.edit({step_hz: Number(step.value)});
  undo.onclick = () => {
    const {base, edit} = draft;
    if (live.restore(base, edit) === "applied") {
      show(base.plan);
      summary(base.generation ? "Restored" : "Defaults", base);
    }
  };
  host.addEventListener("workspaceCommandSent", ({detail}) => {
    if (detail === "listen.start" || detail === "listen.receive") starts++;
    if (detail === write && !tickets.has(write) && context.requests[write]) {
      stamp(write, context.requests[write]).menu = true;
      publish();
    }
  }, options);
  host.addEventListener("result", ({detail}) => {
    const ticket = tickets.get(write);
    if (ticket?.menu && detail?.choices && detail.plan && !detail.gains) {
      finish(ticket, {state: "done", result: detail});
    }
  }, options);
  for (const event of ["workspaceCommandUnknown", "workspaceCommandRefused"]) {
    host.addEventListener(event, ({detail}) => {
      const ticket = tickets.get(write);
      if (detail === write && ticket?.menu) {
        finish(ticket, event === "workspaceCommandUnknown" ? {state: "unknown"} :
          {state: "refused", reason: "Save refused. Restore settings to check."});
      }
    }, options);
  }
  host.addEventListener("listen-controls", ({detail}) => {
    if (!live) {
      live = detail;
      life.signal.addEventListener("abort", live.subscribe(sync), {once: true});
      live.frequency.addEventListener("change", inspectBand, options);
    }
    publish();
    if (!draft.receiver || attempted === draft.epoch) return;
    if (live.mode.value === "rtl_433") {
      attempted = draft.epoch;
      status.textContent = "Restore settings to switch from the decoder to audio.";
    } else if (!restore.disabled) {
      attempted = draft.epoch;
      submit(read, true);
    } else status.textContent = restore.title;
  }, options);
  for (const [button, id] of [[restore, read], [inspect, check], [save, write]]) {
    button.onclick = () => submit(id);
  }
  return {
    update(next) {
      context = next;
      const interrupted = tickets.get(read);
      if (interrupted?.automatic) attempted = undefined;
      else if (interrupted) status.textContent = "No settings received. Restore settings to try again.";
      tickets.clear();
      publish();
    },
    unmount() {
      life.abort();
      for (const id of [read, check, write]) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
