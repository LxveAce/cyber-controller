(function () {
  "use strict";
  const table = document.getElementById("hunt-targets-rows");
  const svg = document.getElementById("target-graph");
  if (!table || !svg) return;

  const summary = document.getElementById("graph-summary");
  const drawing = document.getElementById("graph-drawing");
  const previous = document.getElementById("graph-prev");
  const next = document.getElementById("graph-next");
  const reset = document.getElementById("graph-reset");
  const status = document.getElementById("graph-save");
  const storageKey = "cc.targetGraph.v1";
  const pageSize = 8;
  let page = 0, signature = "", drag = null;
  const positions = new Map();

  // Keep labels, addresses and port names out of browser storage.
  function layoutKey(id) {
    let a = 2166136261, b = 5381;
    for (let i = 0; i < id.length; i++) {
      a = Math.imul(a ^ id.charCodeAt(i), 16777619);
      b = Math.imul(b, 33) ^ id.charCodeAt(i);
    }
    return (a >>> 0).toString(16).padStart(8, "0") + (b >>> 0).toString(16).padStart(8, "0");
  }

  try {
    const saved = JSON.parse(localStorage.getItem(storageKey));
    if (Array.isArray(saved)) {
      for (const entry of saved) {
        if (!Array.isArray(entry) || entry.length !== 3) continue;
        const [key, x, y] = entry;
        if (typeof key === "string" && /^[0-9a-f]{16}$/.test(key) &&
            Number.isFinite(x) && Number.isFinite(y)) positions.set(key, {x, y});
      }
    }
  } catch {
    status.textContent = "Saved positions could not be loaded.";
  }

  function saveLayout(node) {
    if (node) positions.set(node.key, {x: node.x, y: node.y});
    reset.disabled = !positions.size;
    try {
      localStorage.setItem(storageKey, JSON.stringify(Array.from(positions, ([key, p]) => [key, p.x, p.y])));
      status.textContent = "Layout saved in this browser.";
    } catch {
      status.textContent = "Browser storage unavailable. Positions last until you reload.";
    }
  }

  function moveNode(node, x, y) {
    node.x = Math.round(Math.max(150, Math.min(650, x)));
    node.y = Math.round(Math.max(34, Math.min(526, y)));
    node.group.setAttribute("transform", "translate(" + node.x + " " + node.y + ")");
    for (const line of node.lines) {
      if (node.device) {
        line.setAttribute("x1", node.x);
        line.setAttribute("y1", node.y);
      } else {
        line.setAttribute("x2", node.x);
        line.setAttribute("y2", node.y);
      }
    }
  }

  function graphPoint(event) {
    return new DOMPoint(event.clientX, event.clientY).matrixTransform(svg.getScreenCTM().inverse());
  }

  function bindNode(node) {
    const group = node.group;
    group.addEventListener("pointerdown", event => {
      if (drag || event.button !== 0) return;
      const start = graphPoint(event);
      group.setPointerCapture(event.pointerId);
      drag = {id: event.pointerId, node, start, x: node.x, y: node.y};
    });
    group.addEventListener("pointermove", event => {
      if (!drag || drag.node !== node || event.pointerId !== drag.id) return;
      const point = graphPoint(event);
      moveNode(node, drag.x + point.x - drag.start.x, drag.y + point.y - drag.start.y);
    });
    function releaseNode(event) {
      if (drag && drag.node === node && event.pointerId === drag.id) finishDrag();
    }
    group.addEventListener("pointerup", releaseNode);
    group.addEventListener("lostpointercapture", releaseNode);
    group.addEventListener("keydown", event => {
      const step = {ArrowLeft: [-10, 0], ArrowRight: [10, 0], ArrowUp: [0, -10], ArrowDown: [0, 10]}[event.key];
      if (!step) return;
      event.preventDefault();
      moveNode(node, node.x + step[0], node.y + step[1]);
      saveLayout(node);
    });
  }

  function finishDrag() {
    const {node, x, y} = drag;
    drag = null;
    if (node.x !== x || node.y !== y) saveLayout(node);
  }

  function svgElement(tag, parent) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    parent.appendChild(el);
    return el;
  }

  function nodeLabel(group, text, y, color) {
    const line = svgElement("text", group);
    line.setAttribute("y", y);
    line.setAttribute("fill", color);
    line.setAttribute("font-size", "15");
    let visible = "", space = 28;
    for (const char of text) {
      space -= char.codePointAt(0) > 255 ? 2 : 1;
      if (space < 0) break;
      visible += char;
    }
    line.textContent = visible === text ? text : visible + "…";
  }

  function makeNode(id, device, name, detail, source) {
    const group = svgElement("g", svg);
    group.setAttribute("tabindex", "0");
    group.setAttribute("cursor", "move");
    group.style.touchAction = "none";
    svgElement("title", group).textContent = name + " · " + detail + (source ? " · Reported by " + source : "");
    const rect = svgElement("rect", group);
    const color = device ? "var(--acc-lt)" : "var(--blue)";
    rect.setAttribute("x", "-142");
    rect.setAttribute("y", "-28");
    rect.setAttribute("width", "284");
    rect.setAttribute("height", "56");
    rect.setAttribute("rx", device ? "28" : "8");
    rect.setAttribute("fill", "var(--card)");
    rect.setAttribute("stroke", color);
    rect.setAttribute("stroke-width", "2");
    nodeLabel(group, name, -4, "var(--tx2)");
    nodeLabel(group, detail, 16, color);
    const node = {group, key: layoutKey(id), device, lines: []};
    bindNode(node);
    return node;
  }

  function arrangeColumn(nodes, x) {
    let index = 0;
    for (const node of nodes.values()) {
      const point = positions.get(node.key) || {x, y: (index + 0.5) * 560 / nodes.size};
      moveNode(node, point.x, point.y);
      index++;
    }
  }

  function renderGraph() {
    // Hunt replaces the table on refresh and inserts the selection cells before observers run.
    const reports = [];
    for (const row of table.rows) {
      if (row.cells.length !== 8) continue;
      const value = i => {
        const text = row.cells[i].textContent;
        return text.trim() && text.trim() !== "—" ? text : "";
      };
      const type = value(1), name = value(2), address = value(3), source = value(7);
      const id = row.dataset.targetKey || JSON.stringify([type, address || [source, name]]);
      reports.push({id, type, name, address, source});
    }
    reports.sort((a, b) => a.source === b.source ? a.id.localeCompare(b.id) : a.source.localeCompare(b.source));
    page = Math.min(page, Math.max(0, Math.ceil(reports.length / pageSize) - 1));
    const start = page * pageSize;
    const visible = reports.slice(start, start + pageSize);
    previous.disabled = page === 0;
    next.disabled = start + pageSize >= reports.length;
    drawing.hidden = !reports.length;
    reset.disabled = !positions.size;
    const count = reports.length ? "Reports " + (start + 1) + "–" + (start + visible.length) + " of " + reports.length :
      "No targets in the shared pool.";
    if (summary.textContent !== count) summary.textContent = count;
    const current = JSON.stringify(visible);
    if (current === signature) return;
    signature = current;
    if (drag) finishDrag();
    svg.textContent = "";
    const edges = svgElement("g", svg);
    edges.setAttribute("stroke", "var(--mut)");
    edges.setAttribute("stroke-width", "2");
    const devices = new Map(), targets = new Map();
    for (const report of visible) {
      const {id, type, name, address, source} = report;
      if (!targets.has(id)) {
        targets.set(id, makeNode("target:" + id, false, name || address || "Unnamed target",
          type + (name && address ? " · " + address : ""), source));
      }
      if (!source) continue;
      if (!devices.has(source)) devices.set(source, makeNode("device:" + source, true, source, "Reporting device"));
      const line = svgElement("line", edges);
      devices.get(source).lines.push(line);
      targets.get(id).lines.push(line);
    }
    arrangeColumn(devices, 165);
    arrangeColumn(targets, 635);
  }

  previous.addEventListener("click", () => { page--; renderGraph(); });
  next.addEventListener("click", () => { page++; renderGraph(); });
  reset.addEventListener("click", () => {
    drag = null;
    positions.clear();
    saveLayout();
    signature = "";
    renderGraph();
  });
  new MutationObserver(renderGraph).observe(table, {childList: true});
  renderGraph();
})();
