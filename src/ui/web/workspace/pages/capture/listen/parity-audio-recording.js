"use strict";

WorkspaceRoutes.registerExtension("listen", "parity-audio-recording", (root, initial) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const list = "listen.audioFiles", begin = "listen.beginAudio", finish = "listen.finishAudio";
  const remove = "listen.removeAudio", undo = "listen.restoreAudio";
  const labels = { recording: "Recording", finishing: "Finishing", partial: "Partial",
    closed: "Closed", removed: "Removed", failed: "Failed", silent: "Empty" };
  let context = initial, run = "", frequency, busy = false, rows = [], unavailable = 0;
  let recordable = () => false, live, refreshed, unfinished = [];

  function add(parent, tag, text, cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "listen");
  panel.setAttribute("aria-label", "Audio recording");
  const bar = add(panel, "div", "", "listen-line listen-bar");
  const actions = new Map();
  function button(id, text) {
    const node = add(bar, "button", text);
    actions.set(id, node);
    node.onclick = () => submit(id);
  }
  button(begin, "Start recording · WRITES");
  button(finish, "Finish recording");
  button(list, "Refresh audio files");
  const files = add(add(bar, "label", "Session file "), "select", "");
  button(remove, "Remove recording · ERASES");
  button(undo, "Undo removal · WRITES");
  const status = add(panel, "div", "", "listen-line listen-monitor");
  status.setAttribute("role", "status");

  let note = "";
  function publish(message = note) {
    note = message;
    const row = rows.find(item => item.record === files.value);
    const active = rows.find(item => item.runId === run && item.record === live?.record);
    const target = row && { runId: row.runId, record: row.record };
    const wait = busy && "Waiting for a recording command.";
    function bind(id, request, reason) {
      const node = actions.get(id);
      node.title = context.registry.reason(id, context) ||
        (context.denied || context.connected === false ? "Reconnect to check recordings." :
          wait || reason || "");
      node.disabled = !!node.title;
      if (node.disabled) delete context.requests[id];
      else context.requests[id] = request;
    }
    bind(list, { runId: frequency ? run : "" });
    const acknowledged = run && frequency ? recordable(frequency) : null;
    bind(begin, { runId: run, freq_hz: frequency, ...acknowledged }, !run || !frequency ?
      "Start an audio receiver first." : live?.record ? "Finish the current recording first." :
        !live?.audioReady ? "Wait for receiver audio before recording." :
          !acknowledged && "Acknowledge the listening notice for this frequency first.");
    const recording = live?.phase === "recording" && live.kind === "session" && live.record;
    bind(finish, {runId: run, record: live?.record}, !recording && "Select an active recording.");
    bind(remove, target, row?.state !== "closed" && "Only a completed file can be removed.");
    bind(undo, target, row?.state !== "removed" && "Select a removed file to restore.");
    files.disabled = busy || !rows.length;
    const details = [message];
    if (run) details.push("Session " + run, frequency ? frequency + " Hz" : "Receiver ended");
    if (active && active !== row) {
      details.push(labels[active.state], active.name || "Waiting for audio",
        active.bytes == null ? "Size unknown" : active.bytes + " bytes");
    }
    if (row) {
      if (!run) details.push("Session " + row.runId);
      details.push(labels[row.state], row.name || "No file yet",
        row.bytes == null ? "Size unknown" : row.bytes + " bytes",
        row.dropped + " blocks dropped");
      if (row.runId === run && row.record === live?.record && live.phase === "finishing") {
        details.push("Finishing " + row.record + ".");
      }
      const file = row.runId === run && row.record === live?.file?.record ? live.file : row.file;
      if (file) details.push(file.says);
      if (row.state === "partial") details.push("Recording incomplete. File protected.");
      if (row.state === "recording") details.push("Active file protected.");
    } else if (!run) {
      details.push(actions.get(list).title || "Start audio or refresh to see saved session files.");
    } else if (live?.runId === run && live.file) {
      details.push(live.file.says);
    } else details.push("Refresh to check session files.");
    if (!rows.length && !frequency && !live?.file && message === "No session files found.") {
      details.push("No saved receipt. File outcome unknown.");
    }
    if (unfinished.length) details.push("Unfinished when the app ended: " +
      unfinished.join(", ") + ". They stay in the recordings folder.");
    if (unavailable) details.push(unavailable + " unavailable. Check the recording folder.");
    status.textContent = details.filter(Boolean).join(" · ");
  }

  function show(result) {
    if (result.file) refreshed = result.file.record;
    const selected = result.selected || files.value;
    rows = !run && result.session ?
      [...result.rows, ...rows.filter(item => item.runId !== result.session)] : result.rows;
    unfinished = result.unfinished || [];
    unavailable = result.unavailable;
    files.replaceChildren();
    for (const row of rows) {
      const label = [labels[row.state], row.name || "Waiting for audio", row.runId].join(" · ");
      add(files, "option", label).value = row.record;
    }
    if (rows.some(row => row.record === selected)) files.value = selected;
    publish(result.message || (rows.length ? "" : "No session files found."));
  }

  async function submit(id, background = false) {
    const request = background ? {runId: run} : context.requests[id];
    if (!request) return;
    const current = context;
    if (!background) {
      busy = true;
      publish();
    }
    const outcome = await current.attempt(id, request);
    if (life.signal.aborted || current !== context) return;
    if (background && busy) return;
    busy = false;
    if (outcome.state === "done") {
      if (!run || outcome.result.session === run || !outcome.result.session) show(outcome.result);
      else publish("Session changed. Refresh audio files.");
    } else {
      const reason = outcome.reason && "Refused. " + outcome.reason;
      publish(outcome.state === "unknown" ? "Result unknown. Refresh audio files." :
        reason || (background ? "Status unknown. Refresh audio files." : "Command cancelled."));
    }
    if (!background && doc.activeElement === doc.body) {
      const opener = actions.get(id);
      (opener.disabled ? actions.get(list) : opener).focus();
    }
  }

  function heard({ detail }) {
    if (detail?.kind === "sessionAudio") {
      if (!busy && (!run || detail.session === run || !detail.session)) show(detail);
      return;
    }
  }

  files.onchange = () => {
    context.emit("cancelConfirmation");
    publish();
  };
  const host = root.closest("#document");
  host.addEventListener("result", heard, { signal: life.signal });
  host.addEventListener("listen-controls", ({ detail }) => {
    recordable = detail.recordable;
    live = detail.target;
    const next = live?.runId || "";
    frequency = live?.release === "active" ? live.freq_hz : null;
    if (run !== next) {
      run = next;
      refreshed = null;
      rows = [];
      files.replaceChildren();
      unfinished = [];
      unavailable = 0;
      note = "";
    }
    if (busy) return;
    publish();
    const file = live?.file;
    if (file && file.kind !== "plain" && refreshed !== file.record && context.requests[list]) {
      refreshed = file.record;
      submit(list, true);
    }
  }, { signal: life.signal });
  function update(next) {
    context = next;
    busy = false;
    if (next.denied) {
      run = "";
      live = frequency = null;
      show({ rows: [], unavailable: 0, message: "" });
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
