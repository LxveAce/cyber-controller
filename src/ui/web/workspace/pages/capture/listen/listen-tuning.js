"use strict";

WorkspaceRoutes.registerExtension("listen", "listen-tuning", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  const command = "listen.previewTuning";
  let context = initial, live, draft, timer, sent, offset = 0, automatic = false;
  const pending = "Wait for a valid tuning preview.";

  function add(parent, tag, text, cls = "") {
    const node = doc.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "Tuning preview");
  const line = add(panel, "div", "", "listen-line listen-bar");
  const mhz = add(add(line, "label", "Frequency (MHz) "), "input", "");
  mhz.inputMode = "decimal";
  const channel = add(add(line, "label", "Channel "), "input", "");
  channel.inputMode = "numeric";
  const down = add(line, "button", "Step down");
  const up = add(line, "button", "Step up");
  const preview = add(panel, "div", "", "listen-line listen-monitor");
  preview.setAttribute("role", "status");
  add(panel, "div", "Enter MHz or choose a preset in Listening preferences. Use ↑ or ↓ here " +
    "to step. Start or Tune applies the preview.", "listen-line listen-note");

  function request() {
    const {country, preset, mode, step_hz} = draft.choices;
    return {country, mhz: mhz.value, channel: channel.value, preset, mode, offset,
      step_hz, edit: draft.edit, automatic};
  }

  function publish() {
    const reason = context.registry.reason(command, context) ||
      (context.denied || context.stale || context.connected === false ? "Reconnect to preview tuning." :
        !live || live.frequency.disabled || live.mode.value === "rtl_433" ?
          "Choose an audio mode and wait for the current command." : "");
    for (const control of [mhz, channel, down, up]) {
      control.disabled = !!reason;
      control.title = reason;
    }
    if (reason) delete context.requests[command];
    else context.requests[command] = request();
  }

  function reset() {
    clearTimeout(timer);
    sent = undefined;
    automatic = false;
    offset = 0;
    const {freq_hz, preset} = draft.choices;
    const band = live.plan?.presets.find(row => row.key === preset);
    mhz.value = Number.isFinite(freq_hz) ? String(freq_hz / 1e6) : "";
    channel.value = band?.channels_hz ? band.channels_hz.indexOf(freq_hz) + 1 || "" : "";
    preview.textContent = "";
  }

  function sync(next) {
    const changed = draft?.edit !== next.edit;
    draft = next;
    if (changed) {
      clearTimeout(timer);
      sent = undefined;
      if (!next.preview) reset();
      else if (next.preview === pending) {
        preview.textContent = "Checking tuning…";
        timer = setTimeout(submit, 160);
      } else preview.textContent = next.preview;
    }
    publish();
  }

  function show(result) {
    // A pending squelch command disables input without changing the preview's edit.
    if (result?.kind !== "tuningPreview" || result.edit !== draft.edit ||
        context.denied || context.stale || context.connected === false || live.mode.value === "rtl_433") return;
    const {freq_hz, step_hz, preset, mode} = result;
    const change = live.mode.value !== mode;
    const restart = change && live.running;
    const step = result.channels ? "Channel " + result.channel + " of " + result.channels :
      !step_hz ? "Fixed frequency" : step_hz === 8333 ? "25/3 kHz step" : step_hz / 1000 + " kHz step";
    const warning = restart ? "Stop to switch modes, then preview again." : "";
    if (restart) live.edit({}, warning);
    else live.edit({freq_hz, step_hz, preset, mode});
    preview.textContent = [result.country, result.title, freq_hz + " Hz", step,
      (change ? "Mode → " : "") + mode.toUpperCase(), warning].filter(Boolean).join(" · ");
    mhz.value = String(freq_hz / 1e6);
    channel.value = result.channel || "";
    offset = 0;
    publish();
  }

  async function submit() {
    const request = context.requests[command];
    if (!request) {
      live.edit({}, "Preview interrupted. Enter the frequency again.");
      return;
    }
    sent = request.edit;
    const outcome = await context.attempt(command, request);
    if (life.signal.aborted || sent !== request.edit || draft.edit !== request.edit) return;
    if (outcome.state === "done" && outcome.result?.edit === sent) show(outcome.result);
    else {
      offset = 0;
      live.edit({}, outcome.reason || "Preview unavailable. Check MHz and channel.");
    }
  }

  function edit(delta) {
    if (mhz.disabled) return;
    offset = delta ? offset + delta : 0;
    live.edit({}, pending);
  }

  mhz.oninput = () => {
    channel.value = "";
    automatic = true;
    edit(0);
  };
  channel.oninput = () => {
    automatic = false;
    edit(0);
  };
  down.onclick = () => edit(-1);
  up.onclick = () => edit(1);
  line.onkeydown = event => {
    if (event.key !== "ArrowUp" && event.key !== "ArrowDown") return;
    event.preventDefault();
    edit(event.key === "ArrowUp" ? 1 : -1);
  };
  host.addEventListener("listen-controls", ({detail}) => {
    if (!live) {
      live = detail;
      life.signal.addEventListener("abort", live.subscribe(sync), {once: true});
    }
    publish();
  }, options);
  host.addEventListener("result", ({detail}) => {
    // Panel attempts also broadcast before resolving. Only shell previews use this path.
    if (live && detail?.kind === "tuningPreview" && detail.edit !== sent) show(detail);
  }, options);
  publish();
  return {
    update(next) {
      context = next;
      clearTimeout(timer);
      sent = undefined;
      if (draft.preview === pending) live.edit({}, "Preview interrupted. Enter the frequency again.");
      publish();
    },
    unmount() {
      life.abort();
      clearTimeout(timer);
      delete context.requests[command];
      root.replaceChildren();
    }
  };
});
