"use strict";

WorkspaceRoutes.registerExtension("capture-packets", "wire-recording", (root, context) => {
  const save = "capture-packets.saveOffline", read = "capture-packets.readSamples";
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  let selection = 0;

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text) node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section");
  panel.setAttribute("aria-label", "Saved inputs");
  Object.assign(panel.style, {display: "grid", gap: "var(--ws-gap-sm)",
    gridTemplateColumns: "minmax(0, 1fr)"});

  function row() {
    const node = add(panel, "div");
    node.className = "actions";
    node.style.justifyContent = "start";
    return node;
  }

  function limit(parent, label, maximum) {
    const input = add(add(parent, "label", label + " "), "input");
    input.type = "number";
    input.min = 1;
    input.max = maximum;
    input.value = maximum;
    input.required = true;
    return input;
  }

  const intro = add(panel, "div");
  add(intro, "a", "Open files in Analyze / Packets").href = "/work/analyze/packets";
  add(intro, "span", " and return here to copy one or merge two by time. " +
    "Saved inputs work without a live adapter.");
  const files = row();
  const first = add(add(files, "label", "Open capture "), "select");
  const second = add(add(files, "label", "Merge with "), "select");
  const frames = limit(files, "Frame limit", 4096);
  const bytes = limit(files, "Payload byte limit", 1048576);
  const write = add(files, "button", "Save offline recording · WRITES");
  const reason = add(panel, "div");
  add(panel, "div", "PCAPNG copies stay in the app’s offline-recordings folder. " +
    "Storage stops at 16 files or 16 MiB. Original files stay unchanged.");
  const samples = row();
  const pair = add(add(samples, "label", "SigMF pair "), "input");
  pair.type = "file";
  pair.multiple = true;
  pair.accept = ".sigmf-meta,.sigmf-data";
  const inspect = add(samples, "button", "Inspect saved samples");
  const hint = add(samples, "span");
  const output = add(panel, "div");
  output.hidden = true;
  add(output, "strong", "Raw output");
  const raw = add(output, "pre");
  raw.setAttribute("aria-label", "Offline output");
  Object.assign(raw.style, {whiteSpace: "pre-wrap", overflowWrap: "anywhere",
    background: "var(--ws-chrome)", padding: "var(--ws-control-inset)",
    marginBlock: "var(--ws-gap-sm)", userSelect: "text",
    maxHeight: "var(--ws-pane-min)", overflow: "auto"});
  const status = add(output, "strong");
  status.setAttribute("role", "status");
  status.style.overflowWrap = "anywhere";

  function sync() {
    const problem = context.registry.reason(save, context) ||
      (!first.value ? "Open a saved PCAP or PCAPNG file first." :
        first.value === second.value ? "Choose two different files." :
        !frames.validity.valid || !bytes.validity.valid ? "Check the frame and byte limits." : "");
    reason.textContent = problem;
    reason.hidden = !problem;
    write.disabled = !!problem;
    context.requests[save] = {file: first.value, second: second.value,
      maxFrames: Number(frames.value), maxBytes: Number(bytes.value)};
  }

  function resetSamples() {
    ++selection;
    inspect.disabled = true;
    hint.textContent = context.registry.reason(read, context) ||
      "Choose matching .sigmf-meta and .sigmf-data files up to 45 KiB combined.";
    context.requests[read] = {metadata: "", samples: ""};
  }

  function update(next) {
    context = next;
    const blocked = context.registry.reason(save, context);
    first.replaceChildren();
    second.replaceChildren(new Option("None", ""));
    const refs = blocked ? [] : context.openFiles || [];
    refs.forEach((ref, index) => {
      const label = "File " + (index + 1) + " · " + ref.slice(0, 8);
      for (const list of [first, second]) list.add(new Option(label, ref));
    });
    first.disabled = frames.disabled = bytes.disabled = !refs.length;
    second.disabled = refs.length < 2;
    pair.value = "";
    pair.disabled = !!context.registry.reason(read, context);
    resetSamples();
    sync();
    output.hidden = true;
    raw.textContent = status.textContent = "";
  }

  files.addEventListener("input", () => {
    context.emit("cancelConfirmation");
    sync();
  }, {signal});
  pair.addEventListener("change", async () => {
    context.emit("cancelConfirmation");
    resetSamples();
    const current = selection;
    const inputs = Array.from(pair.files);
    const meta = inputs.find(file => file.name.endsWith(".sigmf-meta"));
    const data = inputs.find(file => file.name.endsWith(".sigmf-data"));
    if (!meta || !data || inputs.length !== 2 || !meta.size || !data.size ||
        meta.name.slice(0, -5) !== data.name.slice(0, -5) || meta.size + data.size > 45 * 1024) return;
    try {
      const encoded = async file => btoa(String.fromCharCode(...new Uint8Array(await file.arrayBuffer())));
      const [metadata, samples] = await Promise.all([encoded(meta), encoded(data)]);
      if (selection !== current) return;
      context.requests[read] = {metadata, samples};
      hint.textContent = "Read only";
      inspect.disabled = false;
    } catch {
      if (selection === current) hint.textContent = "Could not read the selected pair.";
    }
  }, {signal});

  root.closest("#document").addEventListener("result", ({detail: result}) => {
    if (!["offlineRecording", "savedSamples"].includes(result?.kind)) return;
    raw.textContent = JSON.stringify(result, null, 2);
    raw.scrollTop = 0;
    if (result.kind === "savedSamples") {
      status.textContent = result.sampleCount + " samples · " + result.sampleRate +
        " Hz · " + result.gaps + " missing between blocks";
    } else {
      const drops = result.sources.map(source => source.reportedDrops ?? "unknown").join(" / ");
      const file = result.state === "saved" ? "Saved " + result.fileName :
        result.state === "empty" ? "No frames fit. No file saved." : result.error;
      status.textContent = [file, result.frames + " frames", result.payloadBytes + " payload bytes",
        "Stopped · " + result.stopReason.replaceAll("_", " "), result.omittedFrames + " omitted",
        "Reported drops " + drops].join(" · ");
    }
    output.hidden = false;
    output.scrollIntoView({block: "nearest"});
  }, {signal});

  write.addEventListener("click", async () => {
    const current = context;
    const outcome = await context.attempt(save, context.requests[save]);
    if (signal.aborted || current !== context || outcome.state === "done") return;
    reason.hidden = false;
    reason.textContent = outcome.state === "unknown" ?
      "Save status unknown. Check offline-recordings before retrying." : "Save cancelled or refused.";
  }, {signal});
  inspect.addEventListener("click", async () => {
    const current = selection;
    const result = await context.invoke(read, context.requests[read]);
    if (selection === current && !result) hint.textContent = "Could not inspect the selected pair.";
  }, {signal});
  update(context);
  return {
    update,
    unmount() {
      ++selection;
      life.abort();
      delete context.requests[save];
      delete context.requests[read];
      panel.remove();
    }
  };
});
