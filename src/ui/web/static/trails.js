(function () {
  "use strict";

  const card = document.getElementById("drive-trails");
  const local = document.getElementById("plot-local");
  const loaded = document.getElementById("plot-loaded");
  const saved = document.getElementById("trail-saved");
  const sessions = document.getElementById("trail-session");
  const name = document.getElementById("trail-name");
  const status = document.getElementById("trail-result");
  const save = document.getElementById("trail-save");
  const trails = "/api/maps/trails";
  let points = [];

  if (local) setupPreview();
  if (document.getElementById("flock-log-path")) setupFlockLog();
  if (!card) return;

  function action(button, progress, run) {
    button.addEventListener("click", async () => {
      if (card.disabled || button.disabled) return;
      card.disabled = true;
      status.textContent = progress;
      try {
        await run();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        card.disabled = false;
      }
    });
  }

  async function request(url, draft) {
    let response, data;
    const saving = url === trails && draft;
    try {
      response = await fetch(url, draft ? {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN },
        body: JSON.stringify(draft)
      } : { credentials: "same-origin" });
      data = await response.json();
    } catch {
      throw new Error(saving ? "Could not confirm the save. Check the saved trails before trying again." :
        "Could not read the result. Refresh the workspace and try again.");
    }
    if (response.ok && data.ok !== false) return data;
    if (response.status === 409 && saving && !draft.replace && typeof data.exists === "string" && data.exists) {
      if (!window.confirm('Replace the saved trail "' + data.exists + '" with the loaded points?')) {
        throw new Error("Kept " + data.exists + " unchanged. Choose another name to save a copy.");
      }
      return request(trails, { ...draft, replace: data.exists });
    }
    throw new Error(data.error || data.message || "Could not complete the map request.");
  }

  function choices(select, button, rows, empty) {
    select.replaceChildren();
    for (const row of rows) {
      const option = document.createElement("option");
      option.value = row.name ?? row.id;
      option.textContent = row.name ?? row.id + " · " + row.state;
      select.appendChild(option);
    }
    if (!rows.length) {
      const option = document.createElement("option");
      option.textContent = empty;
      select.appendChild(option);
    }
    select.disabled = button.disabled = !rows.length;
  }

  async function listTrails() {
    const data = await request(trails);
    choices(saved, document.getElementById("trail-open"), data.trails, "No saved trails");
  }

  action(document.getElementById("trail-refresh"), "Listing trails and sessions…", async () => {
    await listTrails();
    const rows = [];
    let cursor = 0;
    while (true) {
      const page = await request("/api/geo/layers?cursor=" + cursor);
      rows.push(...page.sessions);
      if (!page.more || page.next_cursor <= cursor) break;
      cursor = page.next_cursor;
    }
    choices(sessions, document.getElementById("trail-load"), rows, "No sessions");
    status.textContent = "Lists updated.";
  });

  function pointCount(count) {
    return count + (count === 1 ? " point" : " points");
  }

  function setupFlockLog() {
    const get = id => document.getElementById("flock-log-" + id);
    const path = get("path"), open = get("open"), message = get("status");
    const review = get("review"), heat = get("heat"), dots = get("points"), rows = get("rows");
    const previous = get("previous"), next = get("next"), retry = get("retry");
    const width = 960, height = 400, cell = 40, pageSize = 25;
    const map = window.CCMapOutline;
    const outline = map.create({
      group: get("outline"), status: get("map-status"), width, height,
      load: signal => map.boundedLoad(fetch, "/api/maps/world-outline", {}, 8 * 1024 * 1024, signal),
      onState(state) { retry.hidden = state !== "error" && state !== "unavailable"; }
    });
    let entries = [], start = 0, revision = 0;

    function seenTime(value) {
      if (!/^\d{4}-\d\d-\d\d[ T]\d\d:\d\d:\d\d(?:\.\d{1,9})?Z?$/.test(value)) return "";
      const iso = value.replace(" ", "T").replace(/Z$/, "");
      const time = Date.parse(iso + "Z");
      if (!Number.isFinite(time) || !new Date(time).toISOString().startsWith(iso.slice(0, 19))) return "";
      return iso.replace("T", " ");
    }

    function localEntries({ columns, rows }) {
      const result = [];
      for (const row of rows) {
        const read = key => row[columns.indexOf(key)];
        if (read("source") !== "Local file (unverified)") continue;
        const lat = Number(read("lat")), lon = Number(read("lon"));
        if (!(Math.abs(lat) <= 90 && Math.abs(lon) <= 180)) continue;
        const first = seenTime(read("first_seen")), last = seenTime(read("last_seen"));
        const gps = /^([01]\d|2[0-3])([0-5]\d)([0-5]\d(?:\.\d{1,9})?)$/.exec(read("utc"));
        const utc = gps ? gps.slice(1).join(":") : "";
        if (first || last || utc) result.push({ lat, lon, first, last, utc });
      }
      return result;
    }

    function showPage(offset) {
      start = offset;
      rows.replaceChildren();
      const end = Math.min(start + pageSize, entries.length);
      for (const { first, last, utc, lat, lon } of entries.slice(start, end)) {
        const tr = document.createElement("tr");
        for (const value of [first, last, utc, lat, lon]) {
          const td = document.createElement("td");
          td.textContent = value === "" ? "Unavailable" : value;
          tr.appendChild(td);
        }
        rows.appendChild(tr);
      }
      get("range").textContent = "Rows " + (start + 1) + " to " + end + " of " + entries.length;
      previous.disabled = start === 0;
      next.disabled = end === entries.length;
    }

    function drawLog() {
      const lats = entries.map(p => p.lat), lons = entries.map(p => p.lon);
      const s = Math.min(...lats), n = Math.max(...lats), w = Math.min(...lons), e = Math.max(...lons);
      const degreesPerPixel = Math.max((n - s) / height, (e - w) / width, 0.00001) * 1.1;
      const halfHeight = height * degreesPerPixel / 2, halfWidth = width * degreesPerPixel / 2;
      const lat = (s + n) / 2, lon = (w + e) / 2;
      const bounds = [Math.max(-90, lat - halfHeight), Math.max(-180, lon - halfWidth),
                      Math.min(90, lat + halfHeight), Math.min(180, lon + halfWidth)];
      outline.area(bounds);
      get("extent").textContent = "Latitude " + bounds[0].toFixed(5) + " to " + bounds[2].toFixed(5) +
        " · Longitude " + bounds[1].toFixed(5) + " to " + bounds[3].toFixed(5);
      const cells = new Map();
      const svg = tag => document.createElementNS("http://www.w3.org/2000/svg", tag);
      for (const entry of entries) {
        const [x, y] = map.project(entry.lat, entry.lon, bounds, width, height);
        const col = Math.min(Math.floor(x / cell), width / cell - 1);
        const row = Math.min(Math.floor(y / cell), height / cell - 1);
        const key = row * (width / cell) + col;
        if (!cells.has(key)) cells.set(key, { col, row, count: 0 });
        cells.get(key).count++;
        const dot = svg("circle");
        dot.setAttribute("cx", x);
        dot.setAttribute("cy", y);
        dot.setAttribute("r", 3);
        dot.setAttribute("fill", "#fff");
        const title = svg("title");
        title.textContent = (entry.first || entry.last || entry.utc) + " UTC";
        dot.appendChild(title);
        dots.appendChild(dot);
      }
      const peak = Math.max(...Array.from(cells.values(), c => c.count));
      for (const { col, row, count } of cells.values()) {
        const square = svg("rect");
        square.setAttribute("x", col * cell);
        square.setAttribute("y", row * cell);
        square.setAttribute("width", cell);
        square.setAttribute("height", cell);
        square.setAttribute("fill", "#ffb454");
        square.setAttribute("opacity", 0.2 + 0.65 * count / peak);
        const title = svg("title");
        title.textContent = count + (count === 1 ? " row" : " rows");
        square.appendChild(title);
        heat.appendChild(square);
      }
    }

    function resetLog() {
      revision++;
      entries = [];
      open.disabled = false;
      review.hidden = true;
      rows.replaceChildren();
      dots.replaceChildren();
      heat.replaceChildren();
      get("range").textContent = get("extent").textContent = "";
      message.textContent = "";
    }

    previous.addEventListener("click", () => showPage(start - pageSize));
    next.addEventListener("click", () => showPage(start + pageSize));
    retry.addEventListener("click", outline.retry);
    path.addEventListener("input", resetLog);
    get("clear").addEventListener("click", () => {
      path.value = "";
      resetLog();
    });
    open.addEventListener("click", async () => {
      if (open.disabled) return;
      resetLog();
      const file = path.value, version = revision;
      if (!file.trim()) {
        message.textContent = "Enter the full path of a local Flock GeoJSON log.";
        path.focus();
        return;
      }
      open.disabled = true;
      message.textContent = "Reading local log…";
      try {
        const data = await request("/api/maps/camera-file", { action: "review", path: file });
        if (version !== revision || path.value !== file) return;
        entries = localEntries(data);
        const skipped = data.rows.length - entries.length + (data.rejected || 0);
        message.textContent = entries.length ? pointCount(entries.length) + " from this log (unverified)." :
          "No timestamped local GPS rows to show.";
        if (skipped) message.textContent += " Skipped " + skipped +
          (skipped === 1 ? " community, invalid or untimed entry." : " community, invalid or untimed entries.");
        if (!entries.length) return;
        showPage(0);
        drawLog();
        review.hidden = false;
      } catch (error) {
        if (version === revision) message.textContent = error.message;
      } finally {
        if (version === revision) open.disabled = false;
      }
    });
  }

  function setupPreview() {
    const path = document.getElementById("plot-path");
    const select = document.getElementById("plot-saved");
    const open = document.getElementById("plot-open");
    const controls = document.getElementById("plot-controls");
    const layer = document.getElementById("plot-layer");
    const result = document.getElementById("plot-result");
    const sources = document.getElementById("plot-sources");
    let survey, track, revision = 0;

    function render() {
      window.CCGeoMap.preview({
        points: survey && layer.value !== "gps" ? survey.points : [],
        tracks: track && layer.value !== "wifi" ? [track] : []
      });
    }

    function showAll() {
      controls.hidden = false;
      sources.textContent = [survey?.name, track?.session].filter(Boolean).join(" · ");
      layer.value = "";
      layer.disabled = !survey || !track;
      render();
    }

    function plotTrail(label, pairs) {
      if (!pairs.length) throw new Error("This trail has no points.");
      track = { session: label, total: pairs.length, points: pairs.map(([lat, lon]) => ({ lat, lon })) };
      showAll();
    }

    async function readLocal(url, draft, apply) {
      if (local.disabled) return;
      const version = ++revision;
      local.disabled = true;
      result.textContent = "Reading local data…";
      try {
        const data = await request(url, draft);
        if (version !== revision) return;
        result.textContent = "";
        apply(data);
      } catch (error) {
        if (version === revision) result.textContent = error.message;
      } finally {
        if (version === revision) local.disabled = false;
      }
    }

    document.getElementById("plot-browse").addEventListener("click", () => {
      window.ccbridge.pick("wardrive", selected => {
        if (selected) path.value = selected;
      });
    });
    document.getElementById("plot-file").addEventListener("click", () => {
      const file = path.value;
      if (!file.trim()) {
        result.textContent = "Enter the full path of a log on this computer.";
        path.focus();
        return;
      }
      readLocal("/api/maps/import-file", { path: file }, data => {
        if (path.value !== file) return;
        if (!data.points.length) throw new Error("This survey has no mappable points.");
        survey = {
          name: file.split(/[\\/]/).pop(),
          points: data.points.map(([lat, lon, label]) => ({
            lat, lon, kind: "wifi", label: label.slice(0, 64), count: 1
          }))
        };
        const rejected = data.rejected || 0;
        result.textContent = pointCount(survey.points.length) + " · " + rejected +
          (rejected === 1 ? " rejected row." : " rejected rows.");
        showAll();
      });
    });
    document.getElementById("plot-refresh").addEventListener("click", () => {
      readLocal(trails, null, data => {
        choices(select, open, data.trails, "No saved trails");
        result.textContent = data.trails.length ? "Select a trail to plot." : "No saved trails.";
      });
    });
    open.addEventListener("click", () => {
      const id = select.value;
      readLocal(trails + "/" + encodeURIComponent(id), null, data => {
        if (select.value === id) plotTrail(data.name, data.points);
      });
    });
    loaded.addEventListener("click", () => {
      result.textContent = "";
      plotTrail(document.getElementById("trail-summary").textContent, points);
    });
    layer.addEventListener("change", render);
    document.getElementById("plot-clear").addEventListener("click", () => {
      revision++;
      local.disabled = false;
      controls.hidden = true;
      survey = track = null;
      path.value = result.textContent = sources.textContent = "";
      window.CCGeoMap.preview(null);
    });
  }

  function showTrail(label, pairs, fileName, total) {
    const coordinates = pairs.map(pair => pair.join(", ")).join("\n");
    const count = total > pairs.length ?
      "Sampled track. This snapshot contains " + pairs.length + " of " + total + " GPS fixes." :
      pointCount(pairs.length) + ".";
    points = pairs;
    document.getElementById("trail-points").textContent = coordinates;
    document.getElementById("trail-preview").hidden = false;
    document.getElementById("trail-summary").textContent = label + " · " + count;
    name.value = fileName;
    name.disabled = save.disabled = false;
    if (loaded) loaded.disabled = !pairs.length;
    status.textContent = loaded ? "Trail loaded. You can plot it in Map under Layers." : "Trail loaded.";
  }

  action(document.getElementById("trail-load"), "Reading the GPS track…", async () => {
    const id = sessions.value;
    if (!id) throw new Error("Choose a drive session.");
    const data = await request("/api/geo/tracks?session=" + encodeURIComponent(id));
    const track = data.tracks.find(row => row.session === id);
    if (!track?.points.length) throw new Error("This session has no GPS track.");
    showTrail("Map snapshot from " + id, track.points.map(p => [p.lat, p.lon]), "", track.total);
  });

  action(document.getElementById("trail-open"), "Opening trail…", async () => {
    const data = await request(trails + "/" + encodeURIComponent(saved.value));
    showTrail("Past trail · " + data.name, data.points, data.name);
  });

  action(save, "Saving trail…", async () => {
    if (!name.value.trim()) throw new Error("Give the trail a name.");
    const result = await request(trails, { name: name.value, points });
    const message = "Saved " + result.name + " · " + pointCount(result.count) + ".";
    status.textContent = message;
    try {
      await listTrails();
      saved.value = result.name;
    } catch (error) {
      status.textContent = message + " " + error.message;
    }
  });
})();
