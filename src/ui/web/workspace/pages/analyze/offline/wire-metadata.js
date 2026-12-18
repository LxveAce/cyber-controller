"use strict";

WorkspaceRoutes.registerExtension("offline", "wire-metadata", (root, initial) => {
  const id = "offline.metadata";
  const formats = {
    tag: ["Tag report", "Include reader (pm0 or proxmark3), reader_variant and technology (nfc or lf) in the JSON. " +
      "For NFC, encode ndef as hex pairs. For LF, include lf_format."],
    tunnel: ["Tunnel session", "Paste version 1 JSON lines from session through close. Keep the final newline. " +
      "Unknown loss counts mean the closing record is incomplete or missing."],
    memory: ["Memory ranges", "Use JSON with base, size in bytes and an ordered ranges array. " +
      "Each range includes start and excludes end. This checks addresses only."],
    pulses: ["IR pulse trace", "Use JSON with resolution_us and an array of signed durations_us. " +
      "Alternate positive marks and negative spaces. Set incomplete_tail to true for a cut-off trace."],
    sigmf: ["SigMF descriptors", "Paste SigMF 1.2.6 JSON. This checks core descriptors only. " +
      "References and notes stay out of the result."],
    ble: ["BLE advertisement", "Paste iBeacon manufacturer bytes including company ID, or Eddystone service " +
      "bytes without FEAA. Use hex pairs."],
    subghz: ["Sub-GHz pulses", "Paste a JSON array of positive pulse durations in microseconds, including " +
      "the sync gap, to check for an EV1527 frame."]
  };
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const life = new AbortController();
  const options = {signal: life.signal};
  let context = initial;

  function add(parent, tag, text = "", style = "") {
    const element = root.ownerDocument.createElement(tag);
    element.className = style;
    element.textContent = text;
    parent.append(element);
    return element;
  }

  root.classList.add("offline");
  const columns = add(root, "div", "", "offline-columns");
  const form = add(columns, "div", "", "offline-input");
  const format = add(add(form, "label", "Metadata format", "offline-row"), "select");
  for (const [value, [label]] of Object.entries(formats)) add(format, "option", label).value = value;
  const hint = add(form, "p", "", "ws-secondary");
  hint.id = "metadata-hint";
  const input = add(add(form, "label", "Pasted metadata (up to 45 KiB)"), "textarea", "", "ws-data");
  input.spellcheck = false;
  input.autocomplete = "off";
  input.setAttribute("aria-describedby", hint.id);
  const actions = add(form, "div", "", "offline-row");
  const check = add(actions, "button", "Check metadata");
  check.type = "button";
  add(actions, "span", "Read only on this computer", "ws-secondary");
  const output = add(columns, "section", "", "offline-output");
  output.setAttribute("aria-label", "Metadata summary");
  const status = add(output, "h3");
  status.setAttribute("role", "status");
  const note = add(output, "p");
  const fields = add(output, "dl");

  function clear() {
    if (context.document.result?.kind === "offlineMetadata") raw.textContent = "";
    fields.replaceChildren();
    note.textContent = "";
    root.dataset.state = "";
  }

  function publish() {
    clear();
    hint.textContent = formats[format.value][1];
    const reason = context.registry.reason(id, context);
    input.disabled = format.disabled = Boolean(reason);
    const text = input.value;
    const bytes = new TextEncoder();
    const invalid = !text.trim() ? "Paste metadata to check." :
      bytes.encode(text).length > 45 * 1024 || bytes.encode(JSON.stringify(text)).length > 60 * 1024
        ? "Use up to 45 KiB of text and 60 KiB after JSON encoding. Nothing was shortened." : "";
    check.disabled = Boolean(reason || invalid);
    status.textContent = reason || invalid || "Ready to check.";
    if (check.disabled) delete context.requests[id];
    else context.requests[id] = {format: format.value, input: text};
  }

  function show({detail}) {
    if (detail?.kind !== "offlineMetadata") return;
    if (raw.hidden) host.querySelector(".ws-raw-toggle").click();
    raw.scrollTop = 0;
    root.dataset.state = detail.status;
    status.textContent = {summarized: "Metadata checked", invalid: "Invalid metadata",
      unsupported: "Unsupported format", partial: "Partial result"}[detail.status];
    note.textContent = [detail.message, detail.diagnostics?.join(", "),
      detail.diagnostics_truncated && "Diagnostic list truncated."].filter(Boolean).join(" ");
    fields.replaceChildren();
    for (const [name, value] of Object.entries(detail.summary || {})) {
      add(fields, "dt", name);
      add(fields, "dd", Array.isArray(value) ? value.join(", ") : String(value ?? "Unknown"), "ws-data");
    }
  }

  function edit() {
    context.emit("cancelConfirmation");
    publish();
  }

  format.addEventListener("change", edit, options);
  input.addEventListener("input", edit, options);
  host.addEventListener("result", show, options);
  check.addEventListener("click", async () => {
    const request = context.requests[id];
    if (!request || check.disabled) return;
    clear();
    check.disabled = true;
    status.textContent = "Checking metadata…";
    const result = await context.invoke(id, request);
    if (life.signal.aborted || request !== context.requests[id]) return;
    check.disabled = false;
    if (!result) status.textContent = root.ownerDocument.getElementById("command-announcement").textContent ||
      "No reply. Check local access and try again.";
  }, options);

  publish();
  return {
    update(next) {
      delete context.requests[id];
      context = next;
      publish();
    },
    unmount() {
      life.abort();
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
