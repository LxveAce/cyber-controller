"use strict";

WorkspaceRoutes.registerExtension("packets", "wire-fields", (root, initial) => {
  const id = "packets.fields";
  const doc = root.ownerDocument;
  const win = doc.defaultView;
  const host = root.closest("#document") || root.parentElement;
  const life = new AbortController();
  let context;
  let view = null;
  let tree = null;
  let pending = null;

  function add(parent, tag, text = "", className = "") {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, label, action) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.addEventListener("click", action, {signal: life.signal});
    return node;
  }

  root.dataset.workspace = "";
  root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
  const status = add(root, "p", "", "ws-status");
  status.setAttribute("role", "status");
  const controls = add(root, "div", "", "actions");
  const show = button(controls, "Show frames", () => read({cursor: "", expression: typed()}));
  const back = button(controls, "Previous frames", () => read({cursor: view.history.at(-1)}));
  const forward = button(controls, "Next frames", () => read({cursor: view.nextCursor}));
  const range = add(controls, "span", "", "ws-secondary");
  const diagnostic = add(root, "div");
  diagnostic.id = "wire-fields-diagnostic";
  const listing = add(root, "div");
  const fields = add(root, "div");
  const note = add(root, "p", "", "ws-secondary");

  // The display filter above the results belongs to the page. It is read, never replaced.
  const filter = () => host.querySelector(".work-results label input");
  const typed = () => context.requests["context.filter"]?.expression ?? filter()?.value ?? "";
  const capture = () => context.hasTable && context.context === "grid";

  function unavailable() {
    if (!capture()) return "Open a capture, then open its decoded fields.";
    if (!context.connected || !win.navigator.onLine) return "Offline. Reconnect to read fields.";
    return context.registry.reason(id, context);
  }

  function controlsFor(reason = unavailable()) {
    const blocked = Boolean(reason || pending);
    show.disabled = blocked;
    back.disabled = blocked || !view?.history.length;
    forward.disabled = blocked || !view?.nextCursor;
    controls.hidden = !capture();
  }

  async function read(change) {
    if (pending || unavailable()) return;
    const request = {expression: view?.expression ?? typed(), cursor: view?.cursor ?? "", frame: 0,
      ...change};
    context.requests[id] = request;
    const ticket = pending = {};
    controlsFor();
    let reply;
    try {
      reply = await context.invoke(id, request);
    } finally {
      if (pending === ticket) {
        pending = null;
        controlsFor();
        if (!reply) status.textContent = "Fields unavailable. Open the capture again from Packets.";
      }
    }
  }

  function showPage(query, expression, cursor) {
    const input = filter();
    if (!query.valid) {
      const {start, end} = query.diagnostic;
      win.CCQuery.showDiagnostic(diagnostic, {diagnostic: query.diagnostic, result: view?.page,
        applied: view?.expression ?? ""});
      if (input && input.value === expression) {
        input.setAttribute("aria-invalid", "true");
        input.setAttribute("aria-describedby", diagnostic.id);
        input.focus();
        input.setSelectionRange(start, Math.max(start, end));
      }
      return;
    }
    diagnostic.textContent = "";
    input?.removeAttribute("aria-invalid");
    let history = [];
    if (view?.expression === expression) {
      if (cursor && cursor === view.nextCursor) history = [...view.history, view.cursor];
      else if (cursor === view.history.at(-1)) history = view.history.slice(0, -1);
    }
    view = {expression, cursor, history, page: query.page, nextCursor: query.nextCursor};
    const start = Number.parseInt(cursor, 10) || 0;
    range.textContent = query.page.length
      ? "Frames " + (start + 1) + "–" + (start + query.page.length) + " of " + query.matched +
        " matching · " + query.total + " in the capture"
      : "No frames match · " + query.total + " in the capture";
    status.textContent = expression ? "Display filter: " + expression : "All frames";
    listing.replaceChildren();
    clearDetails();
    if (query.page.length) list(query.page);
    controlsFor();
  }

  function list(rows) {
    const table = add(listing, "table", "", "ws-data");
    table.setAttribute("aria-label", "Frames with decoded fields");
    const head = add(add(table, "thead"), "tr");
    for (const title of ["Frame", "Protocols", "Captured", "Original", "Time (s)"]) add(head, "th", title);
    const body = add(table, "tbody");
    for (const row of rows) {
      const line = add(body, "tr");
      const number = row["frame.number"];
      line.dataset.frame = number;
      const open = button(add(line, "td"), String(number), () => {
        for (const other of body.querySelectorAll("[aria-selected]")) other.removeAttribute("aria-selected");
        line.setAttribute("aria-selected", "true");
        read({frame: number});
      });
      open.setAttribute("aria-label", "Frame " + number);
      for (const key of ["frame.protocols", "frame.cap_len", "frame.len", "frame.time"]) {
        add(line, "td", row[key] === "" ? "Undecoded" : String(row[key] ?? "Unknown"));
      }
    }
  }

  function inspect(result) {
    tree?.destroy();
    fields.replaceChildren();
    const bytes = Uint8Array.from(result.bytesHex.match(/../g) || [], pair => Number.parseInt(pair, 16));
    fields.style.blockSize = win.getComputedStyle(root).getPropertyValue("--ws-dock-open");
    tree = win.CCTreeSplit.mount(fields, {documentId: context.documentId, revision: context.revision,
      recordId: "frame-" + result.frame, paths: result.paths, byteSpans: result.byteSpans, bytes});
    const notes = ["Frame " + result.frame + " · " + result.captured + " of " + result.original +
      " bytes captured"];
    if (result.original > result.captured) notes.push((result.original - result.captured) + " bytes not captured");
    if (result.bytesWithheld) notes.push(result.bytesWithheld + " bytes not shown");
    note.textContent = notes.join(" · ");
    note.className = notes.length > 1 ? "ws-warning" : "ws-secondary";
  }

  host.addEventListener("capture-selection", ({detail: {result}}) => {
    if (capture()) return;
    clear(unavailable());
    if (!result) return;
    if (result.fieldsUnavailable) {
      status.textContent = result.fieldsUnavailable;
      return;
    }
    const link = add(fields, "a", "Open decoded fields of this capture");
    const href = context.router.resolve("/work/analyze/packets").href + "?file=" +
      encodeURIComponent(result.fileRef);
    link.href = href;
    fields.append(" · ");
    const protocols = add(fields, "a", "Open protocols");
    protocols.href = href + "&pane=protocols";
    status.textContent = "Read-only capture.";
  }, {signal: life.signal});

  function clearDetails() {
    tree?.destroy();
    tree = null;
    fields.replaceChildren();
    fields.style.blockSize = "";
    note.textContent = "";
  }

  function clear(message) {
    view = null;
    clearDetails();
    listing.replaceChildren();
    diagnostic.replaceChildren();
    range.textContent = "";
    filter()?.removeAttribute("aria-invalid");
    status.textContent = message;
  }

  host.addEventListener("result", ({detail: result}) => {
    if (!result || typeof result !== "object") return;
    if (!capture()) return;
    if (result.kind === "fields") {
      if (result.query) showPage(result.query, result.expression, result.cursor);
      else if (context.scope !== "protocols" && Number.isSafeInteger(result.frame)) inspect(result);
    } else if (typeof result.valid === "boolean" && Array.isArray(result.page)) {
      showPage(result, context.requests["context.filter"]?.expression ?? "", "");
    }
  }, {signal: life.signal});

  function update(next) {
    context = next;
    pending = null;
    context.requests[id] = {expression: typed(), cursor: "", frame: 0};
    const reason = unavailable();
    clear(reason || "Read-only capture. Apply a display filter or show every frame.");
    controlsFor(reason);
  }

  win.addEventListener("offline", () => update(context), {signal: life.signal});
  win.addEventListener("online", () => update(context), {signal: life.signal});
  update(initial);
  return {
    update,
    unmount() {
      life.abort();
      pending = null;
      clear("");
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
