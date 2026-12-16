WorkspaceRoutes.registerExtension("inventory", "wire-trace", (root, context) => {
  "use strict";

  const id = "inventory.trace";
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const terminal = doc.getElementById("dock-tab-terminal-pane");
  const raw = host.querySelector('.work-results pre[aria-label="Result"]');
  const originalHeight = raw?.style.maxBlockSize;
  const originalOverflow = raw?.style.overflow;
  const labels = {
    definitely_not_written: "Not written",
    delivery_uncertain: "Delivery uncertain",
    host_write_complete: "Host write complete"
  };
  const life = new AbortController();
  const {signal} = life;
  let capture = "[]";
  let selection = 0;
  let presented;

  function add(parent, tag, text = "", className = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = className;
    parent.append(node);
    return node;
  }

  const panel = add(root, "div");
  panel.dataset.workspace = "";
  panel.style.padding = "var(--ws-gap-sm)";
  const form = add(panel, "form", "", "dock-line");
  const file = add(form, "input");
  file.type = "file";
  file.accept = ".json";
  file.setAttribute("aria-label", "Saved trace file");
  const term = add(form, "input");
  term.type = "search";
  term.autocomplete = "off";
  term.maxLength = 256;
  term.placeholder = "Find in redacted text";
  term.setAttribute("aria-label", term.placeholder);
  const filter = add(form, "select");
  filter.setAttribute("aria-label", "Receipt filter");
  add(filter, "option", "All records").value = "";
  add(filter, "option", "All receipts").value = "all";
  for (const [value, label] of Object.entries(labels)) add(filter, "option", label).value = value;
  const submit = add(form, "button", "Read serial trace");
  const status = add(panel, "p", "", "ws-secondary");
  status.setAttribute("role", "status");
  status.style.marginBlock = "var(--ws-gap-xs)";
  const help = add(panel, "details");
  add(help, "summary", "Trace file format");
  add(help, "p", "Choose a JSON array up to 48 KiB and 1,024 line breaks. Order records by at_ms. " +
    "Each needs a session ID in session. Blocks use channel, direction, sequence and hexadecimal data. " +
    "Receipts use disposition, bytes_requested and optional bytes_reported. " +
    "Use definitely_not_written, delivery_uncertain or host_write_complete for disposition.");
  const output = add(terminal || panel, "section");
  output.setAttribute("aria-label", "Serial trace results");
  output.dataset.workspace = "";
  output.style.padding = "var(--ws-gap-sm)";
  output.style.overflow = "auto";
  output.style.maxBlockSize = "var(--ws-pane-min)";

  function draft() {
    ++selection;
    clearResult();
    const reason = context.registry.reason(id, context);
    submit.disabled = !!reason || capture === null;
    file.disabled = term.disabled = filter.disabled = !!reason;
    if (submit.disabled) {
      delete context.requests[id];
      if (reason) status.textContent = reason;
      return;
    }
    context.requests[id] = {capture, term: term.value, receipt: filter.value, selection};
    status.textContent = file.files.length ? "Search covers redacted text only." :
      "Read without a file to check connection status.";
  }

  file.addEventListener("change", async () => {
    const selected = file.files[0];
    capture = selected ? null : "[]";
    draft();
    if (!selected) return;
    if (selected.size > 48 * 1024) {
      status.textContent = "Choose a trace no larger than 48 KiB.";
      return;
    }
    status.textContent = "Reading file…";
    try {
      const text = await selected.text();
      if (signal.aborted || file.files[0] !== selected) return;
      if (new TextEncoder().encode(JSON.stringify(text)).length > 60000) {
        status.textContent = "The encoded trace is too large. Choose a smaller file.";
        return;
      }
      capture = text;
      draft();
    } catch {
      if (!signal.aborted && file.files[0] === selected) status.textContent = "Cannot read this file.";
    }
  }, {signal});
  term.addEventListener("input", draft, {signal});
  filter.addEventListener("change", draft, {signal});
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (submit.disabled) return;
    const request = context.requests[id];
    await context.invoke(id, request);
  }, {signal});

  function describe(span) {
    if (span.kind === "receipt") {
      return labels[span.disposition] + " · " + (span.bytes_reported ?? "unknown") +
        " of " + span.bytes_requested + " bytes reported";
    }
    if (span.kind === "gap") return span.text + " · missing blocks " + (span.missing_blocks ?? "unknown");
    return span.text + (span.hex === null ? " · hex withheld" : "");
  }

  function clearResult() {
    output.replaceChildren();
    if (presented && raw) {
      if (context.document.result === presented) raw.textContent = "";
      raw.style.maxBlockSize = originalHeight;
      raw.style.overflow = originalOverflow;
    }
    presented = null;
  }

  function show({detail}) {
    if (presented) status.textContent = "";
    clearResult();
    if (!detail?.spans || !detail.connections || !detail.matches) return;
    presented = detail;
    if (detail.selection !== selection) {
      clearResult();
      return;
    }
    if (raw) {
      raw.style.maxBlockSize = getComputedStyle(panel).getPropertyValue("--ws-pane-min");
      raw.style.overflow = "auto";
      raw.scrollTop = 0;
    }
    const {connections, spans, matches} = detail;
    const links = connections.map(row => row.port + (row.connected ? " connected" : " disconnected"));
    add(output, "strong", "At last read · " + (links.join(" · ") || "No authorized devices"));
    status.textContent = "Showing " + matches.length + " of " + spans.length + " · Gaps " +
      spans.filter(span => span.kind === "gap").length + " · Hex withheld " +
      spans.filter(span => span.kind === "text" && span.hex === null).length;
    if (spans.some(span => span.kind === "receipt")) {
      add(output, "p", "Host receipts do not confirm device delivery.", "ws-warning");
    }
    if (matches.length) {
      const table = add(output, "table");
      table.setAttribute("aria-label", "Matching trace records");
      const head = add(add(table, "thead"), "tr");
      for (const label of ["Time", "Session", "Stream", "Record", "Redacted output"]) {
        add(head, "th", label).scope = "col";
      }
      const body = add(table, "tbody");
      for (const index of matches) {
        const span = spans[index];
        const row = add(body, "tr");
        add(row, "td", span.at_ms + " ms");
        add(row, "td", span.session);
        add(row, "td", span.channel + " " + span.direction);
        add(row, "td", span.kind);
        add(add(row, "td"), "span", describe(span));
      }
    } else if (spans.length) {
      add(output, "p", "No records match this search.");
    }
    output.scrollTop = 0;
    if (terminal) context.emit("openDock", {pane: "terminal"});
  }

  host.addEventListener("result", show, {signal});
  // Menu and palette refusals reach the announcement without a result event.
  const announcement = doc.getElementById("command-announcement");
  const refusal = new MutationObserver(() => {
    if (announcement.textContent && presented) {
      clearResult();
      status.textContent = "No current result. Check access and reopen Inventory.";
    }
  });
  if (announcement) refusal.observe(announcement, {childList: true});

  function update(next) {
    clearResult();
    delete context.requests[id];
    context = next;
    form.reset();
    capture = "[]";
    for (const node of [panel, output]) node.dataset.theme = doc.body.dataset.theme || "dark";
    draft();
  }
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      refusal.disconnect();
      clearResult();
      delete context.requests[id];
      output.remove();
      root.replaceChildren();
    }
  };
});
