(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    root.CCPlaceView = api;
    root.WorkspaceRoutes.registerExtension("map", "wire-place-view", api.mount);
  }
})(globalThis, function () {
  "use strict";

  const mounted = new WeakMap();
  const world = [-85.05112878, -180, 85.05112878, 180];
  const longitude = x => ((x + 180) % 360 + 360) % 360 - 180;
  const latitude = y => Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * 180 / Math.PI;

  function move([south, west, north, east], scale, dx, dy) {
    const y = lat => (1 - Math.asinh(Math.tan(lat * Math.PI / 180)) / Math.PI) / 2;
    const width = east - west + (west > east ? 360 : 0);
    const height = y(south) - y(north);
    if (width * scale >= 360) return world;
    if (width * scale < 360 / 2 ** 19) return [south, west, north, east];
    const x = west + width * (.5 + dx), half = height * scale / 2;
    const center = Math.max(half, Math.min(1 - half, y(north) + height * (.5 + dy)));
    return [latitude(center + half), longitude(x - width * scale / 2),
      latitude(center - half), longitude(x + width * scale / 2)];
  }

  function mount(root, initial, command = "places.view") {
    if (mounted.has(root)) return mounted.get(root);
    if (command === "places.view" && initial.scope !== "map") {
      return {update() {}, unmount() {}};
    }
    const doc = root.ownerDocument, win = doc.defaultView;
    let context = initial, closed = false, generation = 0, expiry, invoking;
    let renderer, opening, fallbackReason = "", outline, view, group, page, selected;
    let bbox = world, bounds, ratio;
    const canOpen = () => context.role === "operator" && context.capabilities.local === true &&
      context.capabilities["placeRead." + command] === true;

    function add(parent, tag, text, name) {
      const item = doc.createElement(tag);
      if (name) item.className = name;
      if (text != null) item.textContent = text;
      parent.append(item);
      return item;
    }
    function button(parent, text, action) {
      const item = add(parent, "button", text);
      item.type = "button";
      item.addEventListener("click", action);
      return item;
    }
    const panel = add(root, "div", null, "geo-map");
    const controls = add(panel, "div", null, "geo-line");
    add(controls, "span", "Private session. Showing locations can identify a journey.", "ws-warning");
    const open = button(controls, "Show selected records", () => request("open"));
    button(controls, "Hide locations", hideLocations);
    const filters = add(panel, "div", null, "geo-line");
    const kind = add(add(filters, "label", "Layer"), "select");
    for (const key of ["", "track", "mesh", "aircraft", "reference", "event", "alert",
      "wifi", "ble", "bt", "radio", "coverage", "planned"]) {
      add(kind, "option", key || "All layers").value = key;
    }
    const times = ["From UTC", "Until UTC (exclusive)"].map(label => {
      const input = add(add(filters, "label", label), "input");
      input.type = "datetime-local";
      return input;
    });
    for (const field of [kind, ...times]) field.addEventListener("change", menuRequest);
    const density = button(filters, "Density", () => {
      density.setAttribute("aria-pressed", String(density.getAttribute("aria-pressed") !== "true"));
      draw();
    });
    density.setAttribute("aria-pressed", "false");
    const message = add(panel, "div", "", "geo-line");
    message.setAttribute("role", "status");
    const summary = add(panel, "div", "", "geo-line");
    const split = add(panel, "div", null, "geo-split");
    const list = add(split, "section");
    const bar = add(split, "div", null, "geo-divider");
    const map = add(split, "section");
    const nav = add(map, "div", null, "geo-line");
    for (const [label, scale, dx, dy] of [["Zoom in", .5, 0, 0], ["Zoom out", 2, 0, 0],
      ["West", 1, -.25, 0], ["East", 1, .25, 0], ["North", 1, 0, -.25], ["South", 1, 0, .25]]) {
      button(nav, label, () => navigate(move(bbox, scale, dx, dy)));
    }
    button(nav, "World", () => navigate(world));
    const plot = add(map, "div", null, "geo-plot");
    plot.setAttribute("aria-label", "Offline map. Use the linked records to select points.");
    const status = add(map, "div", "Opening offline map…", "geo-line");
    const pager = add(list, "div", null, "geo-line");
    const all = button(pager, "All records", () => request("page"));
    const previous = button(pager, "Previous", () => changePage(page.offset - 200));
    const next = button(pager, "Next", () => changePage(page.offset + 200));
    const range = add(pager, "span");
    const table = add(list, "table");
    table.setAttribute("aria-label", "Linked records");
    const head = add(add(table, "thead"), "tr");
    for (const label of ["Record", "Layer", "Position"]) add(head, "th", label);
    const body = add(table, "tbody");
    const detail = add(panel, "div", "", "geo-line geo-detail");
    const css = win.getComputedStyle(split);
    const size = key => parseFloat(css.getPropertyValue("--ws-" + key));
    bar.tabIndex = 0;
    bar.setAttribute("role", "separator");
    bar.setAttribute("aria-label", "Records width");
    bar.setAttribute("aria-orientation", "vertical");
    function layout() {
      bounds = win.CCTreeSplit?.layout(split.clientWidth, ratio ?? size("packet-tree") / 100,
        size("list-min"), size("pane-min"), size("splitter-target"));
      bar.hidden = !bounds;
      split.style.flexDirection = bounds ? "row" : "column-reverse";
      list.style.flexBasis = bounds ? bounds.size + "px" : "auto";
      if (bounds) {
        bar.setAttribute("aria-valuenow", bounds.size);
        bar.setAttribute("aria-valuemin", bounds.min);
        bar.setAttribute("aria-valuemax", bounds.max);
      }
    }
    bar.addEventListener("keydown", e => {
      if (!bounds) return;
      const step = size("splitter-step");
      const target = {ArrowLeft: bounds.size - step, ArrowRight: bounds.size + step,
        Home: bounds.min, End: bounds.max}[e.key];
      if (target == null) return;
      e.preventDefault();
      ratio = target / bounds.available;
      layout();
    });
    bar.addEventListener("pointerdown", e => bar.setPointerCapture(e.pointerId));
    bar.addEventListener("pointermove", e => {
      if (!bounds || !bar.hasPointerCapture(e.pointerId)) return;
      ratio = (e.clientX - split.getBoundingClientRect().left) / bounds.available;
      layout();
    });
    bar.addEventListener("dblclick", () => { ratio = null; layout(); });
    layout();

    function showStatus(report) {
      status.textContent = [fallbackReason, report.text, !outline && "Outline unavailable."]
        .filter(Boolean).join(" · ");
    }
    function reduced(reason) {
      if (closed || fallbackReason) return;
      const focused = plot.contains(doc.activeElement);
      fallbackReason = reason;
      renderer?.destroy();
      renderer = null;
      plot.replaceChildren();
      try {
        const canvas = add(plot, "canvas");
        canvas.setAttribute("aria-label", "Map records");
        canvas.style.width = canvas.style.height = "100%";
        canvas.width = plot.clientWidth;
        canvas.height = plot.clientHeight;
        renderer = win.CCPlaceFallback.create(canvas, {onSelect: pick, onStatus: showStatus});
        if (focused) canvas.focus();
        draw();
      } catch {
        status.textContent = reason + " Drawing unavailable. Use the table.";
      }
    }
    function baseFor(base) {
      if (!base) return;
      const type = fallbackReason && base.type === "vector" ? "projection" : base.type;
      return {...base, async load({z, x, y}, signal) {
        const tile = base.tiles[z + "/" + x + "/" + y];
        if (!tile?.[type]) return null;
        signal.throwIfAborted();
        const data = await context.places.resource(type, tile[type]);
        signal.throwIfAborted();
        return data;
      }};
    }
    async function draw() {
      if (closed || !plot.clientWidth || !plot.clientHeight) return;
      if (!renderer) {
        if (!opening && !fallbackReason) opening = start();
        return;
      }
      const canvas = fallbackReason && plot.children[0];
      if (canvas) {
        canvas.width = plot.clientWidth;
        canvas.height = plot.clientHeight;
      }
      const active = renderer;
      const heat = density.getAttribute("aria-pressed") === "true";
      try {
        await active.show({...view, context: "revealed", outline, bbox, selected,
          base: baseFor(view?.base), layers: {...view?.layers, density: heat}});
        if (active === renderer && selected != null) renderer.select(selected);
      } catch {
        if (active !== renderer) return;
        if (!fallbackReason) reduced("MapLibre could not start.");
        else status.textContent = "Drawing unavailable. Use the table.";
      }
    }
    async function start() {
      try {
        await context.places.load();
        if (closed) return;
        const gl = await win.CCPlaceGL.create(plot, {places: context.places,
          planView: win.CCPlaceFallback.planView, onSelect: pick, onStatus: showStatus,
          onFailure: reduced});
        if (closed) return gl.destroy();
        renderer = gl;
        draw();
      } catch {
        reduced("Map asset unavailable.");
      } finally {
        opening = null;
      }
    }

    function select(id, publish = true) {
      if (!view || !page) return;
      const i = page.rows.findIndex(row => row.id === id);
      if (i < 0) {
        request("locate", {member: id}, () => select(id, publish));
        return;
      }
      selected = id;
      const row = page.rows[i];
      Array.from(body.children).forEach((tr, j) => tr.setAttribute("aria-selected", String(i === j)));
      renderer?.select(id);
      detail.textContent = [row.kind, row.role, row.state,
        row.observedUtcMs == null ? "Time unknown" : new Date(row.observedUtcMs).toISOString(),
        row.lat != null && row.lat + "°, " + row.lon + "°"].filter(Boolean).join(" · ");
      if (publish) context.places.select({documentId: context.documentId,
        revision: context.revision, key: id});
    }
    function tablePage(result) {
      page = result;
      previous.disabled = !page?.offset;
      next.disabled = !page || page.offset + page.rows.length >= page.total;
      all.disabled = !group;
      range.textContent = page?.rows.length ? (group ? "Members " : "") +
        (page.offset + 1) + "–" + (page.offset + page.rows.length) + " of " + page.total : "No rows";
      body.replaceChildren();
      const buttons = [];
      for (const [i, row] of (page?.rows ?? []).entries()) {
        const tr = add(body, "tr");
        tr.setAttribute("aria-selected", String(row.id === selected));
        const b = button(add(tr, "td"), "Record " + (page.offset + i + 1), () => select(row.id));
        buttons.push(b);
        b.addEventListener("keydown", e => {
          const target = {ArrowDown: i + 1, ArrowUp: i - 1, Home: 0, End: buttons.length - 1}[e.key];
          if (!buttons[target]) return;
          e.preventDefault();
          buttons[target].focus();
          select(page.rows[target].id);
        });
        add(tr, "td", row.kind);
        add(tr, "td", row.state);
      }
    }
    function pick(target) {
      if (view?.revision !== target.revision || !view) return;
      if (!["cluster", "cell", "density"].includes(target.layer)) return select(target.id);
      group = target;
      changePage(0);
    }
    async function changePage(offset) {
      if (!group) return request("page", {offset});
      if (group.layer !== "cluster") return request("cell", {member: group.id, offset});
      const before = generation, target = group;
      try {
        const keys = await renderer.leaves(target, offset);
        if (before === generation && group === target) request("leaves", {member: keys.join(","), offset});
      } catch {
        if (before === generation) message.textContent = "Select the group again to read its members.";
      }
    }
    function navigate(nextBox) {
      if (view) request("view", {}, null, nextBox);
      else { bbox = nextBox; draw(); }
    }
    function inputs(action, box = bbox) {
      const [south, west, north, east] = box;
      const [start, end] = times.map(input => input.value ? Date.parse(input.value + "Z") : -1);
      const plan = plot.clientWidth && plot.clientHeight ? win.CCPlaceFallback?.planView({
        bbox: box, width: plot.clientWidth, height: plot.clientHeight}) : null;
      return {action, south, west, north, east, zoom: plan?.zoom ?? 0, offset: 0,
        kind: kind.value, start, end, reveal: true, member: "",
        selection: action === "open" ? "" : view.revision};
    }
    function menuRequest() {
      context.requests[command] = inputs("open");
    }
    function reset(reason) {
      generation++;
      clearTimeout(expiry);
      view = page = group = selected = null;
      bbox = world;
      summary.textContent = detail.textContent = "";
      message.textContent = reason;
      tablePage(null);
      open.disabled = !canOpen();
      menuRequest();
      if (renderer && (!plot.clientWidth || !plot.clientHeight)) {
        renderer.destroy();
        renderer = null;
        plot.replaceChildren();
        fallbackReason = "";
      } else draw();
    }
    async function reveal(result, ticket, started) {
      if (result.context !== "revealed") return reset(result.warning || "Locations hidden.");
      const {summary: totals, index, page: first, chunks, source, credits, remainingMs} = result;
      const revision = totals.revision;
      if (index.revision !== revision || first.revision !== revision) throw new Error();
      const rows = [], line = [...(result.line ?? [])], plan = [...(result.plan ?? [])];
      for (const lease of chunks) {
        const batch = await context.places.resource("projection", lease);
        if (generation !== ticket) return;
        for (const shape of batch.shapes ?? []) {
          (shape.layer === "plan" ? plan : line).push(shape);
        }
        for (const chunk of batch.chunks) {
          if (chunk.revision !== revision || chunk.offset !== rows.length ||
              chunk.points.length > 200 || chunk.total !== totals.points) throw new Error();
          rows.push(...chunk.points);
        }
      }
      const remaining = remainingMs - (performance.now() - started);
      if (!(remaining > 0) || rows.length !== totals.points || rows.length > 100000) throw new Error();
      expiry = setTimeout(() => reset("Private view expired. Show the records again."), remaining);
      const samples = rows.filter(row => row.order != null).sort((a, b) => a.order - b.order);
      for (let i = 1; i < samples.length; i++) {
        if (samples[i].order !== samples[i - 1].order + 1) samples[i].gapBefore = true;
      }
      if (samples.length) line.push({samples});
      view = {revision, rows, index, credits, summary: totals, base: result.base,
        grid: result.grid, line, plan, fence: result.fence};
      summary.textContent = [source, totals.total + " records", totals.points + " placed",
        totals.unplaced + " unplaced", totals.withheld + " withheld", totals.clipped + " clipped",
        totals.dropped + " dropped", rows.filter(row => row.gapBefore).length + " gaps",
        (totals.aggregate ?? 0) + " aggregates", (totals.nonPoint ?? 0) + " shapes",
        (totals.omittedShapes ?? 0) + " shapes omitted"].join(" · ");
      message.textContent = totals.total ? "Private view" : "No matches. Change the filters.";
      tablePage(first);
      draw();
    }
    async function request(action, fields = {}, after, box = bbox) {
      if (closed || !canOpen() || action !== "open" && !view) return;
      const data = {...inputs(action, box), ...fields};
      if (action === "open") {
        reset("Reading the selected recording…");
        bbox = box;
      }
      const ticket = ++generation, started = performance.now();
      context.requests[command] = data;
      invoking = ticket;
      try {
        const result = await context.invoke(command, data);
        if (ticket !== generation) return;
        if (!result) return reset("View unavailable or changed. Open an authorized recording.");
        if (action === "open") return await reveal(result, ticket, started);
        if (action === "view") {
          if (result.index.revision !== view.revision) throw new Error();
          bbox = box;
          view.index = result.index;
          if (group) { group = null; request("page"); }
          draw();
        } else {
          if (result.page.revision !== view.revision ||
              action === "locate" && !result.page.rows.some(row => row.id === data.member)) {
            throw new Error();
          }
          if (action === "page" || action === "locate") group = null;
          tablePage(action === "leaves" ?
            {...result.page, offset: data.offset, total: group.count} : result.page);
          after?.();
        }
      } catch {
        if (ticket === generation) reset("Read interrupted. Reopen the recording.");
      } finally {
        if (invoking === ticket) invoking = null;
        if (!closed && context.requests[command] === data) menuRequest();
      }
    }
    const unsubscribeResult = context.places.onResult(event => {
      if (invoking || closed || !canOpen() || event.id !== command ||
          event.documentId !== context.documentId || event.revision !== context.revision ||
          doc.visibilityState === "hidden") return;
      const box = bbox;
      reset("Reading the selected recording…");
      bbox = box;
      const ticket = generation;
      reveal(event.result, ticket, performance.now()).catch(() => {
        if (generation === ticket) reset("Read interrupted. Reopen the recording.");
      });
    });
    const unsubscribe = context.places.onSelection(event => {
      if (view && event.documentId === context.documentId && event.revision === context.revision &&
          event.key !== selected) select(event.key, false);
    });
    function hideLocations() {
      context.places.close();
      reset("Locations hidden.");
    }
    const hide = () => { if (doc.visibilityState === "hidden") hideLocations(); };
    doc.addEventListener("visibilitychange", hide);
    const observer = win.ResizeObserver && new win.ResizeObserver(() => { layout(); draw(); });
    observer?.observe(plot);
    observer?.observe(split);
    const controller = new AbortController();
    function update(nextContext) {
      if (closed || nextContext.documentId !== context.documentId || nextContext.revision <= context.revision) return;
      context = nextContext;
      reset("Document changed. Show the records again.");
    }
    function unmount() {
      if (closed) return;
      closed = true;
      generation++;
      clearTimeout(expiry);
      controller.abort();
      observer?.disconnect();
      doc.removeEventListener("visibilitychange", hide);
      unsubscribe();
      unsubscribeResult();
      renderer?.destroy();
      context.places.close();
      delete context.requests[command];
      view = page = group = null;
      panel.remove();
      mounted.delete(root);
    }
    const instance = {update, unmount};
    mounted.set(root, instance);
    reset("Open a reviewed recording to show its positions.");
    win.fetch("/api/maps/world-outline", {mode: "same-origin", redirect: "error",
      signal: controller.signal}).then(response => response.ok ? response.json() : null)
      .then(data => { if (!closed && data?.features) { outline = data; draw(); } })
      .catch(() => {});
    return instance;
  }

  return Object.freeze({mount});
});
