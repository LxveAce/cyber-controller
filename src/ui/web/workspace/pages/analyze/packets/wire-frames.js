"use strict";

WorkspaceRoutes.registerExtension("packets", "wire-frames", (root, context) => {
  const id = "packets.open";
  const chunk = 45 * 1024;
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const raw = host.querySelector(".work-results pre");
  const originalStyle = raw.style.cssText;
  const life = new AbortController();
  const originalReadOnly = context.document.readOnly;
  let source;
  let generation = 0;

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function bar(parent) {
    const line = add(parent, "div");
    line.className = "actions";
    line.style.flexWrap = "wrap";
    return line;
  }

  function button(parent, label, action) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.onclick = action;
    return node;
  }

  function selection(fileRef = "", row = 1, byteOffset = 0) {
    return {fileRef, row, byteOffset, data: "", offset: 0, final: true, selectionId: generation};
  }

  function part(fileRef, offset) {
    const bytes = source.subarray(offset, offset + chunk);
    return {...selection(fileRef), data: btoa(String.fromCharCode(...bytes)), offset,
      final: offset + bytes.length === source.length};
  }

  async function send(request) {
    const version = generation;
    context.requests[id] = request;
    const result = await context.invoke(id, request);
    if (!result && version === generation) {
      status.textContent = "Could not open this selection. Choose the file again.";
    }
  }

  Object.assign(raw.style, {maxHeight: "144px", overflow: "auto", margin: "0"});
  Object.assign(root.style, {display: "grid", gap: "8px", padding: "8px 0", minWidth: "0",
    gridTemplateColumns: "minmax(0, 1fr)"});
  const controls = bar(root);
  const input = add(controls, "input");
  input.type = "file";
  input.accept = ".pcap,.cap,.pcapng";
  input.setAttribute("aria-label", "Local capture");
  const open = button(controls, "Open capture", () => send(context.requests[id]));
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const detail = add(root, "div");
  const listing = add(root, "div");
  listing.style.overflow = "auto";

  function publish(result, name) {
    host.dispatchEvent(new doc.defaultView.CustomEvent("capture-selection", {
      detail: {result, name}
    }));
  }

  function clearSelection() {
    generation++;
    publish(null);
    source = null;
    open.disabled = true;
    detail.replaceChildren();
    listing.replaceChildren();
    if (context.document.result?.kind === "capture") {
      raw.textContent = "";
      context.document.result = null;
    }
    context.requests[id] = selection();
  }

  function reset() {
    clearSelection();
    context.document.readOnly = true;
    input.value = "";
    context.requests["packets.view"] = {};
    const reason = context.registry.reason(id, context);
    input.disabled = Boolean(reason);
    status.textContent = reason || "Choose a PCAP or PCAPNG file up to 2 MiB and 32,768 frames. Read-only.";
  }

  input.onchange = async () => {
    clearSelection();
    const version = generation;
    const file = input.files[0];
    if (!file || !file.size || file.size > 2 * 1024 * 1024) {
      status.textContent = "Choose a nonempty capture up to 2 MiB.";
      return;
    }
    try {
      const bytes = await file.arrayBuffer();
      if (version !== generation) return;
      source = new Uint8Array(bytes);
      context.requests[id] = part("", 0);
      status.textContent = file.name + " · " + file.size + " bytes · Open a read-only copy on this computer. " +
        "The temporary view expires after 30 minutes of inactivity.";
      open.disabled = false;
    } catch {
      if (version === generation) status.textContent = "Cannot read this file. Choose another capture.";
    }
  };

  function display(result) {
    const {fileRef, frames, selected, total, capturedHex, byteOffset, remaining} = result;
    const current = frames.find(row => row.id === selected);
    const focus = listing.contains(doc.activeElement);
    const choose = (row, start = 0) => send(selection(fileRef, row, start));
    source = null;
    input.value = "";
    open.disabled = true;
    context.requests[id] = selection(fileRef, selected || 1, byteOffset);
    detail.replaceChildren();
    listing.replaceChildren();
    const drops = result.reportedDrops ?? "unknown";
    status.textContent = result.format + " · Read-only · " + total + " frames · Reported drops " + drops;
    if (!current) {
      detail.textContent = "This capture has no frames.";
      return;
    }

    const navigation = bar(detail);
    const first = frames[0].id;
    const last = frames.at(-1).id;
    button(navigation, "Previous page", () => choose(first - 1)).disabled = first === 1;
    add(navigation, "span", first + "–" + last + " of " + total);
    button(navigation, "Next page", () => choose(last + 1)).disabled = last === total;
    const missing = current.original - current.captured;
    const summary = "Frame " + selected + " · Record offset " + current.offset + " · " +
      current.captured + " bytes captured";
    add(navigation, "strong", summary + (missing ? " · " + missing + " bytes missing" : ""));
    if (byteOffset || remaining) {
      button(navigation, "Previous bytes", () => choose(selected, byteOffset - 4096))
        .disabled = !byteOffset;
      button(navigation, "Next bytes", () => choose(selected, byteOffset + 4096))
        .disabled = !remaining;
      add(navigation, "span", remaining + " bytes follow");
    }
    const dump = add(detail, "pre");
    dump.setAttribute("aria-label", "Frame bytes");
    dump.tabIndex = 0;
    Object.assign(dump.style, {maxHeight: "144px", overflow: "auto", padding: "8px",
      background: "var(--header)", font: "13px/20px Consolas, monospace", userSelect: "text"});
    const lines = [];
    for (let pos = 0; pos < capturedHex.length; pos += 32) {
      const address = (byteOffset + pos / 2).toString(16).padStart(8, "0");
      lines.push(address + "   " + capturedHex.slice(pos, pos + 32).match(/../g).join(" "));
    }
    dump.textContent = lines.join("\n") || "No captured bytes.";

    const table = add(listing, "table");
    table.setAttribute("aria-label", "Capture frames");
    table.setAttribute("aria-rowcount", total + 1);
    table.style.font = "13px Consolas, monospace";
    const head = add(add(table, "thead"), "tr");
    for (const title of ["Frame", "Section", "Interface", "Link type", "Time (s)", "Offset", "Captured", "Original"]) {
      add(head, "th", title).style.textAlign = "right";
    }
    const body = add(table, "tbody");
    for (const row of frames) {
      const tr = add(body, "tr");
      tr.setAttribute("aria-rowindex", row.id + 1);
      tr.setAttribute("aria-selected", row === current);
      if (row === current) tr.style.background = "var(--selection)";
      const cell = add(tr, "td");
      cell.style.textAlign = "right";
      const select = button(cell, row.id, () => choose(row.id));
      select.setAttribute("aria-label", "Frame " + row.id);
      if (focus && row === current) select.focus();
      for (const value of [row.section, row.interface, row.link, row.time ?? "Unknown",
        row.offset, row.captured, row.original]) {
        add(tr, "td", value).style.textAlign = "right";
      }
    }
  }

  host.addEventListener("result", event => {
    const result = event.detail;
    if (result?.kind !== "capture") return;
    if (result.selectionId != null && result.selectionId !== generation) {
      raw.textContent = "";
      context.document.result = null;
      return;
    }
    if (result.received && source) {
      status.textContent = result.received + " of " + source.length + " bytes received.";
      open.disabled = true;
      void send(part(result.fileRef, result.received));
    } else if (result.frames) {
      const name = result.selectionId === generation && source ? input.files[0]?.name : null;
      display(result);
      publish(result, name);
    } else if (result.error) {
      source = null;
      input.value = "";
      open.disabled = true;
      context.requests[id] = selection();
      status.textContent = result.error;
    }
  }, {signal: life.signal});

  reset();
  return {
    update(next) {
      context = next;
      reset();
    },
    unmount() {
      clearSelection();
      life.abort();
      input.onchange = null;
      open.onclick = null;
      raw.style.cssText = originalStyle;
      context.document.readOnly = originalReadOnly;
      delete context.requests[id];
      delete context.requests["packets.view"];
      root.replaceChildren();
    }
  };
});
