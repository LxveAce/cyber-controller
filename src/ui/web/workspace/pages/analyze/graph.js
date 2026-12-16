(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"), require("../scan/targets.js"),
      require("../scan/target-actions.js"));
  } else root.CCGraph = factory(root.CCCommandRegistry, root.CCTargets, root.CCTargetActions);
})(globalThis, function (commands, targets, actions) {
  "use strict";

  const names = ["previous", "next", "rebuild", "arrange", "reset", "in", "out", "fit", "actions"];
  const risks = new Map([["", "write"], ["lab-only", "lab"], ["illegal-tx", "restricted"]]);
  const size = 8;
  const join = (...parts) => parts.filter(Boolean).join(" · ");
  const clamp = value => Math.max(0, Math.min(1, value));

  function createRegistry({ slug, ...manifest }) {
    if (slug !== "graph") throw Error("Invalid graph page");
    return commands.createRegistry({ ...manifest, revision: "graph-preview", disabled: {} }, {
      pages: [slug], contexts: [slug], roles: ["operator", "viewer"], capabilities: ["fixture"],
      handlers: [...names, ...risks.values()].map(name => "graph." + name)
    });
  }

  function snapshot(fixture) {
    const devices = new Map();
    for (const d of fixture.devices || []) {
      if (!d.port || d.connected !== true) continue;
      devices.set(d.port, devices.has(d.port) ? null : {
        id: JSON.stringify(["device", d.port, d.id]), device: d,
        label: d.display_name || d.name || d.port, kind: "Device",
        detail: join(d.port, d.firmware, d.driver_type === "stream" ? "stream" :
          d.driver_type === "controlmap" ? "web UI" : "")
      });
    }
    const rows = fixture.rows ?? fixture.targets;
    const reports = targets.snapshot(rows).map((row, i) => {
      const peer = devices.get(row.device_source);
      const issue = !row.device_source ? "No source" : !peer ? "Missing peer" : "";
      return { id: row.id, row, original: rows[i], peer, issue, kind: row.type || "Unknown",
        label: row.ssid || row.mac || "Unnamed target", detail: join(issue, row.mac) };
    }).sort((a, b) => (a.row.device_source || "").localeCompare(b.row.device_source || "") ||
      a.id.localeCompare(b.id));
    const used = new Set(reports.map(report => report.peer));
    const others = [...devices.values()].filter(d => d && !used.has(d));
    const pages = [];
    let index = 0;
    for (let start = 0; start < reports.length || index < others.length; start += size) {
      const right = reports.slice(start, start + size);
      const left = [...new Set(right.map(r => r.peer).filter(Boolean))];
      while (left.length < size && index < others.length) left.push(others[index++]);
      pages.push({ left, right, start });
    }
    return { devices, pages, total: reports.length };
  }

  // Persist only normalized coordinates and opaque layout keys, never report text.
  function layoutKey(text) {
    let a = 5381, b = 2166136261;
    for (const c of text) {
      a = Math.imul(a, 33) ^ c.codePointAt(0);
      b = Math.imul(b ^ c.codePointAt(0), 16777619);
    }
    return (a >>> 0).toString(36) + "-" + (b >>> 0).toString(36);
  }

  function mount(host, options) {
    const doc = host.ownerDocument;
    const { documentId, onEvent, stopAll, simulate } = options;
    let { registry, revision, role, fixture = {}, host: platform } = options;
    let graph, selected, drag, pending, opener, destroyed = false;
    let page = 0, zoom = 1;
    const nodes = new Map(), edges = [], positions = new Map();
    const storageKey = "workspace.graph." + layoutKey(documentId);
    const current = () => ({ documentId, revision, role, context: "graph", host: platform,
      capabilities: { fixture: fixture?.synthetic === true } });
    const reason = key => registry.reason("graph." + key, current());
    // The app lists no Graph commands until target reports have a source. The buttons keep
    // their names and say why they are off.
    const titles = { previous: "Previous", next: "Next", rebuild: "Rebuild", arrange: "Auto-arrange",
      reset: "Reset all positions", in: "Zoom in", out: "Zoom out", fit: "Fit graph",
      actions: "Node actions" };
    const descriptor = key => registry.commands.find(c => c.id === "graph." + key) ||
      { id: "graph." + key, label: titles[key] };
    const event = (key, request = {}) => ({ id: "graph." + key, documentId, revision,
      registryRevision: registry.revision, request });

    function resolve(input) {
      const item = registry.resolve(input, current());
      if (item.handler !== input.id || item.page !== "graph") throw Error("Invalid graph command");
      return item;
    }

    function add(parent, tag, text = "", style = "") {
      const el = doc.createElement(tag);
      el.className = style;
      el.textContent = text;
      parent.append(el);
      return el;
    }

    function button(parent, text, click) {
      const el = add(parent, "button", text);
      el.type = "button";
      el.onclick = click;
      return el;
    }

    function disable(el, why) {
      el.disabled = !!why;
      el.title = why || "";
      el.setAttribute("aria-description", el.title);
    }

    const root = add(host, "section", "", "graph-page");
    root.dataset.workspace = "";
    root.setAttribute("aria-label", "Node Graph");
    const header = add(root, "div", "", "graph-bar graph-title");
    add(header, "h2", "Node Graph");
    const summary = add(header, "span");
    summary.role = "status";
    add(header, "span", "Offline · Synthetic data", "ws-warning");
    const notice = add(root, "div", "", "graph-notice ws-warning");
    notice.role = "status";
    const body = add(root, "div");
    const bar = add(body, "div", "", "graph-bar");
    const controls = {};
    for (const key of names) {
      const control = button(key === "previous" || key === "next" ? header : bar,
        descriptor(key).label, () => invoke(event(key)));
      controls[key] = control;
    }
    controls.actions.setAttribute("aria-haspopup", "dialog");
    const scale = add(bar, "span", "", "ws-data");
    const area = add(body, "div", "", "graph-area");
    const plot = add(area, "div", "", "graph-plot");
    const labels = add(plot, "div", "", "graph-labels ws-caption");
    add(labels, "span", "DEVICES");
    add(labels, "span", "REPORTED TARGETS");
    const viewport = add(plot, "div", "", "graph-viewport");
    viewport.tabIndex = 0;
    viewport.role = "group";
    viewport.setAttribute("aria-label", "Reported devices and targets");
    const board = add(viewport, "div", "", "graph-board");
    const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("aria-hidden", "true");
    board.append(svg);
    const info = add(area, "section", "", "graph-details");
    info.setAttribute("aria-label", "Selection");
    const help = add(body, "div", "", "graph-help ws-secondary");
    add(help, "p", "Drag a node or use the arrow keys to move it. Drag empty space to pan. Scroll to zoom. Double-click, right-click or press Shift+F10 for node actions.");
    add(help, "p", "Lines show which device reported a target. Reports can be inaccurate. Targets without a matching source have no line.");
    add(help, "p", "Experimental device and target commands · Simulation only. Nothing is sent.", "ws-warning");
    const saved = add(help, "p", "Positions save in this browser.");
    saved.role = "status";
    const dialog = add(root, "dialog", "", "graph-dialog");

    try {
      const stored = options.storage ?? doc.defaultView.localStorage;
      for (const [key, x, y] of JSON.parse(stored.getItem(storageKey) || "[]")) {
        if (/^[a-z0-9]+-[a-z0-9]+$/.test(key) && Number.isFinite(x) && Number.isFinite(y)) {
          positions.set(key, { x: clamp(x), y: clamp(y) });
        }
      }
    } catch {
      saved.textContent = "Saved positions could not be loaded.";
    }

    function save() {
      sync();
      try {
        const storage = options.storage ?? doc.defaultView.localStorage;
        storage.setItem(storageKey, JSON.stringify(Array.from(positions, ([key, p]) => [key, p.x, p.y])));
        saved.textContent = positions.size ? "Layout saved in this browser." : "Positions reset.";
      } catch {
        saved.textContent = "Browser storage unavailable. Layout changes last until reload.";
      }
    }

    function sync() {
      const blocked = {
        previous: !page && "First page.",
        next: page + 1 >= graph.pages.length && "Last page.",
        reset: !positions.size && "No saved positions.",
        in: zoom >= 2 && "Maximum zoom.",
        out: zoom <= 1 && "Graph fits the view.",
        actions: fixture.status === "stale" ? "Refresh stale reports first." : !selected && "Select a node first."
      };
      for (const key of names) disable(controls[key], reason(key) || blocked[key]);
      scale.textContent = Math.round(zoom * 100) + "%";
    }

    function draw() {
      if (!nodes.size || !board.clientWidth) return;
      const sample = board.querySelector(".graph-node");
      const width = sample.offsetWidth, height = sample.offsetHeight;
      const dx = board.clientWidth - width, dy = board.clientHeight - height;
      for (const node of nodes.values()) {
        const { el, x, y } = node;
        node.width = dx;
        node.height = dy;
        el.style.left = x * dx + "px";
        el.style.top = y * dy + "px";
        node.cx = x * dx + width / 2;
        node.cy = y * dy + height / 2;
      }
      for (const { from, to, line } of edges) {
        line.setAttribute("x1", from.cx);
        line.setAttribute("y1", from.cy);
        line.setAttribute("x2", to.cx);
        line.setAttribute("y2", to.cy);
      }
    }

    function move(node, x, y) {
      node.x = clamp(x);
      node.y = clamp(y);
      positions.set(node.key, { x: node.x, y: node.y });
      draw();
    }

    function select(node, emit = true) {
      selected = node;
      info.replaceChildren();
      const linked = [];
      for (const { from, to, line } of edges) {
        const active = from === node || to === node;
        line.classList.toggle("linked", active);
        if (active) linked.push(from === node ? to : from);
      }
      for (const item of nodes.values()) {
        item.el.setAttribute("aria-pressed", item === node);
        item.el.classList.toggle("linked", linked.includes(item));
      }
      add(info, "h3", "Selection");
      if (!node) {
        add(info, "p", "Select a device or target to see its links.", "ws-secondary");
      } else {
        add(info, "strong", node.label);
        add(info, "div", join(node.kind, node.detail), "ws-data");
        if (node.row) {
          const { device_source, rssi, channel, unavailable } = node.row;
          add(info, "div", "Source · " + (device_source || "Unknown"), node.issue ? "ws-warning" : "");
          add(info, "div", join("Channel " + (channel ?? "Unknown"), rssi == null ? "Signal unknown" : rssi + " dBm"));
          if (unavailable) add(info, "div", unavailable, "ws-warning");
        }
        add(info, "h3", node.device ? "Linked targets on this page" : "Reporting device");
        if (!linked.length) add(info, "div", node.issue || "No links on this page.", "ws-warning");
        for (const peer of linked) {
          button(info, peer.label, () => {
            select(peer);
            peer.el.focus();
          });
        }
      }
      sync();
      onEvent?.({ type: "status", documentId, revision, shown: graph.pages[page]?.right.length ?? 0,
        total: graph.total, dropped: fixture.dropped ?? null, selected: node ? 1 : 0 });
      if (emit) onEvent?.({ type: "select", documentId, revision, source: "graph",
        keys: node?.row && !node.row.unavailable ? [node.id] : [],
        device: node?.device?.port ?? node?.peer?.device.port ?? null,
        linked: linked.map(item => item.id) });
    }

    function bindNode(node) {
      const { el } = node;
      const open = e => {
        e.preventDefault();
        select(node);
        invoke(event("actions"));
      };
      el.onclick = () => select(node);
      el.ondblclick = el.oncontextmenu = open;
      el.onkeydown = e => {
        if (e.ctrlKey || e.altKey || e.metaKey) return;
        if (e.shiftKey && e.key === "F10") return open(e);
        const delta = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
        if (!delta) return;
        e.preventDefault();
        if (selected !== node) select(node);
        const step = parseFloat(doc.defaultView.getComputedStyle(root).getPropertyValue("--ws-splitter-step"));
        move(node, node.x + delta[0] * step / node.width, node.y + delta[1] * step / node.height);
        el.scrollIntoView({ block: "nearest", inline: "nearest" });
        save();
      };
      el.onpointerdown = e => {
        if (e.button || drag) return;
        e.stopPropagation();
        el.setPointerCapture(e.pointerId);
        drag = { node, id: e.pointerId, x: e.clientX, y: e.clientY, left: node.x, top: node.y };
      };
    }

    board.onpointerdown = e => {
      if (e.button || drag) return;
      board.setPointerCapture(e.pointerId);
      drag = { id: e.pointerId, x: e.clientX, y: e.clientY, left: viewport.scrollLeft, top: viewport.scrollTop };
    };
    board.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      const { node, x, y, left, top } = drag;
      if (node) move(node, left + (e.clientX - x) / node.width, top + (e.clientY - y) / node.height);
      else viewport.scrollTo(left + x - e.clientX, top + y - e.clientY);
    };
    board.onlostpointercapture = () => {
      if (drag?.node) save();
      drag = null;
    };

    function resize(value) {
      zoom = Math.max(1, Math.min(2, value));
      board.style.width = board.style.height = zoom * 100 + "%";
      if (zoom === 1) viewport.scrollTo(0, 0);
      draw();
      sync();
    }

    viewport.addEventListener("wheel", e => {
      if (e.ctrlKey || e.metaKey || !e.deltaY) return;
      const key = e.deltaY < 0 ? "in" : "out";
      if (!controls[key].disabled) {
        e.preventDefault();
        invoke(event(key));
      }
    }, { passive: false });
    const observer = new ResizeObserver(draw);
    observer.observe(board);

    function dismiss() {
      pending = null;
      if (dialog.open) dialog.close();
      dialog.replaceChildren();
      opener?.focus();
      opener = null;
    }

    function modal(title, cancel) {
      if (!dialog.open) opener = doc.activeElement;
      dialog.replaceChildren();
      dialog.setAttribute("aria-label", title);
      const top = add(dialog, "div", "", "graph-bar");
      add(top, "h2", title);
      const stop = button(top, "STOP ALL", () => { dismiss(); stopAll(); });
      stop.className = "ws-danger";
      disable(stop, !stopAll && "Emergency handler unavailable.");
      const content = add(dialog, "div", "", "graph-content");
      const bar = add(dialog, "div", "", "graph-bar");
      const back = button(bar, cancel, dismiss);
      if (!dialog.open) dialog.showModal();
      back.focus();
      return { content, bar };
    }

    function review(choice) {
      const { input, label, action } = choice;
      const { port, firmware, lines } = input.request;
      const { content, bar } = modal("Confirm dangerous command", "Cancel");
      add(content, "strong", label, "ws-danger");
      add(content, "p", join(selected.label, selected.row?.key, port, firmware, "Revision " + revision));
      add(content, "p", "Simulate these lines in order. No device receives them.");
      add(content, "p", join(action.description, action.label, action.check, action.doubt), "ws-warning");
      add(content, "pre", JSON.parse(lines).join("\n"));
      const confirm = button(bar, "Simulate command", async () => {
        if (!dialog.open || !dialog.contains(confirm) || selected?.id !== input.request.node || reason("actions")) return;
        resolve(input);
        dismiss();
        pending = input;
        notice.textContent = join("Simulation", label, "Waiting for result.");
        let reply;
        try {
          reply = await simulate(input);
        } catch {
          reply = null;
        }
        if (pending !== input) return;
        pending = null;
        const status = reply?.status === "failed" ? join("Failed", reply.error) :
          actions.outcome(reply, input.request);
        notice.textContent = join("Simulation", label, port, status);
        onEvent?.({ type: "result", documentId, revision, id: input.id, status, port, label });
      });
      confirm.className = "ws-danger";
    }

    function commandProblem(node, board, action, source) {
      const device = graph.devices.get(board.port)?.device;
      if (!device || !board.firmware || device.firmware !== board.firmware) return "Device identity changed.";
      if (node.row) return actions.refusal(source, node.original, board, action);
      if (!action.name || !Array.isArray(action.lines) || !action.lines.length ||
          action.lines.some(line => typeof line !== "string" || !line.trim()) ||
          board.commands.filter(a => a.name === action.name).length !== 1) {
        return "Command identity or lines unavailable.";
      }
    }

    function choiceFor(node, board, action, source = fixture) {
      const { port, firmware } = board;
      const key = risks.get(action.danger);
      const item = key && descriptor(key);
      const label = join(action.name, node.row && port,
        item ? [...item.dangerClass, ...item.qualifiers].join(" · ") : "Unknown risk");
      const why = !item ? "Unknown action classification." : reason(key) ||
        commandProblem(node, board, action, source) || !simulate && "Simulation unavailable.";
      const request = Object.freeze({ node: node.id, port, firmware, action: action.name,
        lines: JSON.stringify(action.lines) });
      return { label, why, action, input: Object.freeze(event(key, request)) };
    }

    function menuItems(content, entries, back) {
      content.replaceChildren();
      const list = add(content, "div", "", "graph-menu");
      list.role = "menu";
      list.setAttribute("aria-label", "Node actions");
      const items = [];
      for (const entry of entries) {
        const { label, children, why } = entry;
        const item = button(list, label, () => {
          if (why) return;
          if (children) menuItems(content, children, () => menuItems(content, entries));
          else review(entry);
        });
        item.role = "menuitem";
        item.tabIndex = -1;
        if (children) item.setAttribute("aria-haspopup", "menu");
        else item.className = "ws-danger";
        if (why) {
          item.setAttribute("aria-disabled", "true");
          add(item, "span", why, "ws-secondary");
        }
        items.push(item);
      }
      if (back) button(content, "Back", back);
      list.onkeydown = e => {
        const index = items.indexOf(doc.activeElement);
        const next = { ArrowDown: index + 1, ArrowUp: index - 1, Home: 0, End: items.length - 1 }[e.key];
        if (next != null) {
          items[index].tabIndex = -1;
          const target = items[(next + items.length) % items.length];
          target.tabIndex = 0;
          target.focus();
        } else if (e.key === "ArrowRight" && entries[index]?.children) items[index].click();
        else if (e.key === "ArrowLeft" && back) back();
        else return;
        e.preventDefault();
      };
      items[0].tabIndex = 0;
      items[0].focus();
    }

    async function openMenu(node) {
      const { content } = modal("Node actions", "Close");
      add(content, "p", "Loading actions…");
      const entries = [];
      let empty;
      try {
        if (node.device) {
          const d = node.device;
          const groups = new Map();
          for (const action of d.commands || []) {
            if (action.needs_argument || /[<>\[\]]/.test(action.name)) continue;
            const category = action.category || "Other";
            if (!groups.has(category)) groups.set(category, []);
            groups.get(category).push(choiceFor(node, d, action));
          }
          for (const [label, children] of groups) {
            if (children.length === 1) entries.push(children[0]);
            else entries.push({ label: label + " (" + children.length + ")", children });
          }
          empty = d.driver_type === "stream" ? "Stream device. No text commands." :
            d.driver_type === "controlmap" ? "Use the device web UI." : "No commands for this firmware.";
        } else if (node.row.unavailable || !node.peer) {
          empty = node.row.unavailable || "No actions. The reporting device is unavailable.";
        } else {
          const offer = fixture.actions ? await fixture.actions(node.row.key) :
            fixture.offers?.find(o => o.target === node.row.key);
          if (!dialog.contains(content)) return;
          if (offer && offer.target !== node.row.key) throw Error("Target changed");
          empty = offer?.none || "No applicable actions.";
          const source = fixture.actions ? { ...fixture, offers: [offer] } : fixture;
          for (const board of offer?.boards || []) {
            for (const action of board.actions) entries.push(choiceFor(node, board, action, source));
          }
        }
        if (entries.length) menuItems(content, entries);
        else content.textContent = empty;
      } catch {
        content.textContent = "Actions unavailable. Rebuild and review again.";
      }
    }

    function render(keys) {
      drag = null;
      dismiss();
      nodes.clear();
      edges.length = 0;
      board.replaceChildren(svg);
      svg.replaceChildren();
      info.replaceChildren();
      notice.textContent = "";
      body.hidden = true;
      summary.textContent = "";
      selected = null;
      graph = null;
      const state = {
        loading: "Loading reports…", denied: "Access denied. Check your permissions.",
        failed: "Reports failed to load. Reopen the target pool.",
        unavailable: "Reports unavailable. Reopen the target pool.",
        empty: "No targets in the shared pool.", "no-matches": "No matching reports. Change the filter."
      };
      const blocked = reason("rebuild") ||
        (Object.hasOwn(state, fixture.status) && state[fixture.status]) ||
        (!Array.isArray(fixture.rows ?? fixture.targets) && state.unavailable);
      if (blocked) {
        notice.textContent = blocked;
        disable(controls.previous, blocked);
        disable(controls.next, blocked);
        onEvent?.({ type: "status", documentId, revision, status: "unavailable", selected: 0 });
        return;
      }
      graph = snapshot(fixture);
      const wanted = keys?.length === 1 ? keys[0] : null;
      if (wanted) {
        const index = graph.pages.findIndex(p => p.right.some(n => !n.row.unavailable && n.id === wanted));
        if (index >= 0) page = index;
      }
      page = Math.max(0, Math.min(page, graph.pages.length - 1));
      const { left, right, start } = graph.pages[page] || { left: [], right: [] };
      summary.textContent = join(right.length ? "Reports " + (start + 1) + "–" +
        (start + right.length) + " of " + graph.total : graph.total ? "Other devices" : state.empty,
        "Dropped " + (fixture.dropped ?? "Unknown"));
      notice.textContent = join(fixture.status === "stale" && "Stale reports. Reopen the target pool.",
        !left.length && "No connected device on this page.",
        fixture.removed_since_cleared && "Targets removed since last clear.",
        [...graph.devices.values()].includes(null) && "Duplicate device identity. Check the source.");
      body.hidden = false;
      area.hidden = !left.length && !right.length;
      board.style.setProperty("--graph-count", Math.max(left.length, right.length));
      for (const column of [left, right]) {
        column.forEach((node, i) => {
          node.key = layoutKey(node.id);
          Object.assign(node, positions.get(node.key) || {
            x: node.device ? 0.1 : 0.9, y: (i + 0.5) / column.length
          });
          const el = node.el = button(board, "", null);
          el.className = "graph-node";
          el.title = join(node.kind, node.label, node.detail, node.issue && node.row.device_source);
          add(el, "span", join(node.kind, node.label));
          add(el, "span", node.issue || node.detail || "Unknown", node.issue ? "ws-warning" : "ws-secondary");
          nodes.set(node.id, node);
          bindNode(node);
          if (node.peer) {
            const line = doc.createElementNS(svg.namespaceURI, "line");
            svg.append(line);
            edges.push({ from: node.peer, to: node, line });
          }
        });
      }
      const found = nodes.get(wanted);
      select(found?.row?.unavailable ? null : found, false);
      resize(zoom);
    }

    function invoke(input) {
      if (destroyed || !graph || dialog.open) return false;
      if (registry.reason(input.id, current())) return false;
      const { id } = resolve(input);
      switch (id) {
        case "graph.previous":
        case "graph.next":
          if (controls[id.split(".")[1]].disabled) return false;
          page += id === "graph.next" ? 1 : -1;
          render();
          break;
        case "graph.reset":
        case "graph.arrange":
          positions.clear();
          render([selected?.id]);
          resize(1);
          save();
          break;
        case "graph.rebuild": render([selected?.id]); break;
        case "graph.in": resize(zoom + 0.25); break;
        case "graph.out": resize(zoom - 0.25); break;
        case "graph.fit": resize(1); break;
        case "graph.actions":
          if (!selected || fixture.status === "stale") return false;
          openMenu(selected);
          break;
        default: return false;
      }
      return true;
    }

    function appearance() {
      root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
      root.dataset.density = host.closest("[data-density]")?.dataset.density || "default";
    }

    appearance();
    const theme = new MutationObserver(appearance);
    theme.observe(doc.body, { attributes: true, attributeFilter: ["data-theme", "data-density"] });
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    doc.addEventListener("cancelConfirmation", dismiss);
    doc.addEventListener("deviceChanged", dismiss);
    render(options.keys);
    return {
      invoke,
      update(next) {
        if (destroyed || next.documentId !== documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= revision) return false;
        ({ fixture = fixture, revision, registry = registry, role = role, host: platform = platform } = next);
        render(next.keys ?? [selected?.id]);
        return true;
      },
      destroy() {
        destroyed = true;
        dismiss();
        observer.disconnect();
        theme.disconnect();
        doc.removeEventListener("cancelConfirmation", dismiss);
        doc.removeEventListener("deviceChanged", dismiss);
        root.remove();
      }
    };
  }

  return { version: 1, createRegistry, snapshot, mount };
});
