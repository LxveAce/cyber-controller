(function () {
  "use strict";

  const categories = {
    A1: "Light", A2: "Small", A3: "Large", A4: "Large with strong wake",
    A5: "Heavy", A6: "High performance", A7: "Helicopter",
    B1: "Glider", B2: "Balloon or airship", B3: "Parachutist", B4: "Ultralight",
    B6: "Drone", B7: "Spacecraft", C1: "Emergency vehicle", C2: "Service vehicle",
    C3: "Obstacle", C4: "Obstacle", C5: "Obstacle",
  };
  const codes = { 7500: "Hijack", 7600: "Radio failure", 7700: "Emergency" };
  const unknown = "Unknown";

  function labelled(value, labels) {
    if (!value) return unknown;
    return Object.hasOwn(labels, value) ? value + " · " + labels[value] : value;
  }

  function unit(value, suffix, digits = 0) {
    return value == null ? unknown : value.toFixed(digits) + " " + suffix;
  }

  function distance(km) {
    return unit(km, "km", km < 10 ? 1 : 0);
  }

  function age(stamp) {
    if (stamp == null) return unknown;
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - stamp));
    if (seconds < 60) return seconds + " s ago";
    if (seconds < 3600) return Math.floor(seconds / 60) + " min ago";
    return Math.floor(seconds / 3600) + " h ago";
  }

  function heading(degrees) {
    if (degrees == null) return unknown;
    const compass = ["N", "NE", "E", "SE", "S", "SW", "W", "NW"];
    return Math.round(degrees) % 360 + "° " + compass[Math.round(degrees / 45) % 8];
  }

  function telemetry(a, positions) {
    const track = a.gs_kt === 0 ? null : a.track_deg;
    const position = a.position_valid ? a.lat.toFixed(5) + ", " + a.lon.toFixed(5) : unknown;
    return [
      ["ICAO", a.icao], ["Callsign", a.callsign || unknown], ["Source", a.source || unknown],
      ["Squawk", labelled(a.squawk, codes)], ["Category", labelled(a.category, categories)],
      ["Barometric altitude", unit(a.alt_baro_ft, "ft")],
      ["GNSS altitude", unit(a.alt_geom_ft, "ft")],
      ["Ground speed", unit(a.gs_kt, "kt")],
      ["Airspeed", unit(a.airspeed_kt, "kt")],
      track == null ? ["Magnetic heading", heading(a.mag_heading_deg)] : ["Track", heading(track)],
      ["Vertical rate", a.vert_rate_fpm === 0 ? "Level" : unit(a.vert_rate_fpm, "ft/min")],
      ["Position", position], ["Position age", age(a.pos_time)],
      ["Distance", distance(a.distance_km)], ["Bearing", a.bearing || unknown],
      ["Messages", a.messages ?? unknown], ["First heard", age(a.first_seen)],
      ["Last heard", age(a.last_seen)], ["Peak signal", unit(a.rssi_strongest, "dBFS", 1)],
      ["Weakest signal", unit(a.rssi_weakest, "dBFS", 1)],
      ["Total positions", a.placements ?? unknown], ["Retained positions", positions],
    ];
  }

  function drawRoute(root, points, receiver) {
    if (!points.length) {
      root.textContent = "No positions received for this aircraft.";
      return;
    }
    const doc = root.ownerDocument;
    const svg = doc.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 320 320");
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", "North-up route. Breaks indicate gaps in reception.");
    function shape(tag, cls) {
      const node = doc.createElementNS("http://www.w3.org/2000/svg", tag);
      node.setAttribute("class", cls);
      svg.append(node);
      return node;
    }

    function circle(cls, [cx, cy], radius) {
      const node = shape("circle", cls);
      node.setAttribute("cx", cx);
      node.setAttribute("cy", cy);
      node.setAttribute("r", radius);
    }

    function line(cls, [x1, y1], [x2, y2]) {
      const node = shape("line", cls);
      node.setAttribute("x1", x1);
      node.setAttribute("y1", y1);
      node.setAttribute("x2", x2);
      node.setAttribute("y2", y2);
    }

    function label(y, text) {
      const node = shape("text", "air-north");
      node.setAttribute("x", 160);
      node.setAttribute("y", y);
      node.textContent = text;
    }

    const wrap = degrees => ((degrees + 540) % 360) - 180;
    const first = points[0].lon;
    const mean = read => points.reduce((sum, p) => sum + read(p), 0) / points.length;
    const lat = receiver ? receiver.lat : mean(p => p.lat);
    const lon = receiver ? receiver.lon : first + mean(p => wrap(p.lon - first));
    const east = 111.32 * Math.cos(lat * Math.PI / 180);
    const offsets = points.map(p => [wrap(p.lon - lon) * east, (lat - p.lat) * 110.57]);
    const extent = Math.max(...offsets.map(([x, y]) => Math.hypot(x, y)));
    const radius = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find(r => r >= extent) || 1000;
    const xy = offsets.map(pair => pair.map(v => 160 + v * 136 / radius));

    for (const r of [68, 136]) circle("air-ring", [160, 160], r);
    label(17, "N");
    label(314, radius + " km");
    if (receiver) {
      line("air-fix", [153, 160], [167, 160]);
      line("air-fix", [160, 153], [160, 167]);
    }
    let gaps = 0;
    xy.forEach((point, i) => {
      if (i && !points[i].gap_before) {
        line("air-leg", xy[i - 1], point);
      } else if (i) {
        gaps++;
        circle("air-end", point, 2);
        circle("air-end", xy[i - 1], 2);
      }
    });
    circle("air-start", xy[0], 4);
    const end = xy.at(-1);
    const last = points.at(-1);
    if (last.track_deg != null && last.gs_kt !== 0) {
      const [cx, cy] = end;
      const angle = last.track_deg * Math.PI / 180;
      line("air-leg", end, [cx + 14 * Math.sin(angle), cy - 14 * Math.cos(angle)]);
    }
    circle("air-end", end, 5);
    const note = doc.createElement("p");
    note.className = "field-note";
    note.textContent = (receiver ? "Green cross marks the receiver." :
      "No receiver fix. Centered on the track.") + " Gold dot marks the latest point. " +
      (gaps === 1 ? "1 reception gap." : gaps + " reception gaps.") +
      (extent > radius ? " Some points are beyond 1,000 km." : "");
    root.replaceChildren(svg, note);
  }

  function mount(root, deps) {
    const doc = root.ownerDocument;
    const base = "/api/aircraft/";
    const planes = new Map();
    let selected, route, state, timer, controller;
    let cursor = 0, dropped = 0, listPage = 0, pointPage = 0, filePage = 0;
    let latest = false, busy = false, follow = true;

    function el(tag, text, cls) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      return node;
    }

    function button(label, action) {
      const node = el("button", label, "btn");
      node.type = "button";
      node.addEventListener("click", action);
      return node;
    }

    function table(headers, rows) {
      const grid = el("table", null, "field-table");
      const head = el("thead"), tr = el("tr"), body = el("tbody");
      for (const name of headers) tr.append(el("th", name));
      head.append(tr);
      for (const row of rows) {
        const line = el("tr");
        for (const value of row) {
          const cell = el("td");
          if (value && value.tagName) cell.append(value);
          else cell.textContent = value;
          line.append(cell);
        }
        body.append(line);
      }
      grid.append(head, body);
      return grid;
    }

    function pager(change) {
      const bar = el("div", null, "field-actions");
      const prev = button("Previous", () => change(-1));
      const next = button("Next", () => change(1));
      const info = el("span", "", "field-state");
      prev.disabled = next.disabled = true;
      bar.append(prev, info, next);
      return { bar, show(page, total, size) {
        prev.disabled = page === 0;
        next.disabled = (page + 1) * size >= total;
        info.textContent = total ? (page * size + 1) + "–" + Math.min((page + 1) * size, total) +
          " of " + total : "0";
      } };
    }

    const controls = el("section", null, "field-card");
    const status = el("p", "Checking aircraft feed…", "field-note");
    const recording = el("p", "", "field-state");
    const notice = el("p", "", "field-warn");
    notice.setAttribute("role", "status");
    const actions = el("div", null, "field-actions");
    const source = el("select");
    source.setAttribute("aria-label", "Aircraft source");
    for (const [id, label] of Object.entries({
      "": "Configured source", auto: "Automatic", external: "Local feed", file: "Local file",
      http: "Local HTTP", readsb: "readsb", dump1090: "dump1090", rtl_adsb: "rtl_adsb",
    })) {
      const option = el("option", label);
      option.value = id;
      source.append(option);
    }
    const viewer = button("Start viewer", () => {
      if (state.viewer) mutate("viewer/stop", {});
      else mutate("viewer", { source: state.drive ? "auto" : source.value || null });
    });
    const capture = button("Start capture", () => {
      mutate("capture", { on: !state.capture.active });
    });
    viewer.disabled = capture.disabled = true;
    const library = el("section", null, "field-card");
    library.hidden = true;
    const files = button("Captures", () => {
      library.hidden = !library.hidden;
      files.setAttribute("aria-expanded", String(!library.hidden));
      if (!library.hidden) loadFiles();
    });
    files.setAttribute("aria-expanded", "false");
    actions.append(source, viewer, capture, files);
    controls.append(el("h3", "Aircraft"), status, actions, recording, notice);

    const layout = el("div", null, "air-grid");
    const list = el("section", null, "field-card");
    const sort = button("Nearest first", () => {
      latest = !latest;
      sort.textContent = latest ? "Latest first" : "Nearest first";
      follow = true;
      listPage = 0;
      showList();
    });
    const counts = el("span", "", "field-state");
    const listBar = el("div", null, "field-row");
    listBar.append(el("h3", "Live aircraft"), sort, counts);
    const rows = el("div");
    const pages = pager(delta => { follow = false; listPage += delta; showList(); });
    list.append(listBar, rows, pages.bar);
    const detail = el("section", null, "field-card");
    const values = el("dl", null, "air-values");
    const title = el("h3", "Select an aircraft to see details.");
    const track = el("section", null, "field-card");
    const diagram = el("div"), points = el("div");
    const pointNav = pager(delta => { pointPage += delta; showPoints(); });
    const toggle = button("Show route", () => {
      track.hidden = !track.hidden;
      toggle.textContent = track.hidden ? "Show route" : "Hide route";
      toggle.setAttribute("aria-expanded", String(!track.hidden));
      if (!track.hidden) showRoute();
    });
    toggle.hidden = track.hidden = true;
    detail.append(title, values, toggle);
    layout.append(list, detail);
    const recent = el("div");
    recent.append(el("h4", "Sampled positions · newest first"), points, pointNav.bar);
    const plot = el("div", null, "air-grid");
    plot.append(diagram, recent);
    const routeTitle = el("h3", "North-up route");
    track.append(routeTitle, plot);
    const groups = el("div");
    const fileNav = pager(delta => { filePage += delta; loadFiles(); });
    library.append(el("h3", "Local captures"), el("p",
      "These files stay on this computer. Drive exports are separate.", "field-note"),
      groups, fileNav.bar);
    root.replaceChildren(controls, library, layout, track);

    function showList() {
      const sorted = [...planes.values()].sort((a, b) =>
        (!latest && (a.distance_km ?? Infinity) - (b.distance_km ?? Infinity)) ||
        b.last_seen - a.last_seen || a.icao.localeCompare(b.icao));
      const index = sorted.findIndex(a => a.icao === selected);
      if (index >= 0 && follow) listPage = Math.floor(index / 7);
      listPage = Math.max(0, Math.min(listPage, Math.ceil(sorted.length / 7) - 1));
      counts.textContent = dropped ? dropped + " retired" : "";
      const visible = sorted.slice(listPage * 7, listPage * 7 + 7);
      const data = visible.map(a => {
        const pick = button(a.icao, () => {
          selected = a.icao;
          follow = true;
          pointPage = 0;
          title.textContent = selected;
          values.replaceChildren();
          toggle.hidden = track.hidden = true;
          toggle.textContent = "Show route";
          toggle.setAttribute("aria-expanded", "false");
          showList();
          poll();
        });
        pick.setAttribute("aria-pressed", String(selected === a.icao));
        return [pick, a.callsign || unknown, distance(a.distance_km), age(a.last_seen)];
      });
      const focus = rows.contains?.(doc.activeElement) ? doc.activeElement.textContent : null;
      rows.replaceChildren(data.length ?
        table(["ICAO", "Callsign", "Range", "Heard"], data) : el("p", "No aircraft heard yet."));
      if (focus) data.find(([pick]) => pick.textContent === focus)?.[0].focus();
      pages.show(listPage, sorted.length, 7);
    }

    function showPoints() {
      const all = route.rows;
      pointPage = Math.max(0, Math.min(pointPage, Math.ceil(all.length / 8) - 1));
      const end = all.length - pointPage * 8;
      const page = all.slice(Math.max(0, end - 8), end).reverse();
      points.replaceChildren(table(["Age", "Altitude", "Range"], page.map(p => [
        age(p.time_utc), unit(p.alt_ft, "ft"), distance(p.distance_km),
      ])));
      pointNav.show(pointPage, all.length, 8);
    }

    function showRoute() {
      routeTitle.textContent = selected + " · North-up route";
      drawRoute(diagram, route.rows, route.receiver);
      showPoints();
    }

    function showState(next) {
      if (state?.capture.active && !next.capture.active && !library.hidden) loadFiles();
      state = next;
      const c = state.capture;
      status.textContent = [state.detail, state.source, state.shared ? "Shared with drive" :
        state.drive ? "Drive feed" : ""].filter(Boolean).join(" · ");
      recording.textContent = c.active ?
        [c.name, c.points + " points", c.frames + " frames", c.bytes + " bytes"].join(" · ") :
        c.reason || "Closing the viewer finishes an active capture.";
      recording.classList.toggle("field-warn", !c.active && !!c.reason);
      viewer.textContent = state.viewer ? "Close viewer" :
        state.drive ? "Join drive" : "Start viewer";
      capture.textContent = c.active ? "Finish capture" : "Start capture";
      source.disabled = busy || state.viewer || state.drive;
      viewer.disabled = busy;
      capture.disabled = busy || !state.viewer;
    }

    async function request(path, options) {
      const response = await deps.fetch(base + path, options);
      const data = await response.json();
      if (!response.ok || data.ok === false) {
        const error = new Error(data.reason || data.message || "Aircraft request failed.");
        error.status = response.status;
        throw error;
      }
      return data;
    }

    let fileRequest = 0;
    async function loadFiles() {
      const id = ++fileRequest;
      try {
        const data = await request("captures?cursor=" + filePage * 7 + "&limit=7");
        if (id !== fileRequest) return;
        if (filePage && !data.rows.length) {
          filePage = Math.max(0, Math.ceil(data.total / 7) - 1);
          return loadFiles();
        }
        const entries = data.rows.map(group => {
          const path = "captures/" + encodeURIComponent(group.stem);
          const links = el("div", null, "field-row");
          const kinds = group.types.includes("track") ? [...group.types, "geojson"] : group.types;
          for (const kind of kinds) {
            const label = { track: "Track CSV", avr: "Frames AVR", geojson: "GeoJSON" }[kind];
            links.append(button(label, () => {
              deps.location.assign(base + path + "/" + encodeURIComponent(kind));
            }));
          }
          links.append(button("Delete", () => {
            if (!busy && deps.confirm("Delete all local files for " + group.stem + "?")) {
              mutate(path, { confirm: true }, "DELETE");
            }
          }));
          return [group.stem, group.bytes, links];
        });
        groups.replaceChildren(entries.length ? table(["Capture", "Bytes", "Files"], entries) :
          el("p", "No saved captures."));
        fileNav.show(filePage, data.total, 7);
      } catch (error) {
        if (id === fileRequest) groups.textContent = error.message;
      }
    }

    async function mutate(path, body, method = "POST") {
      if (busy) return;
      busy = true;
      pause();
      if (state) showState(state);
      notice.textContent = path === "viewer/stop" ? "Releasing the viewer…" : "";
      try {
        await request(path, { method, body: JSON.stringify(body), headers: {
          "X-CSRF-Token": deps.csrf(), "Content-Type": "application/json",
        } });
        notice.textContent = "";
      } catch (error) {
        notice.textContent = error.message;
      } finally {
        busy = false;
        if (method === "DELETE") loadFiles();
        if (deps.visible()) poll();
      }
    }

    async function refreshDetail(signal) {
      if (!selected) return;
      try {
        const [a, path] = await Promise.all([
          request(selected, { signal }), request(selected + "/route", { signal }),
        ]);
        if (signal.aborted) return;
        route = path;
        title.textContent = a.callsign || a.icao;
        values.replaceChildren();
        for (const [label, value] of telemetry(a, route.positions)) {
          const pair = el("div");
          pair.append(el("dt", label), el("dd", value));
          values.append(pair);
        }
        toggle.hidden = false;
        if (!track.hidden) showRoute();
      } catch (error) {
        if (signal.aborted) return;
        if (error.status !== 404) throw error;
        title.textContent = selected + " is no longer in the live list.";
        selected = null;
        values.replaceChildren();
        toggle.hidden = track.hidden = true;
      }
    }

    function pause() {
      deps.clearTimeout(timer);
      controller?.abort();
    }

    async function poll(full = true) {
      pause();
      if (!deps.visible()) return;
      controller = new AbortController();
      const signal = controller.signal;
      try {
        const [next, changes] = await Promise.all([
          full ? request("state", { signal }) : null,
          request("list?cursor=" + (full ? 0 : cursor) + "&limit=500", { signal }),
          refreshDetail(signal),
        ]);
        if (signal.aborted) return;
        if (next) showState(next);
        if (!full && (changes.dropped !== dropped || changes.next_cursor < cursor)) return poll();
        if (full) planes.clear();
        for (const plane of changes.rows) planes.set(plane.icao, plane);
        cursor = changes.next_cursor;
        dropped = changes.dropped;
        showList();
      } catch (error) {
        if (signal.aborted) return;
        status.textContent = "Could not refresh aircraft. " + error.message;
        full = false;
      }
      if (!signal.aborted) timer = deps.setTimeout(() => poll(!full), 1000);
    }

    root.addEventListener("keydown", event => {
      if (event.altKey || event.ctrlKey || event.metaKey || event.repeat ||
          event.target.tagName === "SELECT") return;
      const key = event.key.toLowerCase();
      if (key === "l") files.click();
      if (key === "s") capture.click();
      if (key === "r" && !toggle.hidden && track.hidden) toggle.click();
    });

    return { syncVisibility() {
      if (!library.hidden && deps.visible()) loadFiles();
      return poll();
    } };
  }

  if (typeof module !== "undefined" && module.exports) {
    module.exports = { mount, drawRoute };
  } else {
    const root = document.getElementById("aircraft-root");
    if (!root) return;
    window.CCAircraft = mount(root, {
      fetch: window.fetch.bind(window), csrf: () => window.CSRF_TOKEN || "",
      visible: () => !document.hidden && root.getClientRects().length > 0,
      setTimeout: window.setTimeout.bind(window), clearTimeout: window.clearTimeout.bind(window),
      confirm: message => window.confirm(message), location: window.location,
    });
    document.addEventListener("visibilitychange", window.CCAircraft.syncVisibility);
    window.CCAircraft.syncVisibility();
  }
})();
