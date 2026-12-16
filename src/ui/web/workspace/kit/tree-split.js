(function (root) {
  "use strict";

  const key = path => JSON.stringify(path);
  const hex = (n, digits) => n.toString(16).padStart(digits, "0");
  const validSpan = ({ start, end }, length) =>
    Number.isSafeInteger(start) && Number.isSafeInteger(end) &&
    start >= 0 && start < end && end <= length;

  function indexFields({ paths = [], byteSpans = [], bytes }) {
    const length = bytes?.length ?? Number.MAX_SAFE_INTEGER;
    const fields = new Map();
    const roots = [];
    for (const field of paths) {
      const { path, type } = field;
      if (!type || !Array.isArray(path) || !path.length ||
          !path.every(p => typeof p === "string" || Number.isSafeInteger(p))) {
        throw new TypeError("Expected a typed field path");
      }
      const id = key(path);
      if (fields.has(id)) throw new TypeError("Duplicate field path");
      fields.set(id, { ...field, path: Object.freeze([...path]), children: [], span: null });
    }
    for (const field of fields.values()) {
      const parent = fields.get(key(field.path.slice(0, -1)));
      if (!parent && field.path.length > 1) throw new TypeError("Missing field parent");
      field.parent = parent;
      (parent ? parent.children : roots).push(field);
    }
    for (const { path, start, end } of byteSpans) {
      const field = fields.get(key(path));
      if (!field || !validSpan({ start, end }, length)) continue;
      if (field.span) throw new TypeError("Duplicate field range");
      field.span = Object.freeze({ start, end });
    }

    function covering(range) {
      if (!validSpan(range, length)) return null;
      let best = null;
      let size = Infinity;
      for (const field of fields.values()) {
        const span = field.span;
        if (!span || span.start > range.start || span.end < range.end) continue;
        const width = span.end - span.start;
        if (width < size || (width === size && field.path.length > best.path.length)) {
          best = field;
          size = width;
        }
      }
      return best;
    }
    return { roots, covering };
  }

  function layout(width, ratio, min, otherMin, target) {
    const available = width - target;
    const max = available - otherMin;
    if (max < min) return null;
    const size = Math.max(min, Math.min(max, Math.round(available * ratio)));
    return { min, max, size, available };
  }

  function add(parent, tag, className, text = "") {
    const item = parent.ownerDocument.createElement(tag);
    item.className = className;
    item.textContent = text;
    parent.append(item);
    return item;
  }

  let nextId = 0;

  function createSplit(host, emit) {
    const id = "ws-split-" + ++nextId;
    const box = add(host, "div", "ws-split");
    const tabs = add(box, "div", "ts-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Record details");
    const left = add(box, "section", "ts-pane");
    const bar = add(box, "div", "ts-bar");
    const right = add(box, "section", "ts-pane");
    const panes = [left, right];
    const titles = ["Fields", "Bytes"];
    const buttons = panes.map((pane, i) => {
      pane.id = id + "-" + i;
      pane.setAttribute("aria-label", titles[i]);
      add(pane, "header", "ws-header", titles[i]);
      const button = add(tabs, "button", "", titles[i]);
      button.type = "button";
      button.setAttribute("role", "tab");
      button.setAttribute("aria-controls", pane.id);
      button.onclick = () => activate(i);
      button.onkeydown = event => {
        if (modified(event)) return;
        if (event.key === "Home") activate(0);
        else if (event.key === "End") activate(1);
        else if (["ArrowRight", "ArrowLeft"].includes(event.key)) activate(1 - i);
        else return;
        event.preventDefault();
      };
      return button;
    });
    bar.tabIndex = 0;
    bar.title = "Resize fields. Double-click to reset.";
    bar.setAttribute("role", "separator");
    bar.setAttribute("aria-orientation", "vertical");
    bar.setAttribute("aria-label", "Fields width");
    bar.setAttribute("aria-controls", left.id);

    const style = box.ownerDocument.defaultView.getComputedStyle(box);
    const token = name => parseFloat(style.getPropertyValue("--ws-" + name));
    const defaultRatio = token("packet-tree") / 100;
    let ratio = defaultRatio;
    let limits = {};
    let bounds;
    let active = 0;
    let drag;

    function activate(i) {
      active = i;
      arrange();
      buttons[i].focus();
    }

    function arrange() {
      const minimum = token("pane-min");
      const min = name => Math.max(minimum, limits[name] ?? minimum);
      bounds = style.getPropertyValue("--ws-details-mode").trim() === "tabs" ? null :
        layout(box.clientWidth, ratio, min("fields"), min("bytes"), token("splitter-target"));
      const focused = box.ownerDocument.activeElement;
      const compact = !bounds;
      box.classList.toggle("ts-compact", compact);
      if (compact && !bar.hidden) active = right.contains(focused) ? 1 : 0;
      bar.hidden = compact;
      tabs.hidden = !compact;
      panes.forEach((pane, i) => {
        pane.hidden = compact && i !== active;
        if (compact) pane.setAttribute("role", "tabpanel");
        else pane.removeAttribute("role");
        buttons[i].tabIndex = active === i ? 0 : -1;
        buttons[i].setAttribute("aria-selected", active === i);
      });
      if (compact) {
        drag = null;
        if (focused === bar) buttons[active].focus();
        return;
      }
      if (tabs.contains(focused)) bar.focus();
      const { min: low, max, size } = bounds;
      box.style.setProperty("--fields-width", size + "px");
      bar.setAttribute("aria-valuemin", low);
      bar.setAttribute("aria-valuemax", max);
      bar.setAttribute("aria-valuenow", size);
      bar.setAttribute("aria-valuetext", size + " pixels");
    }

    function resize(size) {
      ratio = Math.min(bounds.max, Math.max(bounds.min, size)) / bounds.available;
      arrange();
      emit("resize", { ratios: { fields: ratio } });
    }

    bar.onkeydown = event => {
      if (modified(event) || !bounds) return;
      const step = token("splitter-step");
      const moves = { ArrowLeft: -step, ArrowRight: step, Home: -Infinity, End: Infinity };
      if (!Object.hasOwn(moves, event.key)) return;
      event.preventDefault();
      resize(bounds.size + moves[event.key]);
    };
    bar.ondblclick = () => {
      ratio = defaultRatio;
      arrange();
      emit("reset", { ratios: { fields: ratio } });
    };
    bar.onpointerdown = event => {
      if (event.button !== 0 || !event.isPrimary || !bounds) return;
      bar.setPointerCapture(event.pointerId);
      drag = { id: event.pointerId, offset: event.clientX - bounds.size };
    };
    bar.onpointermove = event => {
      if (drag?.id === event.pointerId) resize(event.clientX - drag.offset);
    };
    bar.onlostpointercapture = () => { drag = null; };

    const view = box.ownerDocument.defaultView;
    const observer = new view.ResizeObserver(arrange);
    observer.observe(box);
    view.addEventListener("resize", arrange);
    return {
      left, right,
      update(snapshot) {
        limits = snapshot.limits ?? {};
        if (Number.isFinite(snapshot.ratios?.fields)) ratio = snapshot.ratios.fields;
        arrange();
      },
      destroy() {
        observer.disconnect();
        view.removeEventListener("resize", arrange);
        box.remove();
      }
    };
  }

  function modified(event) {
    return event.altKey || event.ctrlKey || event.metaKey || event.shiftKey;
  }

  function createBytes(pane, select) {
    const grid = add(pane, "div", "ts-bytes ws-data");
    grid.setAttribute("role", "grid");
    grid.setAttribute("aria-label", "Bytes in hex and ASCII");
    grid.setAttribute("aria-multiselectable", "true");
    const status = add(pane, "div", "ts-status ws-status");
    status.setAttribute("role", "status");
    const view = pane.ownerDocument.defaultView;
    let bytes = [];
    let columns = 0;
    let cursor = 0;
    let anchor = 0;
    let range;
    let cells = [];

    function highlight(span, reveal) {
      range = span;
      if (span && reveal) cursor = anchor = span.start;
      cells.forEach(({ cell, ascii }, offset) => {
        const selected = !!span && offset >= span.start && offset < span.end;
        cell.tabIndex = offset === cursor ? 0 : -1;
        cell.setAttribute("aria-selected", selected);
        ascii.classList.toggle("ts-mark", selected);
      });
      if (reveal && span && cells[cursor]) {
        if (grid.contains(grid.ownerDocument.activeElement)) cells[cursor].cell.focus();
        cells[cursor].cell.scrollIntoView({ block: "nearest" });
      }
      if (!span) {
        status.textContent = "No byte range";
        return;
      }
      const count = span.end - span.start;
      status.textContent = "Offset 0x" + hex(span.start, 4) +
        (count > 1 ? "–0x" + hex(span.end - 1, 4) : "") +
        " · " + count + (count === 1 ? " byte" : " bytes");
    }

    function render() {
      if (!grid.clientWidth || !bytes.length) return;
      const style = view.getComputedStyle(grid);
      const space = grid.clientWidth - 2 * parseFloat(style.paddingLeft);
      const cellWidth = parseFloat(style.getPropertyValue("--ws-row-height"));
      const gap = parseFloat(style.getPropertyValue("--ws-gap-md"));
      const digits = hex(bytes.length - 1, 4).length;
      const charWidth = parseFloat(style.fontSize);
      const fit = (space - digits * charWidth - 2 * gap) / (cellWidth + charWidth);
      const count = [16, 8, 4, 2, 1].find(n => n <= fit) ?? 1;
      if (count === columns) return;
      const focused = grid.contains(grid.ownerDocument.activeElement);
      if (cells.length) observer.unobserve(cells[0].cell);
      columns = count;
      cells = [];
      grid.replaceChildren();
      for (let start = 0; start < bytes.length; start += columns) {
        const row = add(grid, "div", "ts-line");
        row.setAttribute("role", "row");
        add(row, "span", "ws-secondary", hex(start, digits)).setAttribute("role", "rowheader");
        const text = add(row, "span", "ts-ascii");
        text.setAttribute("aria-hidden", "true");
        for (let i = start; i < Math.min(start + columns, bytes.length); i++) {
          const value = bytes[i];
          const cell = add(row, "span", "ts-hex", hex(value, 2));
          cell.setAttribute("role", "gridcell");
          cell.setAttribute("aria-label", "Offset " + i + ", hex " + cell.textContent);
          const ascii = add(text, "span", "", value >= 32 && value < 127 ? String.fromCharCode(value) : ".");
          cell.dataset.offset = ascii.dataset.offset = i;
          cells.push({ cell, ascii });
        }
        text.style.marginInlineStart = "calc(var(--ws-gap-md) + " +
          (start + columns - cells.length) + " * var(--ws-row-height))";
      }
      observer.observe(cells[0].cell);
      highlight(range, false);
      if (focused) cells[cursor].cell.focus();
    }

    function move(to, extend) {
      cursor = Math.max(0, Math.min(to, bytes.length - 1));
      if (!extend) anchor = cursor;
      cells[cursor].cell.focus();
      select({ start: Math.min(anchor, cursor), end: Math.max(anchor, cursor) + 1 });
    }

    grid.onclick = event => {
      const offset = event.target.dataset.offset;
      if (offset != null) move(Number(offset), event.shiftKey);
    };
    grid.onkeydown = event => {
      if (event.altKey || event.ctrlKey || event.metaKey) return;
      const moves = { ArrowLeft: -1, ArrowRight: 1, ArrowDown: columns, ArrowUp: -columns,
        Home: -cursor, End: bytes.length, Enter: 0, " ": 0 };
      if (!Object.hasOwn(moves, event.key)) return;
      event.preventDefault();
      move(cursor + moves[event.key], event.shiftKey);
    };

    const observer = new view.ResizeObserver(render);
    observer.observe(grid);
    return {
      highlight,
      update(data) {
        bytes = data ?? [];
        const focused = grid.contains(grid.ownerDocument.activeElement);
        if (cells.length) observer.unobserve(cells[0].cell);
        cells = [];
        cursor = anchor = columns = 0;
        grid.replaceChildren();
        if (!bytes.length) grid.textContent = data ? "No bytes" : "Bytes unavailable";
        highlight(null, false);
        render();
        if (focused) cells[0]?.cell.focus();
      },
      destroy() { observer.disconnect(); }
    };
  }

  function mount(host, context) {
    const { documentId, emit = () => {} } = context;
    let revision = context.revision;
    let recordId;
    let length;
    let index;
    let visible;
    let all;
    let selected;
    let destroyed = false;

    function send(type, detail) {
      emit({ type, documentId, revision, recordId, ...detail });
    }

    const split = createSplit(host, send);
    const tree = add(split.left, "div", "ts-tree ws-data");
    tree.setAttribute("role", "tree");
    tree.setAttribute("aria-label", "Record fields");
    const bytes = createBytes(split.right, span => choose(index.covering(span), "bytes", span, false));

    function choose(field, source, byteSpan = field?.span ?? null, reveal = true) {
      if (selected) selected.row.setAttribute("aria-selected", false);
      selected = field;
      if (field) {
        for (let parent = field.parent; parent; parent = parent.parent) {
          if (!parent.expanded) toggle(parent);
        }
        field.row.setAttribute("aria-selected", true);
        field.row.scrollIntoView({ block: "nearest" });
      }
      for (const node of visible) node.row.tabIndex = node === (field ?? visible[0]) ? 0 : -1;
      if (source === "tree" || tree.contains(tree.ownerDocument.activeElement)) {
        (field ?? visible[0])?.row.focus();
      }
      bytes.highlight(byteSpan, reveal);
      send("select", { source, path: field?.path ?? null, fieldType: field?.type ?? null,
        span: field?.span ?? null, byteSpan, derived: !!field?.derived, truncated: !!field?.truncated });
    }

    function refresh() {
      visible = [];
      for (const node of all) {
        const parent = node.parent;
        node.row.hidden = !!parent && (parent.row.hidden || !parent.expanded);
        if (!node.row.hidden) visible.push(node);
      }
    }

    function toggle(node) {
      node.expanded = !node.expanded;
      node.row.setAttribute("aria-expanded", node.expanded);
      const icon = node.expanded ? "expanded" : "collapsed";
      node.disclosure.replaceChildren(root.CCWorkspaceTokens.symbol(icon));
      refresh();
      send(node.expanded ? "expand" : "collapse", { path: node.path });
    }

    function navigate(event, node) {
      if (modified(event)) return;
      const i = visible.indexOf(node);
      let target;
      switch (event.key) {
        case "ArrowUp": target = visible[i - 1]; break;
        case "ArrowDown": target = visible[i + 1]; break;
        case "Home": target = visible[0]; break;
        case "End": target = visible.at(-1); break;
        case "ArrowLeft":
          if (node.expanded) toggle(node);
          else target = node.parent;
          break;
        case "ArrowRight":
          if (node.expanded) target = node.children[0];
          else if (node.children.length) toggle(node);
          break;
        case "Enter":
        case " ": target = node; break;
        default: return;
      }
      event.preventDefault();
      if (target) choose(target, "tree");
    }

    function rows(siblings) {
      siblings.forEach((node, i) => {
        all.push(node);
        const row = add(tree, "div", "ts-field");
        node.row = row;
        row.tabIndex = -1;
        row.setAttribute("role", "treeitem");
        row.setAttribute("aria-selected", false);
        row.setAttribute("aria-level", node.path.length);
        row.setAttribute("aria-setsize", siblings.length);
        row.setAttribute("aria-posinset", i + 1);
        row.style.setProperty("--depth", node.path.length - 1);
        node.disclosure = add(row, "span", "ts-chevron");
        node.expanded = !!node.expanded && node.children.length > 0;
        if (node.children.length) {
          row.setAttribute("aria-expanded", node.expanded);
          node.disclosure.append(root.CCWorkspaceTokens.symbol(node.expanded ? "expanded" : "collapsed"));
        }
        const label = add(row, "span", "ts-label", node.label ?? node.path.at(-1));
        if (node.value != null && node.value !== "") add(label, "span", "ts-value", node.value);
        if (node.derived) add(label, "span", "ts-value ws-secondary", "Derived");
        if (node.truncated) add(label, "span", "ts-value ws-warning", "Truncated");
        row.onkeydown = event => navigate(event, node);
        row.onclick = event => {
          choose(node, "tree");
          if (node.children.length && node.disclosure.contains(event.target)) toggle(node);
        };
        rows(node.children);
      });
    }

    function update(snapshot) {
      if (destroyed || snapshot.documentId !== documentId ||
          !Number.isSafeInteger(snapshot.revision) || snapshot.revision < revision) return false;
      const next = indexFields(snapshot);
      const hadFocus = tree.contains(tree.ownerDocument.activeElement);
      index = next;
      revision = snapshot.revision;
      recordId = snapshot.recordId;
      length = snapshot.bytes?.length ?? Number.MAX_SAFE_INTEGER;
      selected = null;
      split.update(snapshot);
      tree.replaceChildren();
      all = [];
      rows(index.roots);
      refresh();
      if (visible.length) {
        visible[0].row.tabIndex = 0;
        if (hadFocus) visible[0].row.focus();
      } else {
        tree.textContent = "No fields";
      }
      bytes.update(snapshot.bytes);
      return true;
    }

    function selectBytes(request) {
      if (destroyed || request.documentId !== documentId || request.revision !== revision ||
          request.recordId !== recordId || !validSpan(request, length)) return false;
      const span = { start: request.start, end: request.end };
      choose(index.covering(span), "bytes", span);
      return true;
    }

    update(context);
    return {
      update, selectBytes,
      destroy() {
        destroyed = true;
        bytes.destroy();
        split.destroy();
      }
    };
  }

  const api = Object.freeze({ version: 1, mount, indexFields, layout });
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCTreeSplit = api;
})(globalThis);
