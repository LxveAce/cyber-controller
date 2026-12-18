"use strict";

WorkspaceRoutes.registerExtension("aircraft", "parity-aircraft-viewer", (root, context) => {
  const id = "aircraft.inspect";
  const life = new AbortController();
  const doc = root.ownerDocument;
  const pageSize = 8;
  const unknown = "Unknown";
  const measure = (n, suffix, places = 0) => n == null ? unknown : n.toFixed(places) + suffix;
  const utc = t => new Date(t * 1000).toISOString().replace("T", " ");
  const age = t => measure(Math.floor(t), " s");
  let snapshot, selected = "", pointTime, received, timer, generation = 0;

  function add(parent, tag, text, css) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (css) node.className = css;
    parent.append(node);
    return node;
  }

  root.classList.add("air-view");
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Aircraft evidence");
  add(root, "style", `
    .air-view { min-width: 0; font-size: var(--ws-control-size); }
    .air-view [hidden] { display: none; }
    .air-view :is(h3, p, dl) { margin: var(--ws-gap-sm) 0; }
    .air-view .av-bar, .air-view label {
      display: flex; align-items: center; flex-wrap: wrap; gap: var(--ws-gap-sm);
    }
    .air-view select { max-width: 100%; }
    .air-view .av-pair {
      display: grid; gap: var(--ws-gap-md); align-items: start;
      grid-template-columns: repeat(auto-fit, minmax(min(100%, var(--ws-list-min)), 1fr));
    }
    .air-view [role=listbox] { margin-block: var(--ws-gap-sm); }
    .air-view [role=option] {
      display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center;
      padding: var(--ws-gap-xs) var(--ws-control-inset); gap: var(--ws-gap-xs);
      min-height: var(--ws-row-height); cursor: pointer;
      border-bottom: var(--ws-divider-width) solid var(--ws-row-line);
      border-left: var(--ws-selection-width) solid transparent;
    }
    .air-view [aria-selected=true] { background: var(--ws-selection); border-left-color: var(--ws-focus); }
    .air-view [role=listbox]:focus-visible { outline: var(--ws-focus-width) solid var(--ws-focus); }
    .air-view dl {
      display: grid; gap: var(--ws-gap-xs) var(--ws-gap-md);
      grid-template-columns: repeat(auto-fit, minmax(min(100%, var(--ws-pane-min)), 1fr));
    }
    .air-view dl div { display: flex; justify-content: space-between; flex-wrap: wrap; }
    .air-view dt { color: var(--ws-secondary); }
    .air-view dd { margin: 0; overflow-wrap: anywhere; }
    .air-view svg { display: block; width: 100%; max-width: var(--ws-list-min); margin: auto; }
    .air-view svg * { vector-effect: non-scaling-stroke; }
    .air-view svg .av-path { stroke: var(--ws-focus); }
    .air-view svg .av-marker { stroke: var(--ws-warning); }
  `);
  const bar = add(root, "div", null, "av-bar");
  const source = add(add(bar, "label", "Evidence"), "select");
  const order = add(add(bar, "label", "Order"), "select");
  source.setAttribute("aria-label", "Evidence");
  order.setAttribute("aria-label", "Order");
  add(order, "option", "Latest first").value = "latest";
  add(order, "option", "Nearest first").value = "nearest";
  const refresh = add(bar, "button", "Refresh aircraft");
  const detach = add(bar, "button", "Detach viewer");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const counts = add(root, "p", "", "ws-secondary");
  const columns = add(root, "div", null, "av-pair");
  const aircraft = picker(add(columns, "section"), "Contacts", row => {
    if (selected !== row.icao) pointTime = null;
    selected = row.icao;
    read();
  });
  const details = add(columns, "section");
  const lower = add(root, "div", null, "av-pair");
  const plot = add(lower, "section");
  const positions = picker(add(lower, "section"), "Positions", point => {
    pointTime = point.time;
    drawTrail();
  });

  function picker(parent, name, choose) {
    const controls = add(parent, "div", null, "av-bar");
    add(controls, "h3", name);
    const prev = add(controls, "button", "Previous");
    const pages = add(controls, "span");
    const next = add(controls, "button", "Next");
    const list = add(parent, "div", null, "ws-data");
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", name);
    list.tabIndex = 0;
    let start = 0, rows = [], index = -1, render;
    function show() {
      list.replaceChildren();
      list.removeAttribute("aria-activedescendant");
      const end = Math.min(start + pageSize, rows.length);
      prev.disabled = !start;
      next.disabled = end === rows.length;
      pages.textContent = (rows.length ? start + 1 : 0) + "–" + end + " of " + rows.length;
      for (let i = start; i < end; i++) {
        const option = add(list, "div");
        option.id = "av-" + name + i;
        option.setAttribute("role", "option");
        option.setAttribute("aria-posinset", i + 1);
        option.setAttribute("aria-setsize", rows.length);
        option.setAttribute("aria-selected", i === index);
        if (i === index) list.setAttribute("aria-activedescendant", option.id);
        render(option, rows[i]);
        option.onclick = () => { list.focus(); pick(i); };
      }
    }
    function pick(i) {
      if (!rows.length) return;
      index = Math.max(0, Math.min(rows.length - 1, i));
      start = index - index % pageSize;
      show();
      choose(rows[index]);
    }
    function page(direction) {
      if (name === "Positions") pick(start + direction * pageSize);
      else {
        start += direction * pageSize;
        show();
      }
      list.focus();
    }
    prev.onclick = () => page(-1);
    next.onclick = () => page(1);
    list.onkeydown = event => {
      if (event.altKey || event.ctrlKey || event.metaKey || !rows.length) return;
      const here = index >= start && index < start + pageSize ? index : start;
      const target = {Home: 0, End: rows.length - 1, ArrowDown: here + 1, ArrowUp: here - 1,
        PageDown: here + pageSize, PageUp: here - pageSize, Enter: here, " ": here}[event.key];
      if (target == null) return;
      event.preventDefault();
      pick(target);
    };
    return (items, current, describe, follow) => {
      rows = items;
      render = describe;
      index = current;
      parent.hidden = !rows.length;
      if (follow || start >= rows.length) start = index < 0 ? 0 : index - index % pageSize;
      show();
    };
  }

  function drawTrail() {
    plot.replaceChildren();
    const points = snapshot.trail;
    if (!points.length) return;
    add(plot, "h3", "North-up trail");
    const gaps = points.filter(p => p.gap).length;
    const last = points.at(-1);
    const [lat, lon] = snapshot.origin || [last.lat, last.lon];
    const rad = Math.PI / 180;
    // Azimuthal equidistant projection keeps the rings meaningful across the date line.
    const xy = points.map(p => {
      const a = lat * rad, b = p.lat * rad, d = (p.lon - lon) * rad;
      const east = Math.cos(b) * Math.sin(d);
      const north = Math.cos(a) * Math.sin(b) - Math.sin(a) * Math.cos(b) * Math.cos(d);
      const dot = Math.sin(a) * Math.sin(b) + Math.cos(a) * Math.cos(b) * Math.cos(d);
      const angle = Math.atan2(east, north);
      const km = 6371.0088 * Math.atan2(Math.hypot(east, north), dot);
      return {x: km * Math.sin(angle), y: -km * Math.cos(angle), km};
    });
    const radius = Math.max(0.1, ...xy.map(p => p.km));
    const scale = 144 / radius;
    const center = snapshot.origin ? "Viewer fix" : "No viewer fix. Centered on last position";
    add(plot, "p", center + " · Rings at " + measure(radius / 2, " km", 2) +
      " and " + measure(radius, " km", 2) + " · Gaps " + gaps, gaps ? "ws-warning" : "ws-secondary");
    function svg(parent, tag, attrs) {
      const item = doc.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const [key, value] of Object.entries(attrs)) item.setAttribute(key, value);
      parent.append(item);
      return item;
    }
    const chart = svg(plot, "svg", {viewBox: "-180 -180 360 360", role: "img",
      "aria-label": "North up. " + center + ". Gaps " + gaps + ". Selected position circled.",
      fill: "none", stroke: "currentColor", "stroke-width": "1.65"});
    svg(chart, "text", {y: -160, "text-anchor": "middle", fill: "currentColor", stroke: "none"}).textContent = "N";
    for (const r of [72, 144]) svg(chart, "circle", {r, class: "ws-secondary"});
    svg(chart, "path", {d: "M-4 0H4 M0 -4V4"});
    const stride = Math.ceil(points.length / 240);
    let path = "";
    points.forEach((point, i) => {
      const x = scale * xy[i].x, y = scale * xy[i].y;
      const chosen = point.time === pointTime;
      if (i % stride && !chosen && !point.gap && !points[i + 1]?.gap && point !== last) return;
      path += (!i || point.gap ? "M" : "L") + x + " " + y;
      if (!i || point.gap || point === last) svg(chart, "circle", {cx: x, cy: y, r: 2, fill: "currentColor"});
      if (chosen) svg(chart, "circle", {cx: x, cy: y, r: 8, class: "av-marker", "data-time": point.time});
    });
    svg(chart, "path", {d: path, class: "av-path"});
    const heading = snapshot.rows.find(row => row.icao === selected).detail.heading;
    if (heading != null) {
      const end = xy.at(-1);
      svg(chart, "path", {d: "M-6 -12L0 -20L6 -12 M0 -20V0",
        transform: "translate(" + end.x * scale + " " + end.y * scale + ") rotate(" + heading + ")"});
    }
    add(plot, "p", "Circle marks selection · Magnetic heading " + measure(heading, "°", 1));
  }

  function describe(row) {
    const d = row.detail;
    const last = snapshot.trail.at(-1);
    add(details, "h3", row.icao + " · " + (row.flight || unknown));
    if (row.stale) add(details, "p", "Stale position. Current range and bearing unavailable.", "ws-warning");
    const facts = add(details, "dl");
    const entries = [
      ["Message age", age(row.age)], ["Position age", row.posAge == null ? unknown : age(row.posAge)],
      ["Range", measure(row.range, " km", 2)], ["Bearing", row.bearing],
      ["Last position", last && last.lat.toFixed(5) + ", " + last.lon.toFixed(5)],
      ["First heard", utc(d.first)], ["Last heard", utc(d.last)], ["Source", d.source],
      ["Messages", d.messages], ["Category", d.category], ["Squawk", d.squawk],
      ["Emergency status", d.emergency],
      [snapshot.trackFile ? "Reported altitude" : "Barometric altitude", measure(d.baro, " ft")],
      ["Geometric altitude", measure(d.geometric, " ft")], ["Ground speed", measure(d.speed, " kt", 1)],
      ["Airspeed", measure(d.airspeed, " kt", 1)], ["Magnetic heading", measure(d.heading, "°", 1)],
      ["Course", measure(d.course, "°", 1)], ["Climb", measure(d.climb, " ft/min")],
      ["Strongest signal", measure(d.strongest, " dBFS", 1)], ["Weakest signal", measure(d.weakest, " dBFS", 1)]
    ];
    for (const [key, value] of entries) {
      const pair = add(facts, "div");
      add(pair, "dt", key);
      add(pair, "dd", value == null || value === "" ? unknown : value, "ws-data");
    }
  }

  function paint(follow) {
    const elapsed = snapshot.live ? (performance.now() - received) / 1000 : 0;
    const rows = snapshot.rows.filter(row => !snapshot.live || row.age + elapsed <= snapshot.expireAfter)
      .map(row => {
        const posAge = row.posAge == null ? null : row.posAge + elapsed;
        const stale = posAge != null && posAge > snapshot.staleAfter;
        return {...row, posAge, age: row.age + elapsed, stale, range: stale ? null : row.range,
          bearing: stale ? null : row.bearing};
      });
    const index = rows.findIndex(row => row.icao === selected);
    const row = rows[index];
    if (selected && !row) {
      status.textContent = selected + " expired or left the list. Select another aircraft.";
      selected = "";
      context.requests[id].selected = "";
    }
    aircraft(rows, index, (item, a) => {
      add(item, "span", a.icao + " · " + (a.flight || unknown));
      add(item, "span", measure(a.range, " km", 2) + " · Heard " + age(a.age));
      add(item, "span", a.posAge == null ? "No position" :
        (a.stale ? "Stale position " : "Position ") + age(a.posAge), a.stale ? "ws-warning" : "");
    }, follow);
    details.replaceChildren();
    plot.replaceChildren();
    lower.hidden = !row?.detail || !snapshot.trail.length;
    if (!row?.detail) {
      add(details, "p", rows.length ? "Select an aircraft for details." :
        "No confirmed aircraft. Refresh or choose a recording.");
      return;
    }
    describe(row);
    if (!snapshot.trail.length) return;
    const history = snapshot.trail.slice().reverse();
    const current = Math.max(0, history.findIndex(p => p.time === pointTime));
    pointTime = history[current].time;
    positions(history, current, (item, p) => {
      add(item, "span", age(snapshot.now + elapsed - p.time));
      add(item, "span", measure(p.altitude, " ft"));
      add(item, "span", measure(p.range, " km", 2));
      if (p.gap) add(item, "span", "Gap before", "ws-warning");
    }, true);
    drawTrail();
  }

  function requestData() {
    return {source: source.value, nearest: order.value === "nearest", selected};
  }

  function show({detail}) {
    if (detail?.kind !== "aircraftView" || detail.source !== source.value ||
        detail.selected !== selected || detail.nearest !== (order.value === "nearest")) return;
    clearInterval(timer);
    snapshot = detail;
    received = performance.now();
    source.options.length = 1;
    for (const entry of detail.sources) {
      add(source, "option", entry.label + " · " + utc(entry.time)).value = entry.key;
    }
    source.value = detail.source;
    status.textContent = detail.state + (detail.live ? " Refresh to read new reports." :
      " · Replay ages at " + utc(detail.now) + ". Range uses the viewer fix when available.");
    counts.textContent = "Checked replies " + detail.checked + " · Rejected " + detail.rejected +
      " · Dropped " + detail.dropped + " · Viewer totals only. Earlier losses unknown." +
      (detail.checked && detail.dropped ? (detail.live ? " Checking the newest replies." :
        " Checking the first replies.") : "");
    columns.hidden = false;
    detach.disabled = false;
    paint(true);
    if (detail.live) timer = setInterval(() => paint(false), 1000);
  }

  async function read() {
    if (life.signal.aborted || refresh.disabled) return;
    const ticket = ++generation;
    clearInterval(timer);
    context.requests[id] = requestData();
    status.textContent = "Reading aircraft…";
    detach.disabled = false;
    const reply = await context.attempt(id, context.requests[id]);
    if (ticket !== generation || life.signal.aborted) return;
    if (reply.state !== "done") reset("Read cancelled or refused. Refresh to try again.");
  }

  function reset(message) {
    ++generation;
    clearInterval(timer);
    selected = "";
    snapshot = pointTime = null;
    aircraft([], -1);
    positions([], -1);
    details.replaceChildren();
    plot.replaceChildren();
    columns.hidden = lower.hidden = true;
    counts.textContent = "";
    status.textContent = message;
    detach.disabled = true;
    source.replaceChildren();
    add(source, "option", "Current session").value = "current";
    context.requests[id] = requestData();
  }

  function update(next) {
    context = next;
    const reason = context.registry.reason(id, context);
    reset(reason || "Refresh to read the shared session and list local recordings. Reception stays unchanged.");
    source.disabled = order.disabled = refresh.disabled = Boolean(reason);
  }

  refresh.onclick = read;
  order.onchange = read;
  source.onchange = () => {
    selected = "";
    pointTime = null;
    columns.hidden = lower.hidden = true;
    read();
  };
  detach.onclick = () => {
    context.emit("cancelConfirmation");
    reset("Viewer detached. Recording is unchanged. Raw retains the last reply.");
    refresh.focus();
  };
  root.closest("#document").addEventListener("result", show, {signal: life.signal});
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      ++generation;
      clearInterval(timer);
      delete context.requests[id];
      root.replaceChildren();
    }
  };
});
