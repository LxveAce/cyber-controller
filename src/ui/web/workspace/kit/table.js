(function (root) {
  "use strict";

  const visible = field => field.name !== "id" && !field.of.shown?.hidden;
  const sortable = field => visible(field) && !["offer", "run"].includes(field.of.type);
  const blank = value => value == null || value === "" || (Array.isArray(value) && !value.length);
  function text(value, of) {
    if (typeof value === "boolean") return value ? "Yes" : "No";
    if (Array.isArray(value)) return value.map(item => text(item, of?.of)).join(", ");
    if (of?.type === "record" && value) return of.fields.filter(sortable)
      .map(field => shown(value[field.name], field.of)).join(", ");
    return String(value);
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

  const number = new Intl.NumberFormat("en-US");
  function count({shown, found, all = found, reach}) {
    let result = "Showing " + number.format(shown) + " of " + number.format(found);
    if (found < all) result += " found, " + number.format(all) + " in all";
    if (reach != null) result += ". Sort and filter reach the " + number.format(reach) + " rows held.";
    return result;
  }

  function mount(host, {path, title, columns, cell, ask, change, release, caption, stop, guard}) {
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
    const strip = add(box, "div", null, "ct-stops");
    const countRuns = add(strip, "div"), runs = add(strip, "div", null, "ct-runs");
    strip.hidden = true;
    const line = add(box, "div", null, "ct-line");
    add(line, "span", title);
    const filter = add(line, "input");
    filter.type = "search";
    filter.setAttribute("aria-label", "Filter " + title);
    const total = add(line, "span");
    const message = add(box, "div");
    message.setAttribute("role", "status");
    const empty = add(box, "p", "", "ws-empty");
    const port = add(box, "div", null, "ct-scroll");
    const grid = add(port, "table");
    grid.setAttribute("role", "grid");
    grid.setAttribute("aria-label", title);
    const group = add(grid, "colgroup"), head = grid.createTHead().insertRow(), body = grid.createTBody();
    const fields = columns.filter(visible), heads = [], drawn = new Map();
    let data, sort = null, ordered = [], displayed = [], widths = [], current, active;
    let hover, touch = false, delay, idle, pending, frame, height, held = false, request = 0;
    const state = () => !sort && !filter.value.trim() ? null :
      {sort: sort?.name ?? null, down: !!sort?.down, find: filter.value};
    const tell = (words, tone) => {
      message.className = tone ? "ws-" + tone : "";
      message.textContent = words;
    };
    // A reply can replace a job while the grid is still holding the old drawing.
    const jobs = fields.filter(field => field.of.type === "run");
    const actions = fields.filter(field => field.of.type === "offer");
    const controls = new Map(), presses = new Map();
    let latest = [], activating, lastPointer, doublePress;
    const changed = "This row changed while you pressed. Nothing was sent. Press again.";
    const offerKey = offer => offer && [offer.$offer, offer.fixed, offer.select];
    const identity = row => row && JSON.stringify([row.id, row.board, row.port, jobs.length && row.name,
      ...jobs.map(({name}) => [row[name]?.$run, offerKey(row[name]?.stop)]),
      ...actions.map(({name}) => offerKey(row[name]))]);
    function check(press) {
      if (!press) {
        tell(changed, "warning");
        return false;
      }
      const row = press.run ? controls.get(press.run)?.row : latest.find(row => row.id === press.id);
      if (press.cancelled || identity(row) !== press.identity) {
        press.cancelled = true;
        press.owner.setAttribute("aria-description", changed);
        tell(changed, "warning");
        return false;
      }
      return true;
    }
    function remember(event) {
      const key = event.key;
      if (!key) lastPointer = event.pointerId;
      if (key && key !== "Enter" && key !== " ") return;
      const owner = event.target.closest("tr[data-path], .ct-runs .ws-run");
      if (!owner) return;
      const button = event.target.closest("button") || owner.querySelector("[data-offer]");
      if (!button || button.disabled || (key && event.target !== owner && event.target !== button)) return;
      if (event.target === owner && !button.dataset.openRow) return;
      if (key) {
        if (event.target === owner && key !== "Enter") return;
        event.preventDefault();
        event.stopPropagation();
        activity();
        if (event.repeat) return;
      }
      const row = owner.entry?.row || owner.row;
      const press = {button, target: event.target, owner, key: key || event.pointerId,
        run: owner.run, id: row.id, identity: identity(row)};
      presses.set(press.key, press);
      check(press);
    }
    function released(event) {
      const press = presses.get(event.pointerId);
      if (!press) return;
      if (event.type === "pointercancel" || !event.composedPath().includes(box)) {
        presses.delete(event.pointerId);
        return;
      }
      win.setTimeout(() => {
        if (presses.get(event.pointerId) === press) presses.delete(event.pointerId);
      }, 0);
    }
    box.addEventListener("pointerdown", remember, true);
    win.addEventListener("pointercancel", released, true);
    win.addEventListener("pointerup", released, true);
    box.addEventListener("keydown", remember, true);
    box.addEventListener("keyup", event => {
      const press = presses.get(event.key);
      if (!press) return;
      event.preventDefault();
      if (check(press) && event.target === press.target) {
        activating = press;
        press.button.click();
        activating = null;
      }
      presses.delete(event.key);
    }, true);
    box.addEventListener("click", event => {
      if (!activating && event.detail <= 0) return;
      const press = activating || presses.get(event.pointerId) || presses.get(lastPointer);
      if (event.detail === 2) doublePress = press;
      if (!press && !event.target.closest("[data-offer]")) return;
      if (!check(press) || (event.target.closest("button") && !press.button.contains(event.target))) {
        event.preventDefault();
        event.stopImmediatePropagation();
      } else guard?.(event, () => {
        presses.delete(press.key);
        if (!check(press)) return false;
        press.owner.removeAttribute("aria-description");
        if (message.textContent === changed) tell("");
        return true;
      });
    }, true);

    function live(rows, partial) {
      if (rows === latest) return;
      latest = rows;
      if (jobs.length) {
        const seen = new Set();
        for (const row of rows) for (const {name} of jobs) {
          const job = row[name], key = JSON.stringify([row.id, name]);
          seen.add(key);
          let control = controls.get(key);
          if (!job?.stop) {
            control?.remove();
            controls.delete(key);
            continue;
          }
          if (!control) {
            control = add(runs, "div", null, "ws-run");
            control.run = key;
            add(control, "span");
            add(control, "button");
            controls.set(key, control);
          }
          control.row = row;
          const board = row.board ?? row.port ?? row.name ?? job.stop.fixed.board ?? row.id;
          const label = [board, job.$run].filter(value => value != null).join(" · ");
          control.firstChild.textContent = control.firstChild.title = label;
          const button = control.lastChild;
          stop(button, job.stop, path + "." + row.id + "." + name + ".stop");
          button.setAttribute("aria-label", button.textContent + " " + label);
        }
        // A server filter says nothing about jobs outside its page.
        if (!partial) for (const [key, control] of controls) if (!seen.has(key)) {
          control.remove();
          controls.delete(key);
        }
        strip.hidden = !controls.size;
        countRuns.textContent = controls.size + (controls.size === 1 ? " live run" : " live runs");
      }
      for (const press of presses.values()) check(press);
    }

    const numeric = field => ["integer", "number"].includes(field.of.type);
    const custom = field => !sortable(field) || field.of.shown?.view;
    const label = field => field.of.shown?.label || field.name;
    for (const field of fields) {
      add(group, "col");
      const th = add(head, "th");
      th.scope = "col";
      if (numeric(field)) th.className = "ct-number";
      th.title = label(field);
      if (!sortable(field)) { th.textContent = label(field); continue; }
      const button = add(th, "button", label(field));
      button.type = "button";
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
    function measure() {
      fields.forEach((field, i) => {
        const meta = field.of.shown;
        let width = Math.max(widths[i] || 4, label(field).length + 2);
        if (!meta?.width) for (const row of data.rows) {
          if (width >= 48) break;
          const value = row[field.name];
          width = Math.max(width, sortable(field) ? shown(value, field.of).length
            : (caption?.(value, field) || "").length + 2);
        }
        width = meta?.width || Math.min(48, width);
        if (width !== widths[i]) group.children[i].style.width = "calc(" + width + "ch + 16px)";
        widths[i] = width;
      });
      grid.style.width = "calc(" + widths.reduce((a, b) => a + b, 0) + "ch + " + fields.length * 16 + "px)";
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
        if (custom(field)) {
          const before = td.firstChild, next = cell(row, field, before);
          if (next !== before) {
            if (before) { release?.(before); before.remove(); }
            if (next) td.append(next);
          }
          for (const button of td.querySelectorAll("button")) {
            button.tabIndex = button === doc.activeElement ? 0 : -1;
            if (gone) {
              if (button === doc.activeElement) tr.focus({preventScroll: true});
              if (button.dataset.offer) button.dataset.blocked = "This row is gone.";
              else tr.saved.set(button, {disabled: button.disabled, title: button.title});
              button.disabled = true;
              button.title = "This row is gone.";
            }
          }
        } else {
          const value = shown(row[field.name], field.of);
          if (td.textContent !== value) td.textContent = td.title = value;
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
          for (const td of tr.cells) if (td.firstElementChild) release?.(td.firstElementChild);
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
    function display(hold, reset = false) {
      const focus = focusRow(), old = displayed;
      const first = Math.floor(port.scrollTop / height);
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
      const found = data.failed ? data.all ?? data.found : data.found;
      const reach = (data.failed || (!ask && state())) && data.rows.length < found ? data.rows.length : null;
      total.textContent = count({...data, found, shown: ordered.length, reach}) + (changed ? " · order held" : "");
      grid.setAttribute("aria-rowcount", displayed.length + 1);
      port.hidden = !displayed.length;
      empty.hidden = !!displayed.length;
      empty.textContent = filter.value.trim() ? "No row matches." : data.empty || "None.";
      filter.hidden = !data.rows.length && !filter.value && doc.activeElement !== filter;
      let top = reset ? 0 : port.scrollTop;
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
    function arrange({changed, reset = false}) {
      const ids = new Set(), byRow = new Map();
      data.rows.forEach((row, i) => {
        let id = row.id == null ? i : "id:" + row.id;
        if (ids.has(id)) {
          win.console.warn("Duplicate row id", path, id);
          id = JSON.stringify([id, i]);
        }
        ids.add(id);
        byRow.set(row, {id, place: row.id ?? i, row,
          choice: actions.map(field => row[field.name]).find(value => value?.select)});
      });
      ordered = order(data.rows, fields, {sort, find: filter.value}).map(row => byRow.get(row));
      if (changed) {
        const first = Math.floor(port.scrollTop / height);
        const end = Math.ceil((port.scrollTop + room()) / height) - 1;
        reset = !displayed.slice(first, end).some(entry => entry.row.id != null && ids.has(entry.id));
      }
      display(!reset && (holding() || held), reset);
    }
    function apply(typing) {
      win.clearTimeout(pending);
      const mine = ++request;
      const length = [...filter.value].length;
      const problem = length > 200 ? "Use at most 200 characters. This has " + length + "." : "";
      filter.setAttribute("aria-invalid", String(!!problem));
      tell(problem, problem && "warning");
      if (problem) { grid.removeAttribute("aria-busy"); return; }
      change?.(state());
      widths = [];
      measure();
      port.scrollTop = 0;
      if (ask && data.rows.length !== (data.all ?? data.found)) {
        grid.setAttribute("aria-busy", "true");
        const read = async () => {
          const outcome = await ask(state());
          if (!data || mine !== request || outcome?.state === "done" || !grid.hasAttribute("aria-busy")) return;
          grid.removeAttribute("aria-busy");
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
      const column = doc.activeElement.closest("td")?.cellIndex;
      active = displayed[index].id;
      paint(into(index, port.scrollTop));
      const target = drawn.get(active);
      (target.cells[column]?.querySelector("button:enabled") || target).focus({preventScroll: true});
    }
    function open(tr) {
      const first = tr.querySelector("[data-offer]");
      if (first?.dataset.openRow && !first.disabled) first.click();
    }
    body.ondblclick = e => {
      const row = e.target.closest("tr");
      const press = doublePress;
      doublePress = null;
      if (!row?.entry || e.target.closest("button") || !row.querySelector("[data-open-row]")) return;
      if ((press || e.detail > 0) && !check(press)) return;
      activating = press;
      open(row);
      activating = null;
    };
    box.addEventListener("focusin", e => {
      if (heads.includes(e.target)) for (const h of heads) h.tabIndex = h === e.target ? 0 : -1;
      const tr = focusRow();
      if (tr) {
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
      else if (h >= 0 && step) heads[(h + heads.length + step) % heads.length].focus();
      else if (tr) {
        const at = displayed.indexOf(tr.entry), last = displayed.length - 1;
        const size = Math.max(1, Math.floor(port.clientHeight / height) - 1);
        const to = {Home: 0, End: last, ArrowDown: at + 1, ArrowUp: at - 1,
          PageDown: at + size, PageUp: at - size}[key];
        if (to != null) move(Math.max(0, Math.min(last, to)));
        else if (step) {
          const stops = [tr, ...tr.querySelectorAll("button:enabled")];
          stops[stops.indexOf(e.target) + step]?.focus();
        } else if (key === "Enter" && e.target === tr) open(tr);
        else return;
      } else return;
      e.preventDefault();
      e.stopPropagation();
    };
    body.oncopy = e => {
      const tr = focusRow();
      if (!tr || !win.getSelection().isCollapsed) return;
      e.clipboardData.setData("text/plain", Array.from(tr.cells, td => td.textContent).join("\t"));
      e.preventDefault();
    };
    port.onscroll = () => paint();
    const density = () => parseFloat(win.getComputedStyle(box).getPropertyValue("--ws-row-height")) || 22;
    const observer = new win.ResizeObserver(() => {
      win.cancelAnimationFrame(frame);
      frame = win.requestAnimationFrame(() => {
        if (!data) return;
        const top = port.scrollTop / height;
        height = density();
        paint(top * height);
      });
    });
    observer.observe(port);
    observer.observe(head);
    return {state, tell, live, update(next) {
      const changed = data && data.part !== next.part;
      if (data?.failed) tell("");
      data = {...next, found: next.found ?? next.rows.length};
      live(next.rows, next.rows.length < (next.all ?? next.found));
      height = density();
      grid.removeAttribute("aria-busy");
      measure();
      arrange({changed});
    }, destroy() {
      data = null;
      win.removeEventListener("pointercancel", released, true);
      win.removeEventListener("pointerup", released, true);
      win.clearTimeout(idle);
      observer.disconnect();
      win.cancelAnimationFrame(frame);
      win.clearTimeout(delay);
      win.clearTimeout(pending);
      for (const tr of drawn.values()) for (const td of tr.cells) if (td.firstElementChild) release?.(td.firstElementChild);
      box.remove();
    }};
  }

  const api = Object.freeze({order, count, mount});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCTable = api;
})(globalThis);
