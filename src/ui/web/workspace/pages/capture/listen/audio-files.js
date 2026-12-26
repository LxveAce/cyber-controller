"use strict";

WorkspaceRoutes.registerExtension("listen", "audio-files", (root, initial) => {
  const begin = "listen.logAudio", finish = "listen.finishLoggedAudio", list = "listen.audioGaps";
  const life = new AbortController();
  const actions = new Map();
  let context, run, frequency, active, busy, recordable = () => false, live;

  function add(parent, tag, text, cls = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = cls;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "WAV gap log");
  const bar = add(panel, "div", "", "listen-line listen-bar");
  for (const [id, label] of [[begin, "Record with gap log · WRITES"],
    [finish, "Finish logged WAV"], [list, "Show gap logs"]]) {
    const button = add(bar, "button", label);
    actions.set(id, button);
    button.onclick = () => submit(id);
  }
  const status = add(panel, "div", "", "listen-line listen-monitor");
  status.setAttribute("role", "status");
  const outcomeNote = add(panel, "div", "", "listen-line");
  const history = add(panel, "div", "");

  function publish() {
    function bind(id, request, reason) {
      const button = actions.get(id);
      button.title = context.registry.reason(id, context) ||
        (context.denied || context.connected === false ? "Reconnect to check recordings." :
          busy ? "Waiting for a recording command." : reason || "");
      button.disabled = !!button.title;
      if (button.disabled) delete context.requests[id];
      else context.requests[id] = request;
    }
    const acknowledged = frequency ? recordable(frequency) : null;
    const file = live?.file;
    outcomeNote.textContent = live?.phase === "finishing" && live.record === active?.record ?
      "Finishing " + active.record + "." : file?.kind === "logged" ? file.says : "";
    bind(begin, {runId: run, freq_hz: frequency, ...acknowledged},
      active || live?.record ? "Finish the current WAV first." :
        !frequency ? "Start an audio receiver first." :
        !live?.audioReady ? "Wait for receiver audio before recording." : !acknowledged && "Acknowledge the listening notice for this frequency first.");
    bind(finish, active && {runId: active.runId, record: active.record},
      active?.state === "Finishing" || live?.phase === "finishing" ? "The WAV is finishing." :
        !active && "No active logged WAV. Check the gap logs.");
    bind(list, {runId: run});
  }

  function show(result) {
    const pending = result.logs.filter(row => ["Recording", "Finishing"].includes(row.state));
    active = pending.find(row => row.runId === run && row.record === live?.record) ||
      pending.find(row => row.runId === run);
    history.replaceChildren();
    const notes = [result.logs.length ? "Sample offsets start at zero. " + result.rate +
      " samples per second." : "No gap logs found."];
    if (result.unavailable) notes.push(result.unavailable + " unreadable logs.");
    if (result.withheld) notes.push(result.withheld + " older logs omitted.");
    if (result.lostLogs) notes.push(result.lostLogs + " unsaved logs lost.");
    if (pending.length > 1) notes.push("Multiple logged recordings. Stop the intended receiver.");
    status.textContent = notes.join(" ");
    for (const row of result.logs) {
      const parts = [row.state, row.hz + " Hz", row.mode, row.name || "No finished WAV",
        "Run " + row.runId, new Date(row.started / 1000).toLocaleString(),
        row.omitted + " samples omitted by squelch",
        row.dropped + " blocks dropped (" + row.queueLoss + " samples)"];
      if (row.saved != null) parts.push(row.saved + " samples saved",
        row.storageLoss + " samples lost to storage");
      if (row.logUnsaved) parts.push("Gap log could not be saved.");
      add(history, "div", parts.join(" · "), "listen-line listen-note");
      if (row.intervals) {
        const spans = row.spans.map(([kind, start, end]) => kind + " [" + start + ", " + end + ")");
        if (row.intervals > spans.length) spans.push((row.intervals - spans.length) + " more intervals");
        add(history, "div", spans.join(" · "), "listen-line");
      }
    }
    publish();
  }

  async function submit(id) {
    const request = context.requests[id];
    if (!request) return;
    const current = context;
    busy = true;
    publish();
    const outcome = await current.attempt(id, request);
    if (life.signal.aborted || current !== context) return;
    busy = false;
    if (outcome.state !== "done") {
      status.textContent = outcome.state === "unknown" ? "Outcome unknown. Check the gap logs." :
        outcome.reason ? "Refused. " + outcome.reason : "Command cancelled.";
    }
    publish();
    if (root.ownerDocument.activeElement === root.ownerDocument.body) {
      const opener = actions.get(id);
      (opener.disabled ? actions.get(list) : opener).focus();
    }
  }

  function reset() {
    active = null;
    busy = false;
    history.replaceChildren();
    publish();
    status.textContent = frequency ? "Ready at " + frequency + " Hz. Closed squelch intervals are omitted." :
      "Start audio to record or show saved gap logs.";
  }

  function heard({detail}) {
    if (detail?.kind === "audioGaps") {
      if (!run || detail.session === run) show(detail);
    } else if (detail?.started) {
      run = detail.decoder ? "" : detail.runId;
      frequency = run && detail.freq_hz;
      reset();
    } else if (run && detail?.runId === run) {
      if (detail.freq_hz) frequency = detail.freq_hz;
      if (detail.released || detail.halted) frequency = null;
      if (active && !busy && (detail.tuned || detail.halted || detail.recording === false)) {
        submit(list);
      } else publish();
    }
  }

  const host = root.closest("#document");
  host.addEventListener("result", heard, {signal: life.signal});
  host.addEventListener("listen-controls", ({detail}) => {
    recordable = detail.recordable;
    live = detail.target;
    if (!busy) publish();
  }, {signal: life.signal});
  function update(next) {
    const contextReady = !!context;
    context = next;
    busy = false;
    if (next.denied || !contextReady) {
      run = "";
      live = frequency = null;
      reset();
    } else publish();
  }
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      for (const id of actions.keys()) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
