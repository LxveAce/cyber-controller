"use strict";

WorkspaceRoutes.registerExtension("listen", "listen-tuning", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  const command = "listen.previewTuning";
  let context = initial, live, timer, offset = 0, generation = 0, applying = false;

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
    const country = host.querySelector('[aria-label="Listening preferences"] [aria-label="Country"]');
    return {country: country?.value || "US", mhz: mhz.value, channel: channel.value, offset};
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
    if (applying || !live) return;
    clearTimeout(timer);
    generation++;
    offset = 0;
    delete live.frequency.dataset.preview;
    live.frequency.setCustomValidity("");
    mhz.value = live.frequency.value ? String(live.frequency.valueAsNumber / 1e6) : "";
    channel.value = "";
    preview.textContent = "";
    publish();
  }

  function show(plan) {
    if (!live || life.signal.aborted) return;
    offset = 0;
    const change = live.mode.value !== plan.mode;
    const restart = change && live.mode.disabled;
    const step = plan.channels ? "Channel " + plan.channel + " of " + plan.channels :
      plan.step_hz === 8333 ? "25/3 kHz step" : plan.step_hz / 1000 + " kHz step";
    preview.textContent = [plan.country, plan.title, plan.freq_hz + " Hz", step,
      (change ? "Mode → " : "") + plan.mode.toUpperCase(),
      restart ? "Stop to switch modes, then preview again." : ""].filter(Boolean).join(" · ");
    mhz.value = String(plan.freq_hz / 1e6);
    channel.value = plan.channel || "";
    applying = true;
    delete live.frequency.dataset.preview;
    if (!restart) live.mode.value = plan.mode;
    live.frequency.value = plan.freq_hz;
    live.frequency.setCustomValidity(restart ? "Stop before changing mode." : "");
    live.frequency.dispatchEvent(new Event("input", {bubbles: true}));
    applying = false;
    publish();
  }

  function edit(delta) {
    if (mhz.disabled) return;
    context.emit("cancelConfirmation");
    clearTimeout(timer);
    const ticket = ++generation;
    offset = delta ? offset + delta : 0;
    live.frequency.dataset.preview = "pending";
    live.frequency.setCustomValidity("Wait for a valid tuning preview.");
    live.publish();
    publish();
    preview.textContent = "Checking tuning…";
    timer = setTimeout(async () => {
      if (ticket !== generation) return;
      if (mhz.disabled) {
        delete live.frequency.dataset.preview;
        preview.textContent = "Preview interrupted. Enter the frequency again.";
        return;
      }
      const result = await context.attempt(command, request());
      if (life.signal.aborted || ticket !== generation || result.state === "done") return;
      delete live.frequency.dataset.preview;
      offset = 0;
      preview.textContent = doc.getElementById("command-announcement").textContent ||
        "Preview unavailable. Check MHz and channel.";
      publish();
    }, 160);
  }

  mhz.oninput = () => { channel.value = ""; edit(0); };
  channel.oninput = () => edit(0);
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
      live.frequency.addEventListener("input", reset, options);
      live.mode.addEventListener("change", () => {
        reset();
        live.publish();
      }, options);
      reset();
    }
    publish();
  }, options);
  host.addEventListener("change", event => {
    if (event.target.matches('[aria-label="Listening preferences"] [aria-label="Country"]')) {
      reset();
      live.publish();
    }
  }, options);
  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "tuningPreview") show(detail);
  }, options);
  publish();
  return {
    update(next) {
      context = next;
      reset();
    },
    unmount() {
      life.abort();
      clearTimeout(timer);
      delete context.requests[command];
      root.replaceChildren();
    }
  };
});
