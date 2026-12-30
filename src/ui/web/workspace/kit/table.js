(function (root) {
  "use strict";

  const visible = field => field.name !== "id" && !field.of.shown?.hidden;
  const sortable = field => visible(field) && !["offer", "run"].includes(field.of.type);
  const exportable = field => sortable(field) && !field.of.shown?.view;
  const numeric = field => ["integer", "number"].includes(field.of.type);
  const labelOf = field => field.of.shown?.label || field.name;
  const blank = value => value == null || value === "" || (Array.isArray(value) && !value.length);
  function text(value, of) {
    if (typeof value === "boolean") return value ? "Yes" : "No";
    if (Array.isArray(value)) return value.map(item => text(item, of?.of)).join(", ");
    if (of?.type === "record" && value) return of.fields.filter(sortable)
      .map(field => shown(value[field.name], field.of)).join(", ");
    return of?.words && Object.prototype.hasOwnProperty.call(of.words, value) ? of.words[value] : String(value);
  }
  function shown(value, of) {
    const meta = of.shown;
    if (blank(value)) return meta?.empty || "";
    return text(value, of) + (meta?.unit ? " " + meta.unit : "");
  }

  function key(value, of) {
    if (of.choices) return of.choices.indexOf(value);
    if (typeof value === "number" || typeof value === "boolean") return +value;
    const lower = (typeof value === "string" ? value : shown(value, of)).toLowerCase();
    if (/^(?:(?:[\da-f]{2}[:-])+[\da-f]{2}|(?=.*[a-f])[\da-f]{8,})$/.test(lower)) return lower;
    return lower.replace(/\d+/g, run => {
      const digits = run.replace(/^0+/, "") || "0";
      return String.fromCharCode(digits.length) + digits;
    });
  }

  function order(rows, columns, {sort, find = ""}) {
    const fields = columns.filter(sortable);
    const words = find.toLowerCase().split(/\s+/).filter(Boolean);
    if (words.length) rows = rows.filter(row => {
      const line = fields.map(({name, of}) => shown(row[name], of)).join(" ").toLowerCase();
      return words.every(word => line.includes(word));
    });
    const column = sort && fields.find(field => field.name === sort.name);
    if (!column) return rows;
    const direction = sort.down ? -1 : 1;
    const empty = [], pairs = [];
    for (const row of rows) {
      const value = row[column.name];
      if (blank(value)) empty.push(row);
      else pairs.push({row, key: key(value, column.of)});
    }
    pairs.sort((a, b) => a.key < b.key ? -direction : a.key > b.key ? direction : 0);
    return pairs.map(pair => pair.row).concat(empty);
  }

  function lines(rows, columns, csv) {
    const fields = columns.filter(exportable);
    function encode(value, of) {
      if (typeof value === "number" && csv) return String(value);
      let cell = shown(value, of);
      if (typeof value !== "number" && /^[\s\uFEFF]*[=+@-]/u.test(cell)) cell = "'" + cell;
      if (!csv) return cell.replace(/[\r\n\t]+/g, " ");
      return /[",\r\n]/.test(cell) ? '"' + cell.replace(/"/g, '""') + '"' : cell;
    }
    const result = rows.map(row => fields.map(({name, of}) => encode(row[name], of)).join(csv ? "," : "\t"));
    if (csv) result.unshift(fields.map(field => {
      const unit = numeric(field) && field.of.shown?.unit;
      return encode(labelOf(field) + (unit ? " (" + unit + ")" : ""), {});
    }).join(","));
    return result.join(csv ? "\r\n" : "\n");
  }

  const number = new Intl.NumberFormat("en-US");
  function count({shown, found, all = found, reach}) {
    let result = "Showing " + number.format(shown) + " of " + number.format(found);
    if (found < all) result += " found, " + number.format(all) + " in all";
    if (reach != null) result += ". Sort and filter reach the " + number.format(reach) + " rows held.";
    return result;
  }

  function mount(host, {path, title, columns, cell, ask, change, release, caption, bind, absent}) {
    const doc = host.ownerDocument, win = doc.defaultView;
    function add(parent, tag, value, cls) {
      const node = doc.createElement(tag);
      if (value != null) node.textContent = value;
      if (cls) node.className = cls;
      parent.append(node);
      return node;
    }
    const box = add(host, "div", null, "cc-table");
    box.dataset.path = path;
    const line = add(box, "div", null, "ct-line");
    const pick = add(line, "button", "Pick rows"), copy = add(line, "button"), csv = add(line, "button");
    const resetWidths = add(line, "button", "Reset widths");
    pick.type = copy.type = csv.type = resetWidths.type = "button";
    resetWidths.hidden = true;
    pick.setAttribute("aria-pressed", "false");
    const picked = new Set();
    const manual = new Map();
    let ch, drag;
    let picking = false;
    const firstField = columns.find(exportable);
    const views = columns.filter(field => sortable(field) && field.of.shown?.view).length;
    const label = add(line, "label");
    const prompt = add(label, "span");
    add(prompt, "span", "Filter ", "ct-prefix");
    prompt.append(title);
    const filter = add(label, "input");
    filter.type = "search";
    const total = add(line, "span");
    const notices = add(box, "div", null, "ct-status");
    const message = add(notices, "span");
    message.dataset.message = "";
    const status = add(message, "span"), mirror = add(message, "span");
    status.setAttribute("role", "status");
    const feedback = add(notices, "span");
    feedback.setAttribute("aria-live", "polite");
    const waitForRead = "Wait for the read to finish, then press again.";
    const empty = add(box, "p", "", "ws-empty"), port = add(box, "div", null, "ct-scroll");
    const grid = add(port, "table");
    grid.setAttribute("role", "grid");
    grid.setAttribute("aria-label", title);
    const group = add(grid, "colgroup"), head = grid.createTHead().insertRow(), body = grid.createTBody();
    const offers = columns.filter(field => visible(field) && field.of.type === "offer");
    const fields = columns.filter(field => visible(field) && offers.indexOf(field) < 1);
    const heads = [], drawn = new Map();
    let data, sort = null, ordered = [], displayed = [], widths = [], current, active;
    let hover, touch = false, delay, idle, pending, frame, height, held = false, request = 0;
    const state = () => !sort && !filter.value.trim() ? null :
      {sort: sort?.name ?? null, down: !!sort?.down, find: filter.value};
    const tell = (words, tone) => {
      mirror.textContent = "";
      message.className = tone ? "ws-" + tone : "";
      status.textContent = words;
    };
    const actions = columns.filter(field => field.of.type === "offer");
    const bound = bind?.({box, body, fields, actions, path, message, tell, activity});
    function endRead() {
      grid.removeAttribute("aria-busy");
      if (feedback.textContent === waitForRead) feedback.textContent = "";
    }
    function output(kind) {
      feedback.textContent = "";
      if (grid.hasAttribute("aria-busy")) {
        feedback.textContent = waitForRead;
        return;
      }
      if (filter.getAttribute("aria-invalid") === "true") {
        feedback.textContent = "Shorten the filter first.";
        return;
      }
      const rows = displayed.filter(entry => !entry.gone && (kind === "csv" || picked.has(entry.id)));
      return lines(rows.map(entry => entry.row), fields, kind === "csv");
    }
    function report(words) {
      if (box.closest("[data-stale]")) words += " The saved or copied rows are from before the last change.";
      feedback.textContent = words;
    }
    csv.onclick = () => {
      const text = output("csv");
      if (text == null) return;
      const name = title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-/, "").slice(0, 60).replace(/-$/, "");
      const link = doc.createElement("a");
      link.download = (name || "table") + ".csv";
      let url;
      try {
        url = win.URL.createObjectURL(new win.Blob([text], {type: "text/csv;charset=utf-8"}));
        link.href = url;
        link.click();
        report("Requested " + link.download + "." + (views ? " Omitted " + views + " view column" + (views === 1 ? "." : "s.") : ""));
      } catch {
        feedback.textContent = "Could not request the CSV download. Try again.";
      } finally {
        if (url) win.setTimeout(() => win.URL.revokeObjectURL(url), 1000);
      }
    };
    const copyLabel = size => "Copy picked (" + number.format(size) + ")";
    function updateCopy() {
      // Wrapping the controls between taps can put another row under the pointer.
      copy.hidden = !picking || !data.rows.length;
      copy.style.visibility = picked.size ? "" : "hidden";
      copy.dataset.reserve = copyLabel(data.rows.length);
      copy.textContent = copyLabel(picked.size);
    }
    function toggle(tr) {
      if (!picked.delete(tr.key)) picked.add(tr.key);
      tr.mark.checked = picked.has(tr.key);
      updateCopy();
    }
    function markRow(tr, entry, index) {
      if (!picking || entry.gone) {
        tr.mark?.remove();
        tr.mark = null;
        return;
      }
      if (!tr.mark) {
        const mark = tr.mark = doc.createElement("input");
        mark.type = "checkbox";
        mark.className = "ct-pick";
        mark.tabIndex = -1;
        // A changed-row warning can move the checkbox between press and release.
        mark.onpointerdown = e => mark.setPointerCapture(e.pointerId);
        mark.onmousedown = e => e.preventDefault();
        mark.onclick = () => {
          tr.focus({preventScroll: true});
          toggle(tr);
        };
        tr.cells[fields.indexOf(firstField)].prepend(mark);
      }
      tr.mark.setAttribute("aria-label", "Pick row " + (index + 1));
      tr.mark.checked = picked.has(tr.key);
    }
    let startedOnMark = false;
    body.addEventListener("click", event => {
      if (event.detail === 1) startedOnMark = event.target.matches(".ct-pick");
    }, true);
    body.addEventListener("dblclick", event => {
      if (startedOnMark || event.target.matches(".ct-pick")) event.stopPropagation();
      startedOnMark = false;
    }, true);
    pick.onclick = () => {
      picking = !picking;
      pick.setAttribute("aria-pressed", String(picking));
      if (!picking) picked.clear();
      updateCopy();
      remeasure();
    };
    function copied(size) {
      report("Copied " + number.format(size) + (size === 1 ? " row." : " rows."));
    }
    copy.onclick = async () => {
      const text = output("copy");
      if (text == null) return;
      const size = picked.size;
      try {
        await win.navigator.clipboard.writeText(text);
        if (data) copied(size);
      } catch {
        if (data) feedback.textContent = "Clipboard unavailable. Focus a row and press Ctrl+C.";
      }
    };
    body.addEventListener("copy", event => {
      if (!picked.size || focusRow() !== doc.activeElement || !win.getSelection().isCollapsed) return;
      event.stopImmediatePropagation();
      event.preventDefault();
      const text = output("copy");
      if (text == null) return;
      event.clipboardData.setData("text/plain", text);
      copied(picked.size);
    }, true);

    resetWidths.onclick = () => {
      const focused = doc.activeElement === resetWidths;
      manual.clear();
      widths = [];
      remeasure();
      if (focused) (port.hidden ? filter : heads.find(button => !button.tabIndex))?.focus({preventScroll: true});
    };
    const padding = field => (field === fields[0] ? 6 : 16) + (picking && field === firstField ? 20 : 0);
    function resize(field, width) {
      manual.set(field.name, Math.max(4 * ch + padding(field), width));
      remeasure();
    }
    function endDrag(cancel) {
      const {field, grip, pointerId, previous} = drag;
      drag = null;
      if (grip.hasPointerCapture(pointerId)) grip.releasePointerCapture(pointerId);
      if (cancel) {
        if (previous == null) manual.delete(field.name);
        else manual.set(field.name, previous);
        remeasure();
      }
    }
    const layout = fields.map(field => ({field, th: add(head, "th"), col: add(group, "col")}));
    for (const {field, th} of layout) {
      th.scope = "col";
      if (numeric(field)) th.className = "ct-number";
      th.title = labelOf(field);
      if (!sortable(field)) { th.textContent = th.title; continue; }
      const button = add(th, "button", th.title);
      button.type = "button";
      button.setAttribute("aria-description", "Shift+Left narrows this column. Shift+Right widens it.");
      button.setAttribute("aria-keyshortcuts", "Shift+ArrowLeft Shift+ArrowRight");
      const grip = add(th, "span", null, "ct-grip");
      grip.title = "Drag to resize " + th.title;
      grip.onpointerdown = event => {
        if (drag || event.button !== 0) return;
        event.preventDefault();
        grip.setPointerCapture(event.pointerId);
        drag = {field, grip, pointerId: event.pointerId, x: event.clientX,
          width: th.getBoundingClientRect().width, previous: manual.get(field.name)};
      };
      grip.onpointermove = event => {
        if (drag?.pointerId === event.pointerId) resize(field, drag.width + event.clientX - drag.x);
      };
      grip.onpointerup = grip.onpointercancel = grip.onlostpointercapture = event => {
        if (drag?.pointerId === event.pointerId) endDrag(event.type !== "pointerup");
      };
      button.tabIndex = heads.length ? -1 : 0;
      heads.push(button);
      add(button, "span").setAttribute("aria-hidden", "true");
      button.onclick = () => {
        sort = sort?.name !== field.name ? {name: field.name, down: false}
          : sort.down ? null : {name: field.name, down: true};
        for (const h of heads) {
          const selected = h === button && sort;
          h.parentNode.setAttribute("aria-sort", selected ? (sort.down ? "descending" : "ascending") : "none");
          h.lastChild.textContent = selected ? (sort.down ? " ▼" : " ▲") : "";
        }
        apply(false);
      };
    }
    const sample = add(box, "div", null, "ct-fit");
    sample.setAttribute("aria-hidden", "true");
    const name = add(sample, "span"), buttons = add(sample, "div"), gap = add(sample, "span");
    let available = [];
    function remeasure() {
      const top = port.scrollTop / height;
      measure();
      paint(top * height);
    }
    function fit(rows) {
      if (!offers.length) return;
      available = offers.filter(field => {
        const values = rows.map(row => row[field.name]).filter(Boolean);
        return !values.length || !values.every(absent);
      });
      const index = layout.findIndex(entry => entry.field === offers[0]);
      const {th, col} = layout[index];
      th.textContent = th.title = available.map(labelOf).join(" · ");
      if (!available.length && th.parentNode) {
        for (const tr of drawn.values()) { release(tr.cells[index]); tr.deleteCell(index); }
        th.remove(); col.remove();
        fields.splice(index, 1);
        widths.splice(index, 1);
      } else if (available.length && !th.parentNode) {
        for (const tr of drawn.values()) tr.insertCell(index);
        head.insertBefore(th, head.cells[index] || null);
        group.insertBefore(col, group.children[index] || null);
        fields.splice(index, 0, offers[0]);
        widths.splice(index, 0, 0);
      }
    }
    function measure() {
      const press = available.length ? fields.indexOf(offers[0]) : fields.findIndex(field => !sortable(field));
      const sizes = fields.map((field, i) => {
        const fixed = field.of.shown?.width;
        let width = Math.max(widths[i] || 4, head.cells[i].title.length + 2, fixed || 0);
        if (!fixed && field !== offers[0]) for (const row of data.rows) {
          if (width >= 48) break;
          const value = row[field.name];
          width = Math.max(width, (sortable(field) ? shown(value, field.of) : caption(value, field)).length);
        }
        return widths[i] = fixed || Math.min(48, width);
      });
      // CSS lays out the captions in the body's font. Virtual scrolling needs the resulting row height.
      sample.style.font = win.getComputedStyle(body).font;
      sample.style.width = (port.clientWidth || box.clientWidth) + "px";
      ch = gap.getBoundingClientRect().width / 8;
      resetWidths.hidden = !manual.size;
      const first = fields[0];
      let firstWidth = 0, minimum = 0;
      if (first && press !== 0) {
        const extra = padding(first);
        firstWidth = sizes[0] * ch + extra;
        minimum = Math.min(12, sizes[0]) * ch + extra;
        if (manual.has(first.name)) {
          const limit = fields.length > 1 ? sample.clientWidth - 8 * ch : Infinity;
          firstWidth = minimum = Math.max(4 * ch + extra, Math.min(manual.get(first.name), limit));
        }
      }
      name.style.width = firstWidth + "px";
      sample.style.setProperty("--ct-min", minimum + "px");
      buttons.replaceChildren();
      for (const field of available) {
        let longest = "";
        for (const row of data.rows) {
          const text = caption(row[field.name], field);
          if (text.length > longest.length) longest = text;
        }
        add(buttons, "span", longest || field.name);
      }
      sizes.forEach((width, i) => {
        const requested = manual.get(fields[i].name);
        const extra = i ? padding(fields[i]) : 16;
        sizes[i] = requested == null ? Math.ceil(width * ch) + extra : Math.max(requested, 4 * ch + extra);
      });
      height = Math.max(density(), buttons.offsetHeight + 1);
      if (sizes.length && press !== 0) sizes[0] = name.getBoundingClientRect().width;
      const pressRoom = sample.clientWidth - (press > 0 ? sizes[0] + 8 * ch : 0);
      if (available.length) {
        sizes[press] = Math.max(Math.ceil(buttons.getBoundingClientRect().width) + 6,
          Math.min(sizes[press], Math.floor(pressRoom)));
      }
      const held = press > 0 && sizes[press] <= pressRoom + 1;
      port.style.setProperty("--ct-first", (sizes[0] || 0) + "px");
      port.style.setProperty("--ct-press", (held ? sizes[press] : 0) + "px");
      body.style.setProperty("--ct-height", height + "px");
      grid.classList.toggle("ct-loose", !held);
      sizes.forEach((size, i) => {
        group.children[i].style.width = size + "px";
        head.cells[i].classList.toggle("ct-press", i === press);
      });
      grid.style.width = sizes.reduce((a, b) => a + b, 0) + "px";
    }

    function across(index, step) {
      const rect = port.getBoundingClientRect(), first = head.cells[0], press = grid.classList.contains("ct-loose") ? null : head.querySelector(".ct-press");
      const free = Math.max(1, port.clientWidth - first.offsetWidth - (press?.offsetWidth || 0));
      const edge = th => {
        const before = press && th.cellIndex < press.cellIndex;
        const left = rect.left + first.offsetWidth + (before ? 0 : press?.offsetWidth || 0);
        return step > 0 ? th.getBoundingClientRect().right - left - free : left - th.getBoundingClientRect().left;
      };
      const here = heads[index].parentNode, more = edge(here);
      if (here !== first && more > 1) { port.scrollLeft += step * Math.min(more, free); return; }
      const next = heads[(index + heads.length + step) % heads.length];
      next.focus({preventScroll: true});
      const th = next.parentNode;
      if (th === first) port.scrollLeft = 0;
      else port.scrollLeft += step * (edge(th) - Math.max(0, th.offsetWidth - free));
    }

    const focusRow = () => body.contains(doc.activeElement) && doc.activeElement.closest("tr");
    const holding = () => idle && (hover?.isConnected || touch || body.querySelector(":focus-visible"));
    function activity() {
      win.clearTimeout(idle);
      idle = win.setTimeout(() => { idle = null; if (held) display(false); }, 10000);
    }
    box.onpointermove = box.onwheel = activity;
    function settle() {
      win.clearTimeout(delay);
      if (data && !holding()) delay = win.setTimeout(() => {
        if (held && !holding()) display(false);
      }, 300);
    }
    body.onpointerover = e => {
      if (e.pointerType !== "touch") hover = e.target.closest("tr[data-path]");
      if (!hover) settle();
    };
    body.onpointerleave = () => { hover = null; settle(); };
    body.onpointerdown = e => {
      activity();
      if (e.pointerType === "touch") { touch = true; e.target.setPointerCapture(e.pointerId); }
    };
    body.onlostpointercapture = () => { touch = false; settle(); };

    function rowNode(entry, index) {
      const {id, row, gone} = entry;
      let tr = drawn.get(id);
      if (!tr) {
        tr = doc.createElement("tr");
        tr.key = id;
        tr.dataset.path = path + "." + entry.place;
        for (const field of fields) tr.insertCell().className = numeric(field) ? "ct-number" : "";
        drawn.set(id, tr);
      }
      tr.tabIndex = active === id && (tr === doc.activeElement || !tr.contains(doc.activeElement)) ? 0 : -1;
      tr.setAttribute("aria-rowindex", index + 2);
      if (picking || tr.mark) markRow(tr, entry, index);
      if (tr.entry === entry) return tr;
      if (tr.saved) for (const [button, original] of tr.saved) Object.assign(button, original);
      tr.saved = gone ? new Map() : null;
      tr.entry = entry;
      tr.classList.toggle("ct-gone", !!gone);
      if (entry.choice) tr.setAttribute("aria-selected", String(!!entry.choice.current));
      else tr.removeAttribute("aria-selected");
      if (entry.choice?.current) tr.dataset.current = "true";
      else delete tr.dataset.current;
      fields.forEach((field, i) => {
        const td = tr.cells[i];
        td.classList.toggle("ct-press", head.cells[i].classList.contains("ct-press"));
        if (!sortable(field) || field.of.shown?.view) {
          cell(td, row, field === offers[0] ? available : [field], tr.saved);
        } else {
          const value = shown(row[field.name], field.of);
          if (td.textContent !== value) {
            td.title = value;
            if (td.lastChild?.nodeType === 3) td.lastChild.data = value;
            else td.append(value);
          }
        }
      });
      return tr;
    }

    function paint(top = port.scrollTop) {
      if (!data) return;
      const focus = focusRow(), start = Math.max(0, Math.floor(top / height) - 8);
      const end = Math.min(displayed.length, Math.ceil((top + Math.min(room(), height * 25)) / height) + 8);
      const indices = new Set();
      for (let i = start; i < end; i++) indices.add(i);
      const at = focus ? displayed.findIndex(entry => entry.id === focus.key) : -1;
      if (at >= 0) indices.add(at);
      const first = Math.floor(top / height);
      if (at < 0 && !displayed.slice(first, first + 24).some(entry => entry.id === active))
        active = displayed[first]?.id;
      const nodes = [];
      let last = 0;
      function gap(index) {
        if (index <= last) return;
        const tr = doc.createElement("tr");
        tr.setAttribute("aria-hidden", "true");
        tr.style.height = (index - last) * height + "px";
        nodes.push(tr);
      }
      for (const i of Array.from(indices).sort((a, b) => a - b)) {
        gap(i);
        nodes.push(rowNode(displayed[i], i));
        last = i + 1;
      }
      gap(displayed.length);
      const keep = new Set(nodes);
      for (const tr of Array.from(body.rows)) if (!keep.has(tr)) {
        if (tr.entry) {
          drawn.delete(tr.key);
          for (const td of tr.cells) if (td.firstElementChild) release?.(td);
        }
        tr.remove();
      }
      let after = null;
      for (const node of nodes.reverse()) {
        if (node !== focus && (node.parentNode !== body || node.nextSibling !== after)) body.insertBefore(node, after);
        after = node;
      }
      port.scrollTop = top;
    }

    const room = () => port.clientHeight || 25 * height;
    const into = (index, top) => Math.max((index + 2) * height - room(), Math.min(top, index * height));
    function display(hold, reset = false, offset = port.scrollTop) {
      const focus = focusRow(), old = displayed;
      const first = Math.floor(offset / height);
      if (hold) {
        const pending = new Map(ordered.map(entry => [entry.id, entry]));
        displayed = old.map(entry => {
          const fresh = pending.get(entry.id);
          pending.delete(entry.id);
          return fresh || {...entry, gone: true};
        }).concat([...pending.values()]);
      } else displayed = ordered;
      const changed = displayed.some((entry, i) => entry.id !== ordered[i]?.id);
      const selected = ordered.find(entry => entry.choice?.current)?.id;
      held = changed || (hold && selected !== current);
      const found = (data.failed ? data.all : null) ?? data.found;
      csv.hidden = !data.rows.length;
      pick.hidden = !firstField || !data.rows.length;
      updateCopy();
      csv.disabled = !ordered.length || !firstField;
      const partial = data.rows.length < found ? " of " + number.format(found) : "";
      const suffix = !partial && ordered.length === 1 ? " row)" : " rows)";
      csv.textContent = "CSV (" + number.format(ordered.length) + partial + suffix;
      const reach = (data.failed || (!ask && state())) && data.rows.length < found ? data.rows.length : null;
      total.textContent = count({...data, found, shown: ordered.length, reach}) + (changed ? " · order held" : "");
      grid.setAttribute("aria-rowcount", displayed.length + 1);
      port.hidden = !displayed.length;
      empty.hidden = !!displayed.length;
      empty.textContent = filter.value.trim() ? "No row matches." : data.empty || "None.";
      filter.hidden = !data.rows.length && !filter.value && doc.activeElement !== filter;
      let top = reset ? 0 : offset;
      if (top && old[first]) {
        const index = displayed.findIndex(entry => entry.id === old[first].id);
        if (index >= 0) top += (index - first) * height;
      }
      if (!hold) {
        if (selected != null && selected !== current)
          top = into(displayed.findIndex(entry => entry.id === selected), top);
        current = selected;
      }
      const lost = focus && !displayed.some(entry => entry.id === focus.key);
      const next = lost && Math.min(displayed.length - 1, old.indexOf(focus.entry));
      if (lost && next >= 0) { active = displayed[next].id; top = into(next, top); }
      paint(Math.min(top, Math.max(0, (displayed.length + 1) * height - room())));
      if (lost) {
        filter.hidden = false;
        (drawn.get(active) || filter).focus();
      }
    }
    function arrange({changed, reset = false, reply = false, offset = port.scrollTop}) {
      const ids = new Map(), byRow = new Map();
      data.rows.forEach((row, i) => {
        let id = row.id == null ? i : "id:" + row.id;
        const stable = row.id != null && !ids.has(id);
        if (ids.has(id)) {
          win.console.warn("Duplicate row id", path, id);
          ids.get(id).stable = false;
          id = JSON.stringify([id, i]);
        }
        const entry = {id, stable, place: row.id ?? i, row,
          choice: actions.map(field => row[field.name]).find(value => value?.select)};
        ids.set(id, entry);
        byRow.set(row, entry);
      });
      if (changed) picked.clear();
      if (reply && picked.size) for (const entry of ordered) if (!entry.stable) picked.delete(entry.id);
      ordered = order(data.rows, fields, {sort, find: filter.value}).map(row => byRow.get(row));
      if (picked.size) {
        const keep = ordered.filter(entry => picked.has(entry.id) && (!reply || entry.stable));
        picked.clear();
        for (const entry of keep) picked.add(entry.id);
      }
      if (changed) {
        const first = Math.floor(offset / height);
        const end = Math.ceil((offset + room()) / height) - 1;
        reset = !displayed.slice(first, end).some(entry => entry.row.id != null && ids.has(entry.id));
      }
      display(!reset && (holding() || held), reset, offset);
    }
    function apply(typing) {
      win.clearTimeout(pending);
      feedback.textContent = "";
      const mine = ++request;
      const length = [...filter.value].length;
      const problem = length > 200 ? "Use at most 200 characters. This has " + length + "." : "";
      filter.setAttribute("aria-invalid", String(!!problem));
      tell(problem, problem && "warning");
      if (problem) { endRead(); return; }
      change?.(state());
      widths = [];
      measure();
      port.scrollTop = 0;
      if (ask && data.rows.length !== (data.all ?? data.found)) {
        grid.setAttribute("aria-busy", "true");
        const read = async () => {
          const outcome = await ask(state());
          if (!data || mine !== request || outcome?.state === "done" || !grid.hasAttribute("aria-busy")) return;
          endRead();
          data.failed = true;
          tell(outcome?.state === "refused" ? "Refused. " + outcome.reason : outcome?.state === "unknown"
            ? "Read outcome unknown. Try again." : "Read interrupted. Try again.", "warning");
          arrange({reset: true});
        };
        if (typing) pending = win.setTimeout(read, 300);
        else read();
      } else arrange({reset: true});
    }
    filter.oninput = () => apply(true);
    filter.onfocus = () => total.setAttribute("aria-live", "polite");
    filter.onblur = () => {
      total.removeAttribute("aria-live");
      filter.hidden = !data.rows.length && !filter.value;
    };
    function move(index) {
      const from = doc.activeElement, column = from.closest("td")?.cellIndex;
      active = displayed[index].id;
      paint(into(index, port.scrollTop));
      const target = drawn.get(active);
      const buttons = target.cells[column]?.querySelectorAll("button:enabled") || [];
      (Array.from(buttons).find(b => b.dataset.offer === from.dataset.offer) || target).focus({preventScroll: true});
    }
    box.addEventListener("focusin", e => {
      if (heads.includes(e.target)) for (const h of heads) h.tabIndex = h === e.target ? 0 : -1;
      const tr = focusRow();
      if (tr) {
        if (e.target.closest("td") && !e.target.closest("td.ct-press")) e.target.scrollIntoView({block: "nearest", inline: "nearest"});
        if (drawn.has(active)) drawn.get(active).tabIndex = -1;
        active = tr.key;
        tr.tabIndex = e.target === tr ? 0 : -1;
        e.target.tabIndex = 0;
      }
    });
    body.addEventListener("focusout", e => {
      if (e.target.closest("td")) e.target.tabIndex = -1;
      if (drawn.has(active)) drawn.get(active).tabIndex = 0;
      win.setTimeout(settle, 0);
    });
    box.onkeydown = e => {
      activity();
      const tr = focusRow(), h = heads.indexOf(e.target), key = e.key;
      if (tr && e.target.matches("input, select, textarea")) return;
      const step = key === "ArrowLeft" ? -1 : key === "ArrowRight" ? 1 : 0;
      if (e.ctrlKey && key.toLowerCase() === "f") { filter.hidden = false; filter.focus(); }
      else if (key === "Escape" && filter.value) { filter.value = ""; apply(false); }
      else if (h >= 0 && step) {
        const th = heads[h].parentNode;
        if (e.shiftKey) resize(fields[th.cellIndex], th.getBoundingClientRect().width + step * ch);
        else across(h, step);
      } else if (tr) {
        const at = displayed.indexOf(tr.entry), last = displayed.length - 1;
        const size = Math.max(1, Math.floor(port.clientHeight / height) - 1);
        const to = {Home: 0, End: last, ArrowDown: at + 1, ArrowUp: at - 1,
          PageDown: at + size, PageUp: at - size}[key];
        if (key === " " && e.target === tr && tr.mark) {
          if (!e.repeat) toggle(tr);
        } else if (to != null) move(Math.max(0, Math.min(last, to)));
        else if (step) {
          const stops = [tr, ...tr.querySelectorAll("button:enabled")];
          const next = stops[stops.indexOf(e.target) + step];
          next?.focus({preventScroll: next === tr || !grid.classList.contains("ct-loose") && !!next.closest(".ct-press")});
        } else return;
      } else return;
      e.preventDefault();
      e.stopPropagation();
    };
    port.onscroll = () => paint();
    const density = () => parseFloat(win.getComputedStyle(box).getPropertyValue("--ws-row-height")) || 22;
    const observer = new win.ResizeObserver(() => {
      win.cancelAnimationFrame(frame);
      frame = win.requestAnimationFrame(() => {
        if (!data) return;
        remeasure();
      });
    });
    observer.observe(port);
    observer.observe(head);
    // The filter follows the text size even when the table has fixed row and column sizes.
    observer.observe(label);
    return {state, tell, live: bound?.live, update(next) {
      const changed = data && data.part !== next.part;
      const top = data ? port.scrollTop / height : 0;
      if (data?.failed) tell("");
      data = {...next, found: next.found ?? next.rows.length};
      fit(next.rows);
      bound?.live(next.rows, next.rows.length < (next.all ?? next.found));
      endRead();
      measure();
      arrange({changed, reply: true, offset: top * height});
    }, destroy() {
      if (drag) endDrag(false);
      manual.clear();
      data = null;
      picking = false;
      picked.clear();
      bound?.destroy();
      win.clearTimeout(idle);
      observer.disconnect();
      win.cancelAnimationFrame(frame);
      win.clearTimeout(delay);
      win.clearTimeout(pending);
      for (const tr of drawn.values()) for (const td of tr.cells) if (td.firstElementChild) release?.(td);
      box.remove();
    }};
  }

  const api = Object.freeze({order, count, lines, mount});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCTable = api;
})(globalThis);
