"use strict";

WorkspaceRoutes.registerExtension("offline", "inspect", (root, initial) => {
  const id = "offline.inspect";
  const life = new AbortController();
  let context = initial;
  let selection = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.classList.add("offline");
  const columns = add(root, "div", "", "offline-columns");
  const input = add(columns, "div", "", "offline-input");
  add(input, "h3", "Local capture");
  const hint = add(input, "p", "Choose a PCAP 2.4, PCAPNG 1.0 or SigMF 1.2.6 metadata file up to 45 KiB.");
  hint.id = "inspect-formats";
  const actions = add(input, "div", "", "offline-row");
  const file = add(actions, "input");
  file.type = "file";
  file.accept = ".pcap,.cap,.pcapng,.sigmf-meta,.json";
  file.hidden = true;
  const choose = add(actions, "button", "Choose capture");
  choose.setAttribute("aria-describedby", hint.id);
  const inspect = add(actions, "button", "Inspect capture");
  choose.type = inspect.type = "button";
  add(input, "p", "Checks file structure or core descriptors on this computer. " +
    "The shared preview omits filenames, payloads, locations and notes.", "ws-secondary");
  const output = add(columns, "div", "", "offline-output");
  add(output, "h3", "Shared preview");
  const status = add(output, "p", "", "ws-status");
  status.setAttribute("role", "status");
  status.id = "inspect-status";
  inspect.setAttribute("aria-describedby", status.id);
  const fields = add(output, "dl");

  function reset(message) {
    selection++;
    file.value = "";
    context.requests[id] = undefined;
    inspect.disabled = true;
    fields.replaceChildren();
    status.textContent = message;
  }

  function update(snapshot) {
    reset("Choose a capture to begin.");
    context = snapshot;
    const reason = context.registry.reason(id, context);
    file.disabled = choose.disabled = Boolean(reason);
    if (reason) status.textContent = reason;
  }

  async function select() {
    if (file.disabled) return;
    const sample = file.files[0];
    reset("Choose a capture to begin.");
    if (!sample) return;
    if (!/^.+\.(?:pcap|cap|pcapng|sigmf-meta|json)$/i.test(sample.name) ||
        /[\\/<>:"|?*\x00-\x1f\u202a-\u202e\u2066-\u2069]/.test(sample.name) ||
        /^(?:con|conin\$|conout\$|aux|nul|prn|com[0-9¹²³]|lpt[0-9¹²³]) *\./i.test(sample.name)) {
      status.textContent = "Choose a local .pcap, .cap, .pcapng, .sigmf-meta or .json file.";
      return;
    }
    if (!sample.size || sample.size > 45 * 1024) {
      status.textContent = "Choose a nonempty file up to 45 KiB.";
      return;
    }
    const ticket = selection;
    status.textContent = "Reading capture…";
    try {
      const bytes = new Uint8Array(await sample.arrayBuffer());
      if (ticket !== selection) return;
      if (bytes.length !== sample.size) throw new Error("Incomplete read");
      context.requests[id] = {selection, data: btoa(String.fromCharCode(...bytes))};
      status.textContent = "Capture selected. Ready to inspect.";
      inspect.disabled = false;
    } catch {
      if (ticket === selection) status.textContent = "Could not read the whole file. Choose it again.";
    }
  }

  function show(result) {
    if (result?.kind !== "captureInspection" || result.selection !== selection) return;
    fields.replaceChildren();
    if (result.status !== "summarized") {
      status.textContent = result.message;
      return;
    }
    status.textContent = "Structure checked.";
    for (const [label, value] of Object.entries({"File size": result.size + " bytes", ...result.summary})) {
      add(fields, "dt", label);
      add(fields, "dd", String(value ?? "Unknown"), "ws-data");
    }
  }

  async function run() {
    if (inspect.disabled) return;
    const ticket = selection;
    inspect.disabled = true;
    fields.replaceChildren();
    status.textContent = "Checking capture…";
    let result;
    try {
      result = await context.invoke(id, context.requests[id]);
    } catch {
      result = null;
    }
    if (ticket !== selection) return;
    inspect.disabled = false;
    if (!result) status.textContent = "Inspection unavailable. Check local access and choose the file again.";
    else if (result !== context.document?.result) show(result);
  }

  const options = {signal: life.signal};
  choose.addEventListener("click", () => file.click(), options);
  file.addEventListener("change", select, options);
  inspect.addEventListener("click", run, options);
  root.closest?.("#document")?.addEventListener("result", event => show(event.detail), options);
  update(initial);
  return {update, unmount() {
    life.abort();
    reset("");
    root.replaceChildren();
  }};
});
