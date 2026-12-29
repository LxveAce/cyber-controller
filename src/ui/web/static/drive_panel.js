(function () {
  "use strict";

  const sources = {
    hostradio: "Host radio", boards: "Connected boards", scanners: "Scanner nodes",
    aircraft: "Aircraft", lora: "LoRa radios"
  };
  const hardware = {
    position: "GPS", hostradio: "Wi-Fi adapters", host_ble: "Host Bluetooth",
    deepscan: "Deep scan", boards: sources.boards, scanners: sources.scanners,
    sdr: "SDR receivers", receiver_owner: "Receiver use", listen: "Audio",
    aircraft: sources.aircraft, lora: sources.lora
  };
  const counters = {
    wifi: "Wi-Fi", ble: "BLE", bt: "Classic BT", aircraft: "Aircraft", mesh: "Mesh",
    alerts: "Alerts", stored: "Stored", pending: "Pending", rows: "Rows",
    placed: "Placed", unplaced: "Unplaced", ignored: "Ignored", dropped: "Dropped"
  };
  const scanNote = "An active scan sends probe requests from this computer or scanner nodes.";
  const uploadServices = { wigle: "WiGLE", wdgwars: "WDG Wars", wardrift: "Wardrift" };
  const uploadStates = {
    pending: "Pending", retry: "Retry needed", auth: "Authentication needed",
    unconfirmed: "Answered without confirming",
    done: "Uploaded", duplicate: "Duplicate", rejected: "Rejected", nothing: "Nothing to upload"
  };

  function statusText(data) {
    const gps = data.position || {};
    const fix = gps.usable ? (gps.satellites == null ? "ready" : gps.satellites + " sat") :
      (gps.reason || gps.state || "unavailable").replaceAll("_", " ");
    let label = "Drive idle";
    if (data.active) {
      const seconds = Math.max(0, Math.floor(Date.now() / 1000 - data.session.started_at));
      const elapsed = [Math.floor(seconds / 3600), Math.floor(seconds / 60) % 60, seconds % 60]
        .map(n => String(n).padStart(2, "0")).join(":");
      label = data.state === "waiting" ? "Waiting for GPS" :
        data.state === "stopping" ? "Saving drive" : "Drive " + elapsed;
    }
    return label + " · GPS " + fix;
  }

  function health(value) {
    if (!value || typeof value !== "object") return "Missing · " + (value || "no status");
    const reason = value.reason || value.error || value.detail || "";
    let state = "Ready";
    if (value.stalled || ["stale", "stalled", "error", "rejected"].includes(value.state)) state = "Stalled";
    else if (value.busy || value.running || value.listening || value.state === "busy") state = "Busy";
    else if (value.ok === false || value.available === false || value.state === "missing") state = "Missing";
    else if (value.state === "off") state = "Off";
    else if (value.adapters_checked === false) state = "Adapters not checked";
    else if (value.jobs) state = value.jobs.length ? "Jobs " + value.jobs.length : "No receiver jobs";
    return [state, reason && reason !== state.toLowerCase() ? reason : ""].filter(Boolean).join(" · ");
  }

  function mount(win) {
    const doc = win.document;
    const byId = id => doc.getElementById(id);
    const session = byId("drive-session-root"), settings = byId("drive-sources-root");
    const files = byId("drive-files-root");
    let tab, reads, track, recording, cursor = 0, recent = [];

    function el(tag, text, cls) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      return node;
    }

    function card(root, title) {
      const box = el("div", null, "field-card");
      box.appendChild(el("h3", title));
      return root.appendChild(box);
    }

    function button(label, run, cls = "btn sm") {
      const node = el("button", label, cls);
      node.type = "button";
      node.addEventListener("click", run);
      return node;
    }

    function field(parent, label, input) {
      const wrap = el("label", label);
      input.className = "field";
      wrap.appendChild(input);
      parent.appendChild(wrap);
      return input;
    }

    function select(parent, label, choices) {
      const node = field(parent, label, el("select"));
      for (const [key, text] of Object.entries(choices)) {
        const option = el("option", text);
        option.value = key;
        node.appendChild(option);
      }
      node.value = Object.keys(choices)[0];
      return node;
    }

    function notice(parent) {
      const node = el("div", "", "drive-notice");
      node.setAttribute("role", "status");
      return parent.appendChild(node);
    }

    async function request(path, options = {}) {
      const res = await win.fetch("/api/drive/" + path, { credentials: "same-origin", ...options });
      const data = await res.json();
      if (!res.ok) throw new Error(data.error || "Drive request failed.");
      return data;
    }

    function change(path, data, method = "POST") {
      return request(path, {
        method, body: JSON.stringify(data),
        headers: { "Content-Type": "application/json", "X-CSRF-Token": win.CSRF_TOKEN }
      });
    }

    function watch(path, update, error, delay, signal = reads.signal) {
      async function poll() {
        try {
          const data = await request(typeof path === "function" ? path() : path, { signal });
          if (signal.aborted) return;
          error.textContent = "";
          update(data);
        } catch (err) {
          if (!signal.aborted) error.textContent = err.message;
        }
        if (delay && !signal.aborted) {
          timer = win.setTimeout(poll, delay);
        }
      }
      let timer;
      signal.addEventListener("abort", () => win.clearTimeout(timer));
      poll();
    }

    async function action(control, message, run) {
      control.disabled = true;
      message.textContent = "";
      try {
        await run();
      } catch (err) {
        message.textContent = err.message;
      } finally {
        control.disabled = false;
      }
    }

    const overview = card(session, "Drive session");
    const status = el("strong"), chosen = el("div", "", "field-note");
    overview.append(status, chosen);
    const warnings = notice(overview), stateError = notice(overview), result = notice(overview);
    const stoppedParts = overview.appendChild(el("div", null, "drive-parts"));
    const setup = el("div"), inputs = el("div", null, "field-row");
    const name = field(setup, "Session name", el("input"));
    name.maxLength = 64;
    name.placeholder = "Optional";
    const options = new Map();
    for (const [key, label] of Object.entries(sources)) {
      const box = el("input"), wrap = el("label");
      box.type = "checkbox";
      wrap.append(box, el("span", label));
      inputs.appendChild(wrap);
      options.set(key, box);
    }
    const boardInputs = el("div", null, "field-row"), boardBoxes = new Map();
    const boardResults = el("div");
    const boards = options.get("boards");
    let canSelectPorts = false;
    boardInputs.hidden = true;
    boards.addEventListener("change", () => {
      boardInputs.hidden = !boards.checked || !canSelectPorts;
      if (!boardInputs.hidden) syncVisibility(true);
    });

    function showPorts(ports) {
      if (!ports) return;
      for (const [port, box] of boardBoxes) {
        if (!ports.includes(port)) {
          box.parentNode.remove();
          boardBoxes.delete(port);
        }
      }
      if (!ports.length) {
        boardInputs.textContent = "No connected boards with a reader.";
        return;
      }
      if (!boardBoxes.size) boardInputs.textContent = "";
      for (const port of ports) {
        if (boardBoxes.has(port)) continue;
        const box = el("input"), label = el("label");
        box.type = "checkbox";
        label.append(box, el("span", port));
        boardInputs.appendChild(label);
        boardBoxes.set(port, box);
      }
    }

    function showBoards(parent, rows, saved = false) {
      for (const row of rows || []) {
        let state = "Started";
        if (!row.started) state = "Start failed";
        else if (row.stale) state = "Silent for " + row.silent_s + " s";
        else if (!saved) state = row.first_at == null ? "Waiting for sightings" :
          "Last sighting " + row.silent_s + " s ago";
        const fields = [row.port, state, "Wi-Fi " + row.wifi, "BLE " + row.ble,
          "First sightings " + row.firsts];
        if (row.bt) fields.push("Classic BT " + row.bt);
        if (row.first_at != null) fields.push("First at " + new Date(row.first_at * 1000).toLocaleString());
        parent.appendChild(el("div", fields.join(" · "), !row.started || row.stale ? "field-warn" : "field-state"));
      }
    }

    const start = button("Start drive", () => action(start, result, async () => {
      const selected = [...options.keys()].filter(key => options.get(key).checked);
      if (!selected.length) throw new Error("Choose at least one source.");
      const body = { name: name.value.trim(), sources: selected };
      if (boards.checked && canSelectPorts) {
        const ports = [...boardBoxes.keys()].filter(port => boardBoxes.get(port).checked);
        if (!ports.length) throw new Error("Choose at least one connected board.");
        body.boards = { ports };
      }
      const path = "preflight?sources=" + selected.join(",") + "&name=" + encodeURIComponent(body.name);
      const { signal } = reads;
      const check = await request(path, { signal });
      if (signal.aborted) return;
      if (!check.ok) throw new Error(check.reason || "Drive checks failed.");
      for (const key of selected) {
        const prefs = check.preferences[key];
        if (!prefs) continue;
        const allowed = key === "hostradio" ?
          ["wifi", "ble", "deep_scan", "deep_scan_plan", "wifi_pause", "min_rssi", "wifi_bands",
            "ble_random", "ble_interval"] : Object.keys(prefs);
        body[key] = Object.fromEntries(allowed.filter(k => k in prefs).map(k => [k, prefs[k]]));
      }
      await change("sessions", body);
      stoppedParts.replaceChildren();
      afterChange();
    }), "btn green");
    setup.append(inputs, boardInputs, el("p", scanNote, "field-note"), start);
    const controls = el("div", null, "field-actions");
    const stop = button("Stop and save", () => finish(true));
    const discard = button("Discard…", () => finish(false));
    controls.append(stop, discard);
    const counts = el("div", null, "drive-counts");
    overview.append(setup, controls, counts, boardResults);
    setup.hidden = controls.hidden = true;

    function afterChange() {
      win.CCFieldStatus?.refresh();
      syncVisibility(true);
    }

    function finish(keep) {
      const id = recording;
      if (!id || stop.disabled || discard.disabled) return;
      if (!keep && !win.confirm("Discard drive " + id + " and permanently remove its local files?")) return;
      const control = keep ? stop : discard;
      action(control, result, async () => {
        const saved = await change("sessions/" + encodeURIComponent(id) + "/stop",
          keep ? { keep } : { keep, confirm_discard: true });
        result.textContent = ["Drive " + saved.id, saved.state,
          ...(saved.warnings || []).map(w => w.text)].join(" · ");
        stoppedParts.replaceChildren();
        showBoards(stoppedParts, saved.boards, true);
        const parts = saved.parts || [];
        const outcome = saved.state === "stopped" ? "Kept" :
          saved.state === "discarded" ? "Discarded" : "Storage uncertain";
        stoppedParts.appendChild(el("strong", outcome + " parts (" + parts.length + ")"));
        if (!parts.length) stoppedParts.appendChild(el("p", "No recorded parts.", "field-note"));
        for (const part of parts) {
          const state = saved.state === "discarded" ? "discarded" : part.state;
          stoppedParts.appendChild(el("div", [part.filename, state,
            part.rows + " rows", part.bytes + " bytes"].join(" · "), "drive-file"));
        }
        afterChange();
      });
    }

    const feed = card(session, "Recent observations");
    const filter = select(feed, "Show", { all: "All", wifi: "Wi-Fi", ble: "Bluetooth" });
    const missed = notice(feed), liveError = notice(feed);
    const table = el("table", null, "field-table"), heading = el("tr"), rows = el("tbody");
    for (const title of ["Band", "Name", "Security", "Channel", "Signal"]) {
      heading.appendChild(el("th", title));
    }
    table.append(heading, rows);
    const empty = el("p", "No observations yet.", "field-note");
    feed.append(table, empty);
    const map = session.appendChild(el("div"));
    feed.hidden = true;
    filter.addEventListener("change", renderList);

    function renderList() {
      rows.replaceChildren();
      for (const item of recent) {
        if (filter.value === "wifi" && item.kind !== "wifi") continue;
        if (filter.value === "ble" && item.kind === "wifi") continue;
        const tr = el("tr");
        const band = item.band ? item.band + " GHz" : item.kind.toUpperCase();
        const signal = item.rssi == null ? "—" : (item.rssi_estimated ? "~" : "") + item.rssi + " dBm";
        for (const text of [band, item.name || item.address, item.auth || "—", item.channel ?? "—"]) {
          tr.appendChild(el("td", text));
        }
        const strength = tr.appendChild(el("td", signal));
        if (item.rssi != null) {
          const bars = el("meter");
          bars.min = -100;
          bars.max = -30;
          bars.value = item.rssi;
          bars.setAttribute("aria-label", "Signal strength");
          strength.appendChild(bars);
        }
        rows.appendChild(tr);
        if (rows.children.length === 30) break;
      }
      table.hidden = !rows.children.length;
      empty.hidden = !table.hidden;
    }

    function showPage(page) {
      if (page.rows.some(item => item.session_id !== recording)) return;
      if (page.next_cursor < cursor) {
        recent = [];
        renderList();
      }
      cursor = page.next_cursor;
      if (page.dropped) missed.textContent = "Live list missed " + page.dropped + " observations.";
      if (!page.rows.length) return;
      const latest = new Map();
      for (const row of [...recent, ...page.rows]) {
        const key = row.kind + "/" + row.address;
        if (!latest.has(key) || latest.get(key).heard_at <= row.heard_at) latest.set(key, row);
      }
      recent = [...latest.values()].sort((a, b) => b.heard_at - a.heard_at || a.seq - b.seq).slice(0, 500);
      renderList();
    }

    let live;
    function endLive() {
      live?.abort();
      track?.destroy();
      track = live = null;
      recording = null;
      recent = [];
      cursor = 0;
      missed.textContent = liveError.textContent = "";
    }

    function showState(data) {
      const current = data.active ? data.session : null;
      status.textContent = statusText(data);
      const refs = current ? current.sources.map(ref => ref.via === "boards" ? ref.id :
        hardware[ref.family] || ref.family.replaceAll("_", " ")) : [];
      chosen.textContent = current ? [current.name || current.id, ...refs].join(" · ") : "";
      const priority = ["storage", "position", "source", "time"];
      warnings.textContent = (data.warnings || []).slice()
        .sort((a, b) => priority.indexOf(a.code) - priority.indexOf(b.code))
        .map(w => w.text).join(" · ");
      setup.hidden = !!current;
      stoppedParts.hidden = !!current;
      controls.hidden = !current || data.state === "stopping";
      feed.hidden = !current;
      counts.replaceChildren();
      boardResults.replaceChildren();
      if (!current) {
        const available = data.can_select_boards || Array.isArray(data.board_ports);
        if (canSelectPorts !== available) boards.checked = false;
        canSelectPorts = available;
        boardInputs.hidden = !boards.checked || !canSelectPorts;
        showPorts(data.board_ports);
      } else showBoards(boardResults, data.boards);
      if (current) {
        for (const [key, label] of Object.entries(counters)) {
          const cell = el("div", label);
          cell.appendChild(el("strong", data.counts[key] ?? "—"));
          counts.appendChild(cell);
        }
      }
      if ((current && current.id) === recording) return;
      endLive();
      renderList();
      if (!current) return;
      recording = current.id;
      live = new AbortController();
      watch(() => "live?cursor=" + cursor + "&limit=500", showPage, liveError, 1000, live.signal);
      track = win.CCGeoMap.mount(map, { session: recording, follow: true });
    }

    const equipment = card(settings, "Hardware");
    equipment.appendChild(el("p", scanNote, "field-note"));
    const hardwareError = notice(equipment);
    const inventory = equipment.appendChild(el("div", null, "drive-hardware"));
    function showHardware(data) {
      inventory.replaceChildren();
      for (const [key, title] of Object.entries(hardware)) {
        const value = data[key], box = el("div"), description = health(value);
        box.append(el("strong", title), el("div", description,
          /^(Missing|Stalled)/.test(description) ? "field-warn" : "field-state"));
        for (const worker of value?.workers || value?.listeners || []) {
          const detail = worker.error || worker.freshness || worker.method;
          box.appendChild(el("div", [worker.label || worker.interface, detail].filter(Boolean).join(" · ")));
        }
        for (const job of value?.jobs || []) {
          box.appendChild(el("div", [job.receiver_id, job.decoder, job.state].join(" · ")));
        }
        if (value?.radio_id) box.appendChild(el("div", value.radio_id));
        inventory.appendChild(box);
      }
    }

    const prefs = card(settings, "Recording preferences");
    const prefError = notice(prefs), saved = notice(prefs);
    const form = prefs.appendChild(el("div"));
    const config = form.appendChild(el("div", null, "field-row"));
    const policy = select(config, "Rows", { representative: "Representative", full: "All" });
    const partSize = field(config, "Rows per part", el("input"));
    partSize.type = "number";
    partSize.min = 1;
    const gps = select(config, "GPS source", { auto: "Automatic", off: "Off", gpsd: "gpsd", nmea: "NMEA" });
    const port = field(config, "NMEA port", el("input"));
    const host = field(config, "gpsd host", el("input"));
    const gpsPort = field(config, "gpsd port", el("input"));
    gpsPort.type = "number";
    gpsPort.min = 1;
    gpsPort.max = 65535;
    const ignore = field(form, "Ignore names or addresses, one per line", el("textarea"));
    ignore.rows = 3;
    const save = button("Save preferences", () => action(save, saved, async () => {
      const drive = {
        row_policy: policy.value, part_rows: Number(partSize.value),
        ignore: ignore.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean)
      };
      const source = gps.value === "nmea" ? "nmea:" + port.value.trim() : gps.value;
      const data = await change("prefs", {
        drive, gps: { source, gpsd_host: host.value.trim(), gpsd_port: Number(gpsPort.value) }
      });
      showPrefs(data);
      saved.textContent = "Preferences saved. Recording changes apply to the next drive.";
    }));
    const effective = el("div", null, "field-note");
    form.append(save, effective);
    form.hidden = true;

    function showPrefs(data) {
      const { drive, gps: position } = data;
      policy.value = drive.row_policy;
      partSize.value = drive.part_rows;
      ignore.value = drive.ignore.join("\n");
      const nmea = position.source.startsWith("nmea:");
      gps.value = nmea ? "nmea" : position.source;
      port.value = nmea ? position.source.slice(5) : "";
      host.value = position.gpsd_host;
      gpsPort.value = position.gpsd_port;
      effective.replaceChildren();
      for (const key of ["hostradio", "scanners", "aircraft", "lora"]) {
        const values = Object.entries(data[key] || {}).map(([name, value]) =>
          name.replaceAll("_", " ") + " " + (Array.isArray(value) ? value.join(", ") : value));
        if (values.length) effective.appendChild(el("p", sources[key] + " · " + values.join(" · ")));
      }
      form.hidden = false;
    }

    const library = card(files, "Session library");
    library.appendChild(el("p", "Saved parts and imported files stay on this computer until you choose a transfer. Deleting a local file does not remove a copy already sent to a service.", "field-note"));
    const libraryError = notice(library);
    const list = library.appendChild(el("div"));
    let offset = 0;
    const paging = library.appendChild(el("div", null, "field-actions"));
    const previous = button("Previous", () => loadFiles(Math.max(0, offset - 20)));
    const next = button("Next", () => loadFiles(offset + 20));
    paging.append(previous, next);

    function fileRow(parent, session, group, file) {
      const name = file.filename || file.name;
      const line = el("div", null, "drive-file");
      const details = [name, file.kind, file.state, (file.rows ?? file.rows_ok) + " rows", file.bytes + " bytes"];
      line.appendChild(el("div", details.filter(Boolean).join(" · ")));
      line.appendChild(el("div", file.privacy === "shareable" ?
        "Shareable format · transfer requires a separate choice" :
        "Local only · not eligible for upload", "field-state"));
      if (file.sha256) line.appendChild(el("code", file.sha256));
      const outcomes = session.outcomes;
      if (outcomes && typeof outcomes === "object" && Object.hasOwn(outcomes, name)) {
        const results = Object.entries(outcomes[name]);
        if (!results.length) line.appendChild(el("div", "No upload recorded", "field-state"));
        for (const [service, result] of results) {
          const { state, detail, ref, time } = result;
          const fields = [uploadServices[service] || service, uploadStates[state] || state, detail,
            ref && (state === "unconfirmed" ? "Job " : "Receipt ") + ref, time && new Date(time * 1000).toLocaleString()];
          line.appendChild(el("div", fields.filter(Boolean).join(" · ")));
        }
      }
      if (["stopped", "incomplete"].includes(session.state) && file.state !== "active") {
        const path = group === "parts" ?
          "sessions/" + encodeURIComponent(session.id) + "/files/parts/" + encodeURIComponent(name) :
          "sessions/" + encodeURIComponent(session.id) + "/files/originals/" + encodeURIComponent(name);
        const tools = line.appendChild(el("div", null, "field-actions"));
        const message = notice(line);
        tools.appendChild(button("Download file", () => {
          win.location.assign("/api/drive/" + path);
        }));
        const remove = button("Delete file…", () => {
          const rows = group === "parts" ?
            " Its rows stay in this drive's records and in every export. Deleting the whole drive removes them." : "";
          if (!win.confirm("Permanently delete local file " + name +
              "? Copies already sent to a service will remain there." + rows)) return;
          action(remove, message, async () => {
            await change(path, { confirm: true }, "DELETE");
            loadFiles(offset);
          });
        });
        tools.appendChild(remove);
      }
      parent.appendChild(line);
    }

    function sessionRow(item) {
      const row = el("details");
      const title = [item.name, item.id, item.state, item.origin, (item.counts.rows ?? 0) + " rows"];
      row.appendChild(el("summary", title.filter(Boolean).join(" · ")));
      for (const file of item.parts) fileRow(row, item, "parts", file);
      for (const file of item.files) fileRow(row, item, "originals", file);
      if (typeof item.outcomes === "string") row.appendChild(el("p", item.outcomes, "field-note"));
      for (const warning of item.warnings) row.appendChild(el("p", warning.text, "field-warn"));
      const finished = ["stopped", "incomplete"].includes(item.state);
      if (!finished && (item.origin === "import" || item.state === "discarded")) return row;
      const path = "sessions/" + encodeURIComponent(item.id);
      const tools = row.appendChild(el("div", null, "field-actions"));
      const message = notice(row);
      const selectedBoards = item.sources?.some(ref => ref.family === "board" && ref.via === "boards");
      if (finished && selectedBoards) {
        const results = row.appendChild(el("div"));
        const view = button("Board results", () => action(view, message, async () => {
          const saved = await request(path, { signal: reads.signal });
          results.replaceChildren();
          if (!saved.boards?.length) throw new Error("Board results unavailable.");
          showBoards(results, saved.boards, true);
        }));
        tools.appendChild(view);
      }
      if (item.origin !== "import") {
        const resume = button("Resume", () => action(resume, message, async () => {
          await change(path + "/resume" + (selectedBoards ? "?boards=1" : ""), {});
          win.CCFieldStatus?.refresh();
          byId("subtab-drive-session").click();
        }));
        tools.appendChild(resume);
        row.appendChild(el("p", scanNote, "field-note"));
      }
      if (!finished) return row;
      const formats = {
        wigle: "WiGLE", summary: "Summary", csv: "CSV", geojson: "GeoJSON",
        kml: "KML", gpx: "GPX", json: "JSON", aircraft: "Aircraft ZIP", mesh: "Mesh ZIP"
      };
      for (const part of item.parts) {
        if (part.kind === "wigle") formats["wigle:" + part.index] = "WiGLE part " + part.index;
      }
      const format = select(tools, "Format", formats);
      tools.appendChild(button("Download", () => {
        const [kind, part] = format.value.split(":");
        const query = "format=" + encodeURIComponent(kind) +
          (part === undefined ? "" : "&part=" + encodeURIComponent(part));
        win.location.assign("/api/drive/" + path + "/export?" + query);
      }));
      const remove = button("Delete…", () => {
        if (!win.confirm("Permanently delete local drive " + item.id + " and its files?")) return;
        action(remove, message, async () => {
          await change(path, { confirm: true }, "DELETE");
          if (tab === "files") loadFiles(list.children.length === 1 ? Math.max(0, offset - 20) : offset);
        });
      });
      tools.appendChild(remove);
      return row;
    }

    function loadFiles(start) {
      previous.disabled = next.disabled = true;
      watch("sessions?cursor=" + start + "&limit=21", page => {
        offset = start;
        list.replaceChildren(...page.rows.slice(0, 20).map(sessionRow));
        if (!page.rows.length) list.appendChild(el("p", "No sessions saved.", "field-note"));
        previous.disabled = !start;
        next.disabled = page.rows.length <= 20;
      }, libraryError);
    }

    function syncVisibility(force = false) {
      const visible = !doc.hidden && byId("view-drive").classList.contains("on");
      const current = visible && ["session", "sources", "files"].find(key =>
        byId("subpanel-drive-" + key).classList.contains("on"));
      if (!force && tab === current) return;
      reads?.abort();
      endLive();
      tab = current;
      if (!tab) return;
      reads = new AbortController();
      if (tab === "session") {
        controls.hidden = setup.hidden = feed.hidden = true;
        watch(() => boards.checked && canSelectPorts ? "state?boards=1" : "state", showState, stateError, 2000);
      } else if (tab === "sources") {
        watch("hardware", showHardware, hardwareError, 2000);
        watch("prefs", showPrefs, prefError);
      } else {
        loadFiles(0);
      }
    }

    doc.addEventListener("visibilitychange", () => syncVisibility());
    syncVisibility();
    return { syncVisibility, statusText };
  }

  if (typeof module === "object" && module.exports) module.exports = { mount, statusText };
  else window.CCDrive = mount(window);
})();
