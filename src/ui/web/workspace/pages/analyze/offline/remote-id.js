"use strict";

WorkspaceRoutes.registerExtension("offline", "remote-id", (root, initial) => {
  const id = "offline.remoteId";
  const life = new AbortController();
  let context;
  let generation = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.classList.add("offline");
  const columns = add(root, "div", "", "offline-columns");
  const form = add(columns, "div", "", "offline-input");
  add(form, "h3", "Local sample");
  const hint = add(form, "p", "Choose a synthetic v1 or v2 message (25 bytes) or message pack. " +
    "Use binary (.bin) or hex text. Detector JSON and mesh reports also work. " +
    "Text files can contain up to 4 KiB of ASCII.", "ws-secondary");
  hint.id = "remote-id-format";
  const file = add(add(form, "label", "Remote ID file"), "input");
  file.type = "file";
  file.accept = ".bin,.hex,.txt,.json";
  file.setAttribute("aria-describedby", hint.id);
  const options = add(form, "div", "", "offline-row");
  const label = add(options, "label", "", "offline-row");
  const reveal = add(label, "input");
  reveal.type = "checkbox";
  add(label, "span", "Show private details");
  const decode = add(options, "button", "Decode Remote ID");
  decode.type = "button";
  add(form, "p", "Shared previews mask identifiers and locations. " +
    "Private details also appear in the raw reply.", "ws-secondary");
  const output = add(columns, "div", "", "offline-output");
  const status = add(output, "h3");
  status.setAttribute("role", "status");
  const fields = add(output, "dl");

  function reset(message) {
    if (context.requests[id]) context.emit?.("cancelConfirmation");
    generation++;
    fields.replaceChildren();
    status.textContent = message;
    decode.disabled = true;
    context.requests[id] = undefined;
  }

  function update(snapshot) {
    context = snapshot;
    // The name check is the page script's. Without it no file may be chosen.
    const reason = snapshot.registry.reason(id, snapshot) ||
      (globalThis.CCOffline?.validFileName ? "" : "File checks did not load. Reload this page.");
    file.disabled = reveal.disabled = Boolean(reason);
    reveal.checked = false;
    file.value = "";
    reset(reason || "Choose a sample to decode.");
  }

  async function select() {
    if (file.disabled) return;
    const sample = file.files[0];
    reset("Choose a sample to decode.");
    if (!sample) return;
    if (!globalThis.CCOffline.validFileName(sample.name, file.accept)) {
      status.textContent = "Choose a .bin, .hex, .txt or .json sample with a valid name.";
      return;
    }
    const binary = /\.bin$/i.test(sample.name);
    if (!sample.size || sample.size > (binary ? 228 : 4096)) {
      status.textContent = binary ? "Choose one message or pack up to 228 bytes."
        : "Choose a nonempty text sample up to 4 KiB.";
      return;
    }
    const ticket = generation;
    status.textContent = "Reading sample…";
    try {
      const bytes = new Uint8Array(await sample.arrayBuffer());
      if (ticket !== generation) return;
      if (bytes.length !== sample.size) throw new Error("Incomplete sample");
      const text = binary
        ? Array.from(bytes, b => b.toString(16).padStart(2, "0")).join("")
        : new TextDecoder("utf-8", {fatal: true}).decode(bytes);
      context.requests[id] = {sample: text, shared: !reveal.checked};
      decode.disabled = false;
      status.textContent = "Ready to decode.";
    } catch {
      if (ticket === generation) status.textContent = "Cannot read the sample. Check the file and encoding.";
    }
  }

  async function run() {
    if (decode.disabled) return;
    const ticket = ++generation;
    fields.replaceChildren();
    status.textContent = "Decoding…";
    decode.disabled = true;
    const request = context.requests[id];
    let result;
    try {
      result = await context.invoke(id, request);
    } catch {
      result = null;
    }
    if (ticket !== generation) return;
    decode.disabled = false;
    if (!result) status.textContent = "Decode unavailable. Check access and choose the sample again.";
    else if (result !== context.document?.result) show(result);
  }

  function show(result) {
    if (result?.decoder !== "Drone Remote ID" || result.shared !== context.requests[id]?.shared) return;
    fields.replaceChildren();
    if (result.status !== "summarized") {
      status.textContent = result.status === "invalid"
        ? "Invalid sample. Check the message length, encoding and field values."
        : "Unsupported sample. Use Basic ID, Location/Vector, System, Operator ID or a detector report.";
      return;
    }
    status.textContent = result.shared ? "Shared preview" : "Private details";
    for (const [name, value] of Object.entries(result.summary)) {
      add(fields, "dt", name);
      add(fields, "dd", String(value), "ws-data");
    }
  }

  root.closest?.("#document")?.addEventListener("result", event => show(event.detail), {signal: life.signal});
  file.addEventListener("change", select, {signal: life.signal});
  reveal.addEventListener("change", () => {
    const request = context.requests[id];
    if (!request) return;
    reset("Decode again to view the new selection.");
    context.requests[id] = {...request, shared: !reveal.checked};
    decode.disabled = false;
  }, {signal: life.signal});
  decode.addEventListener("click", run, {signal: life.signal});
  update(initial);
  return {update, unmount() {
    life.abort();
    reset("");
    root.replaceChildren();
  }};
});
