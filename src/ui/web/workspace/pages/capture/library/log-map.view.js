"use strict";

CCPanel.view("log-map", (host, api) => {
  const doc = host.ownerDocument;
  const win = doc.defaultView;
  const svg = tag => doc.createElementNS("http://www.w3.org/2000/svg", tag);
  const map = svg("svg");
  map.setAttribute("viewBox", "0 0 720 320");
  map.setAttribute("width", "100%");
  map.setAttribute("role", "img");
  map.setAttribute("aria-label", "Saved locations on a Natural Earth outline");
  const layer = svg("g");
  const coast = svg("g");
  coast.id = "saved-log-coast";
  const repeat = svg("use");
  repeat.setAttribute("href", "#" + coast.id);
  repeat.setAttribute("x", "720");
  layer.append(coast, repeat);
  const line = svg("path");
  line.setAttribute("fill", "none");
  line.setAttribute("stroke", "var(--valid)");
  line.setAttribute("stroke-width", "2");
  line.setAttribute("stroke-linejoin", "round");
  const dots = svg("path");
  dots.setAttribute("stroke", "var(--valid)");
  dots.setAttribute("stroke-linecap", "round");
  const background = svg("rect");
  background.setAttribute("width", "100%");
  background.setAttribute("height", "100%");
  background.setAttribute("fill", "var(--chrome)");
  map.append(background, layer, dots);
  const scale = api.el("button", {type: "button", textContent: "World"});
  const status = api.el("p", {role: "status"});
  const retry = api.el("button", {type: "button", textContent: "Retry", hidden: true});
  const list = api.el("details");
  const title = api.el("summary");
  const previous = api.el("button", {type: "button", textContent: "Previous points"});
  const next = api.el("button", {type: "button", textContent: "Next points"});
  const range = api.el("span", {role: "status"});
  const table = api.el("table", {"aria-label": "Saved coordinates"});
  const head = table.createTHead().insertRow();
  for (const textContent of ["Point", "Latitude", "Longitude"]) {
    head.append(api.el("th", {scope: "col", textContent}));
  }
  const rows = table.createTBody();
  list.append(title, previous, range, next, table);
  const credit = api.el("small", {textContent: "Natural Earth · public domain · Countries and coastlines only"});
  host.append(map, scale, status, retry, credit, list);
  const stop = new AbortController();
  let batches, renderer, page, world, sequence = 0;

  function show(index) {
    page = index;
    previous.disabled = !page;
    next.disabled = page + 1 === batches.length;
    range.textContent = " " + (page + 1) + " of " + batches.length + " ";
    rows.replaceChildren();
    if (!list.open) return;
    for (const point of batches[page]) {
      const row = rows.insertRow();
      for (const value of [point.id, point.lat, point.lon]) row.insertCell().textContent = value;
    }
  }
  previous.onclick = () => show(page - 1);
  next.onclick = () => show(page + 1);
  list.ontoggle = () => show(page);

  scale.onclick = () => {
    world = !world;
    draw(++sequence);
  };
  async function draw(ticket) {
    scale.hidden = true;
    retry.hidden = true;
    try {
      if (!win.CCMapOutline) {
        await new Promise((resolve, reject) => {
          const script = api.el("script", {src: "/static/map_outline.js"});
          script.onload = resolve;
          script.onerror = reject;
          doc.head.append(script);
        });
      }
      if (stop.signal.aborted || ticket !== sequence) return;
      const outline = win.CCMapOutline;
      renderer ??= outline.create({
        group: coast, width: 720, height: 320, status, stroke: "var(--secondary)",
        load: signal => outline.boundedLoad(win.fetch.bind(win), "/api/maps/world-outline", {},
          8 * 1024 * 1024, AbortSignal.any([signal, stop.signal])),
        onState(state) {
          retry.hidden = !["error", "unavailable"].includes(state);
          if (state === "ready" && layer.hasAttribute("transform")) {
            for (const path of coast.children) path.setAttribute("vector-effect", "non-scaling-stroke");
          }
        }
      });
      const points = batches.flat();
      const lat = points.map(point => point.lat), lon = points.map(point => point.lon);
      const south = Math.min(...lat), north = Math.max(...lat);
      const shifted = lon.map(value => value < 0 ? value + 360 : value);
      const wrap = !world && Math.max(...shifted) - Math.min(...shifted) < Math.max(...lon) - Math.min(...lon);
      const span = wrap ? shifted : lon;
      const west = Math.min(...span), east = Math.max(...span);
      const y = Math.max(1, (north - south) * 0.6, (east - west) * 0.6 * 320 / 720);
      const x = y * 720 / 320;
      const midY = (north + south) / 2, midX = (east + west) / 2;
      const left = wrap ? 0 : -180;
      const bounds = world ? outline.WORLD : [Math.max(-90, midY - y), Math.max(left, midX - x),
        Math.min(90, midY + y), Math.min(left + 360, midX + x)];
      scale.hidden = false;
      scale.textContent = world ? "Fit points" : "World";
      // CCMapOutline accepts one longitude interval. At the date line, show
      // adjacent copies of that same outline and project into the joined strip.
      if (wrap) {
        const zoom = 360 / (bounds[3] - bounds[1]);
        layer.setAttribute("transform", "scale(" + zoom + " 1) translate(" + (-2 * (bounds[1] + 180)) + " 0)");
        renderer.area([bounds[0], -180, bounds[2], 180]);
      } else {
        layer.removeAttribute("transform");
        renderer.area(bounds);
      }
      dots.setAttribute("stroke-width", points.length > 500 ? "1.8" : "6");
      const route = [];
      dots.setAttribute("d", points.map(({lat, segment}, i) => {
        const [x, y] = outline.project(lat, span[i], bounds, 720, 320);
        const pair = x.toFixed(2) + " " + y.toFixed(2);
        if (segment != null) {
          const join = points[i - 1]?.segment === segment && Math.abs(span[i] - span[i - 1]) <= 180;
          route.push((join ? "L" : "M") + pair);
        }
        return "M" + pair + "h0";
      }).join(""));
      line.setAttribute("d", route.join(""));
      if (route.length) map.insertBefore(line, dots);
      else line.remove();
    } catch {
      if (!stop.signal.aborted && ticket === sequence) {
        status.textContent = "Drawing unavailable. Use the table.";
        retry.hidden = false;
      }
    }
  }
  retry.onclick = () => draw(++sequence);
  return {
    update(value) {
      world = false;
      batches = value.batches;
      host.hidden = !batches.length;
      sequence++;
      if (!batches.length) return;
      title.textContent = "Coordinates (" + batches.flat().length + ")";
      show(0);
      draw(sequence);
    },
    destroy() { stop.abort(); }
  };
});
