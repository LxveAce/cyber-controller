(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("./query.js"), require("./tree-split.js"));
  } else root.CCContext = factory(root.CCQuery, root.CCTreeSplit);
})(globalThis, function (query, tree) {
  "use strict";

  const catalog = {
    pages: ["context"], contexts: ["grid", "tree", "bytes"],
    roles: ["operator", "viewer"], capabilities: ["clipboard"],
    handlers: ["context.filter", "context.add", "context.copy", "context.bytes"]
  };

  function indexRecord(record) {
    const { roots, covering } = tree.indexFields(record);
    const rows = [];
    const privateSpans = [];
    const pending = roots.slice().reverse();
    while (pending.length) {
      const field = pending.pop();
      if (field.parent?.private) field.private = true;
      if (field.private && field.span) privateSpans.push(field.span);
      rows.push(field);
      for (let i = field.children.length - 1; i >= 0; i--) pending.push(field.children[i]);
    }

    function select(source, node) {
      if (!node) return { source };
      const id = node.id ?? (node.path.every(part => typeof part === "string") ?
        node.path.join(".") : undefined);
      const { label, type, truncated, value } = node;
      return { source, field: { id, label, type, truncated, private: node.private }, value };
    }

    return {
      row: index => select("tree", rows[index]),
      bytes(range) {
        const { start, end } = range;
        if (!record.bytes || !Number.isSafeInteger(start) || !Number.isSafeInteger(end) ||
            start < 0 || end <= start || end > record.bytes.length) {
          return { source: "bytes", reason: "Select captured bytes." };
        }
        if (privateSpans.some(span => start < span.end && end > span.start)) {
          return { source: "bytes", reason: "Private field unavailable." };
        }
        const selection = select("bytes", covering(range));
        selection.byteSpan = { start, end };
        selection.bytes = record.bytes.slice(start, end);
        return selection;
      }
    };
  }

  function request(handler, { field, value, bytes }, expression) {
    if (handler === "context.bytes") {
      if (!bytes?.length) throw new TypeError("Select captured bytes.");
      return { text: Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join(" ") };
    }
    if (!field) throw new TypeError("No field covers this selection.");
    if (field.truncated) throw new TypeError("Select a complete field.");
    if (field.type === "integer" && Number.isSafeInteger(value)) field = { ...field, type: "number" };
    if (handler === "context.add") {
      return { expression: query.addToFilter(expression, field, value) };
    }
    const clause = query.filterByValue(field, value);
    return handler === "context.copy" ? { text: String(value) } : { expression: clause };
  }

  function actions(current, selection) {
    const { registry, role, host, documentId, revision, expression = "" } = current;
    const access = { ...current, context: selection.source };
    return registry.commands.filter(command =>
      catalog.handlers.includes(command.handler) && command.context.includes(selection.source) &&
      command.roles.includes(role) && command.hosts.includes(host)
    ).map(command => {
      const reason = registry.reason(command.id, access) || selection.reason ||
        ((selection.hidden || current.selection?.hidden) && "Show the hidden selection first.") ||
        (selection.field?.private && "Private field unavailable.");
      if (reason) return { command, reason };
      try {
        const data = request(command.handler, selection, expression);
        const event = Object.freeze({ id: command.id, registryRevision: registry.revision,
          documentId, revision, request: Object.freeze(data) });
        registry.resolve(event, access);
        return { command, event };
      } catch (error) {
        return { command, reason: error instanceof TypeError ? error.message : "Command unavailable." };
      }
    });
  }

  function gridCell(cell, state, revision) {
    const row = cell.parentElement;
    const index = Number(row.getAttribute("aria-rowindex")) - 2 - state.start;
    const column = Array.prototype.indexOf.call(row.children, cell);
    const field = state.columns.filter(item => !item.hidden)[column];
    if (state.status !== "ready" || state.revision !== revision || !field || !state.page[index]) {
      return { source: "grid", reason: "Refresh the table." };
    }
    return { source: "grid", hidden: state.hidden, field, value: state.page[index][field.id] };
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const view = doc.defaultView;
    const listeners = new AbortController();
    const { signal } = listeners;
    const menu = doc.createElement("div");
    menu.className = "ws-context";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", "Field actions");
    menu.setAttribute("popover", "manual");
    let index = context.record && indexRecord(context.record);
    let opener;

    function target(element) {
      const cell = element.closest('[data-offset], [role="gridcell"], [role="treeitem"]');
      if (!cell || !root.contains(cell)) return;
      if (context.grid && cell.closest(".cc-grid")) {
        const state = context.grid.state();
        return { cell, selection: gridCell(cell, state, context.revision),
          expression: context.expression ?? state.expression };
      }
      if (!index || !cell.closest(".ws-split")) return;
      const { record } = context;
      const source = cell.hasAttribute("data-offset") ? "bytes" : "tree";
      if (record.documentId !== context.documentId || record.revision !== context.revision) {
        return { cell, selection: { source, reason: "Refresh the record." } };
      }
      if (source === "tree") {
        const row = Array.prototype.indexOf.call(cell.parentElement.children, cell);
        return { cell, selection: index.row(row) };
      }
      const grid = cell.closest('[role="grid"]');
      const offset = Number(cell.dataset.offset);
      const hex = grid.querySelector('[role="gridcell"][data-offset="' + offset + '"]');
      if (!hex) return;
      let start = offset;
      let end = start + 1;
      if (hex.getAttribute("aria-selected") === "true") {
        const marked = grid.querySelectorAll('[role="gridcell"][aria-selected="true"]');
        start = Number(marked[0].dataset.offset);
        end = Number(marked[marked.length - 1].dataset.offset) + 1;
      }
      return { cell: hex, selection: index.bytes({ start, end }) };
    }

    function close(restore = true, command = null) {
      if (!opener) return;
      const previous = opener;
      opener = null;
      menu.remove();
      menu.replaceChildren();
      if (restore && previous.isConnected) previous.focus({ preventScroll: true });
      const { documentId, revision, emit } = context;
      emit(Object.freeze(command ? { type: "invoke", documentId, revision, command } :
        { type: "dismiss", documentId, revision }));
    }

    function focus(button) {
      for (const item of menu.children) item.tabIndex = item === button ? 0 : -1;
      button.focus();
    }

    function invoke(button, cell, selection, event) {
      if (opener !== cell || !menu.contains(button)) return;
      const live = root.contains(cell) && target(cell)?.selection;
      if (!live || live.hidden || live.reason || live.field?.private ||
          live.field?.id !== selection.field?.id || live.value !== selection.value ||
          live.byteSpan?.start !== selection.byteSpan?.start ||
          live.byteSpan?.end !== selection.byteSpan?.end) return close();
      try {
        context.registry.resolve(event, { ...context, context: live.source });
      } catch {
        return close();
      }
      close(true, event);
    }

    function open(element, point) {
      if (signal.aborted || element.isContentEditable ||
          element.closest("input,textarea,select,[role=textbox],[role=terminal]")) return false;
      const hit = target(element);
      if (!hit) return false;
      const { cell, selection, expression = context.expression } = hit;
      const items = actions({ ...context, expression }, selection);
      if (!items.length) return false;
      close(false);
      opener = cell;
      for (const { command, event, reason } of items) {
        const button = doc.createElement("button");
        button.type = "button";
        button.setAttribute("role", "menuitem");
        button.textContent = command.label;
        if (command.confirmation === "required") {
          const risk = doc.createElement("span");
          risk.className = "ws-danger";
          risk.textContent = [...command.dangerClass, ...command.qualifiers].join(" ");
          button.append(risk);
        }
        if (reason) {
          button.setAttribute("aria-disabled", "true");
          const detail = doc.createElement("span");
          detail.className = "ws-status";
          detail.textContent = reason;
          button.append(detail);
        } else {
          button.onclick = () => invoke(button, cell, selection, event);
        }
        menu.append(button);
      }
      root.append(menu);
      menu.showPopover?.();
      const rect = cell.getBoundingClientRect();
      const x = point?.clientX ?? rect.left;
      const y = point?.clientY ?? rect.bottom;
      const size = menu.getBoundingClientRect();
      menu.style.left = Math.max(0, Math.min(x, view.innerWidth - size.width)) + "px";
      menu.style.top = Math.max(0, y + size.height <= view.innerHeight ? y :
        (point?.clientY ?? rect.top) - size.height) + "px";
      focus(menu.firstElementChild);
      return true;
    }

    root.addEventListener("contextmenu", event => {
      if (menu.contains(event.target) || open(event.target, event)) event.preventDefault();
    }, { signal });
    root.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.ctrlKey || event.altKey || event.metaKey) return;
      const key = event.key;
      if (!menu.contains(event.target)) {
        if (!(key === "ContextMenu" || (key === "F10" && event.shiftKey)) || !open(event.target)) return;
      } else if (key === "Tab") {
        close();
        return;
      } else if (key === "Escape") close();
      else if (key === "Home") focus(menu.firstElementChild);
      else if (key === "End") focus(menu.lastElementChild);
      else if (key === "ArrowDown") focus(event.target.nextElementSibling || menu.firstElementChild);
      else if (key === "ArrowUp") focus(event.target.previousElementSibling || menu.lastElementChild);
      else return;
      event.preventDefault();
      event.stopPropagation();
    }, { signal });
    function outside(event) {
      if (!menu.contains(event.target)) close(false);
    }
    doc.addEventListener("pointerdown", outside, { signal, capture: true });
    doc.addEventListener("focusin", outside, { signal });
    view.addEventListener("resize", () => close(), { signal });

    return {
      open, close: () => close(),
      update(snapshot) {
        if (signal.aborted || snapshot.documentId !== context.documentId ||
            !Number.isSafeInteger(snapshot.revision) || snapshot.revision < context.revision) return false;
        close();
        if (snapshot.record !== context.record) index = snapshot.record && indexRecord(snapshot.record);
        context = snapshot;
        return true;
      },
      destroy() {
        listeners.abort();
        close();
      }
    };
  }

  return Object.freeze({ version: 1, catalog, indexRecord, actions, mount });
});
