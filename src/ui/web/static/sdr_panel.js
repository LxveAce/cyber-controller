(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  const doc = root.document;
  root.CCSdr = factory().mount(doc, {
    fetch: (url, options) => root.fetch(url, options),
    csrf: () => root.CSRF_TOKEN,
    download: url => root.open(url, "_blank", "noopener"),
    confirm: message => root.confirm(message),
    setTimeout: (fn, ms) => root.setTimeout(fn, ms),
    clearTimeout: id => root.clearTimeout(id),
    visible: name => !doc.hidden && doc.getElementById("view-radio")?.classList.contains("on") &&
      doc.getElementById("subpanel-radio-" + name)?.classList.contains("on"),
  });
  doc.addEventListener("visibilitychange", root.CCSdr.syncVisibility);
  root.CCSdr.syncVisibility();
})(globalThis, function () {
  "use strict";

  const base = "/api/sdr/";
  const mhz = hz => (hz / 1e6).toFixed(3) + " MHz";
  const reading = bin => mhz(bin.freq_hz) + " · " + bin.power_db.toFixed(1) + " dB";
  const jobPath = id => "jobs/" + encodeURIComponent(id);

  function mount(doc, env) {
    function el(tag, text, cls) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (cls) node.className = cls;
      return node;
    }
    function group(cls, ...children) {
      const box = el("div", null, cls);
      box.append(...children);
      return box;
    }
    function field(title, input) {
      const label = el("label", title);
      input.className = "field";
      label.append(input);
      return label;
    }
    function button(text, click, disabled = false) {
      const btn = el("button", text, "btn sm");
      btn.type = "button";
      btn.disabled = disabled;
      btn.addEventListener("click", click);
      return btn;
    }
    function choices(select, rows, placeholder) {
      const prior = select.value;
      const list = placeholder ? [["", placeholder], ...rows] : rows;
      if (select.children.length === list.length && list.every(([value, text, busy], index) => {
        const item = select.children[index];
        return item.value === value && item.textContent === text && item.disabled === !!busy;
      })) return;
      select.replaceChildren(...list.map(([value, text, disabled]) => {
        const opt = el("option", text);
        opt.value = value;
        opt.disabled = !!disabled;
        return opt;
      }));
      select.value = list.some(([v, , busy]) => v === prior && !busy) ? prior : list[0]?.[0] || "";
    }
    function table(headers, rows) {
      const result = el("table", null, "field-table");
      for (const [i, cells] of [headers, ...rows].entries()) {
        const tr = el("tr");
        for (const value of cells) {
          const cell = el(i ? "td" : "th");
          if (value?.tagName) cell.append(value);
          else cell.textContent = value ?? "—";
          tr.append(cell);
        }
        result.append(tr);
      }
      return result;
    }
    async function request(path, body, method = "POST") {
      const response = await env.fetch(base + path, body === undefined ? {} : {
        method, headers: { "Content-Type": "application/json", "X-CSRF-Token": env.csrf() },
        body: JSON.stringify(body),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || "Radio request failed.");
      return data;
    }

    let active, timer, generation = 0;
    let receivers, state = { operations: [], owners: {} };
    const tabs = ["receivers", "decoders", "spectrum"].map(name => {
      const root = doc.getElementById("sdr-" + name + "-root");
      const status = el("div", null, "field-note");
      const note = el("div", null, "field-note");
      note.setAttribute("role", "status");
      const refresh = button(name === "decoders" ? "Refresh" : "Find receivers", () => refreshTab(true));
      root?.classList.add("sdr-panel");
      root?.replaceChildren(group("field-row", refresh, status), note);
      return { name, root, status, note };
    });
    const [sticks, decoders, spectrum] = tabs;

    async function act(tab, progress, run) {
      tab.note.textContent = progress;
      try {
        const reply = await run();
        tab.note.textContent = reply?.run_only ? "This change lasts until the app closes." :
          reply?.detail || "";
      } catch (error) {
        tab.note.textContent = error.message;
      }
      if (active === tab) refreshTab(false);
    }
    function stop(tab, id, receiver) {
      return button("Stop", () => {
        if (tab === spectrum && receiver === source.value) endWaterfall("Stopped.");
        act(tab, "Stopping…", () => request(jobPath(id) + "/stop", {}));
      });
    }

    const inventory = group("sdr-inventory"), programs = el("div");
    sticks.root?.append(inventory, group("field-card", el("h3", "Receiver programs"), programs));
    function renderPrograms(data) {
      const rows = data.rows.map(p => {
        const cells = [p.name, p.status || (p.available ? p.version || "Ready" : "Missing")];
        if (data.local) {
          const input = el("input");
          input.placeholder = "Full local path";
          const save = path => act(sticks, "Checking program…", async () => {
            const saved = await request("programs", { name: p.name, path });
            renderPrograms(await request("programs"));
            return saved;
          });
          cells.push(group("sdr-path", el("div", p.path || "Automatic", "field-state"),
            group("field-row", field(p.name + " path", input),
              button("Save", () => { if (input.value.trim()) save(input.value.trim()); }),
              button("Clear", () => save(""), !p.path))));
        }
        return cells;
      });
      programs.replaceChildren(table(data.local ? ["Program", "Next start", "Location"] : ["Program", "Next start"], rows));
    }
    function receiverCard(r) {
      const op = state.operations.find(o => o.receiver_id === r.id);
      const title = group("field-row", el("h3", r.product || r.kind),
        el("span", op?.kind || (r.owner ? "In use · " + r.owner : "Idle"), "field-state"));
      const info = [r.label, r.id, r.index != null ? "Index " + r.index : "", r.serial, r.tuner];
      const card = group("field-card", title, el("div", info.filter(Boolean).join(" · "), "field-note"));
      const actions = group("field-actions");
      const path = "receivers/" + encodeURIComponent(r.id) + "/";
      function command(label, endpoint, body = {}) {
        return button(label, () => act(sticks, label + "…", async () => {
          const result = await request(path + endpoint, body);
          if (active === sticks) {
            const list = await request("receivers");
            if (active === sticks) receivers = list.rows;
          }
          return result;
        }), !state.local || !!r.owner);
      }
      if (r.last_check) {
        const loss = r.last_check.sample_loss;
        card.append(el("div", r.last_check.detail + (loss == null ? "" : " · Sample loss " + loss),
          r.last_check.ok ? "" : "field-warn"));
      }
      actions.append(command(r.kind === "rtlsdr" ? "Check samples" : "Check receiver", "check"));
      if (r.kind === "rtlsdr") {
        const pending = r.ppm_pending;
        card.append(el("div", "Applied " + r.ppm_applied + " ppm · Pending " +
          (pending == null ? "none" : pending + " ppm")));
        if (r.measurement) card.append(el("div", r.measurement.detail, "field-note"));
        actions.append(command("Measure clock", "calibrate"));
        if (pending != null) actions.append(command("Apply " + pending + " ppm", "correction", { ppm: pending }));
        if (r.ppm_applied) actions.append(command("Reset to 0 ppm", "correction", { ppm: 0 }));
      }
      if (op) actions.append(stop(sticks, op.id));
      card.append(actions);
      return card;
    }

    const device = el("select"), decoder = el("select"), frequency = el("input"), gain = el("input");
    frequency.type = gain.type = "number";
    gain.placeholder = "Auto";
    gain.step = "any";
    const jobs = el("div"), records = el("div");
    let selected = "", cursor = 0, recent = [];
    function selectJob(id) {
      selected = id;
      cursor = 0;
      recent = [];
      records.replaceChildren();
    }
    const start = button("Start decoder", () => act(decoders, "Starting…", async () => {
      const options = { frequency_hz: Number(frequency.value), gain_db: gain.value ? Number(gain.value) : "auto" };
      const job = await request("jobs", { decoder: decoder.value, receiver_id: device.value, options });
      selectJob(job.id);
    }));
    decoders.root?.append(group("field-card", group("field-row", field("Receiver", device),
      field("Decoder", decoder), field("Frequency (Hz)", frequency), field("Gain (dB)", gain), start)),
      group("field-card", el("h3", "Decoder jobs"), jobs), records);
    function jobRow(job) {
      const live = ["starting", "running", "stopping"].includes(job.state);
      const actions = group("field-row", button("Records", () => {
        selectJob(job.id);
        refreshTab(false);
      }, selected === job.id));
      if (live) actions.append(stop(decoders, job.id));
      for (const format of ["csv", "jsonl"]) {
        actions.append(button(format.toUpperCase(), () => env.download(base + jobPath(job.id) + "/export?format=" + format)));
      }
      const finished = job.state === "ended" || job.state === "failed";
      if (state.can_delete && finished && state.owners[job.receiver_id] !== job.id) {
        actions.append(button("Delete", () => {
          if (!env.confirm("Delete " + job.decoder + " job " + job.id + " and its saved records?")) return;
          act(decoders, "Deleting…", () => request(jobPath(job.id), {}, "DELETE"));
        }));
      }
      return [job.program || job.decoder, job.receiver_id, new Date(job.started_at * 1000).toLocaleString(),
        [job.state, job.end_words].filter(Boolean).join(" · "), job.records, job.dropped, actions];
    }
    async function showJobs(token) {
      const page = await request("jobs");
      if (token !== generation) return;
      if (!page.rows.some(job => job.id === selected)) selectJob(page.rows[0]?.id || "");
      jobs.replaceChildren(page.rows.length ? table(
        ["Decoder", "Receiver", "Started", "State", "Records", "Dropped", "Actions"], page.rows.map(jobRow))
        : el("p", "No decoder jobs yet."));
      if (!selected) return;
      const data = await request(jobPath(selected) + "/records?cursor=" + cursor + "&limit=100");
      if (token !== generation) return;
      cursor = data.next_cursor;
      recent = data.rows.slice().reverse().concat(recent).slice(0, 100);
      records.replaceChildren(group("field-card", el("h3", "Records · " + selected),
        recent.length ? table(["Seq", "Time", "Frequency", "Model", "ID", "RSSI (dB)", "SNR (dB)", "Fields"],
          recent.map(r => [r.seq, new Date(r.time_utc * 1000).toLocaleTimeString(),
            r.frequency_hz == null ? null : mhz(r.frequency_hz), r.model, r.device_id, r.rssi_db,
            r.snr_db, JSON.stringify(r.fields)])) : el("p", "No records yet.")));
    }

    const source = el("select"), band = el("select"), chart = el("div"), sweepActions = group("field-actions");
    const waterfall = group("sdr-waterfall"), heatmap = group("sdr-heatmap");
    const progress = el("div", "", "field-note"), detail = el("div", "", "field-note");
    const placement = el("span", "", "field-note");
    const limit = 24;
    const levels = [-90, -75, -60, -45, -30, -15];
    const level = db => "sdr-level-" + levels.filter(min => db >= min).length;
    const svg = tag => doc.createElementNS("http://www.w3.org/2000/svg", tag);
    let bands = [], selection, live, spot, sweeping = false;
    const spots = new Map();
    for (const row of "ABCDE") {
      for (let col = 1; col <= 5; col++) {
        const name = row + col;
        const cell = button("", () => {
          spot = spot === name ? null : name;
          showSpots();
        });
        heatmap.append(cell);
        spots.set(name, { cell });
      }
    }
    function showSpots() {
      for (const [name, { cell, peak }] of spots) {
        cell.className = "sdr-spot" + (peak ? " " + level(peak.power_db) : "");
        cell.setAttribute("aria-pressed", String(name === spot));
        cell.replaceChildren(el("span", name), el("span", peak ? peak.power_db.toFixed(1) : "—"));
      }
      const sample = spots.get(spot);
      placement.textContent = spot ? "Heatmap spot " + spot : "Choose a spot below to map readings.";
      detail.textContent = !spot ? "No spot selected." : spot + " · " +
        (sample.peak ? sample.time + " · " + reading(sample.peak) : "No reading yet.");
    }
    showSpots();
    const sweep = button("Check spectrum", () => measure());
    const toggle = button("Start waterfall", () => {
      if (live) {
        endWaterfall(sweeping ? "Stopped. The current sweep may take up to 8 seconds to finish." : "Stopped.");
        return;
      }
      if (active !== spectrum || !env.visible("spectrum")) return;
      waterfall.replaceChildren();
      live = { selection, count: 0 };
      measure(live);
    });
    const stops = group("field-row");
    sweepActions.append(sweep, toggle, placement, stops);
    updateControls();
    function endWaterfall(message) {
      if (!live) return;
      live = null;
      progress.textContent = message;
      updateControls();
    }
    async function measure(run) {
      if (sweeping || !selection || !state.local || active !== spectrum || !env.visible("spectrum")) return;
      const target = run?.selection || selection, place = spot;
      sweeping = true;
      updateControls();
      spectrum.note.textContent = run ? "" : "Measuring for up to 8 seconds…";
      if (run) progress.textContent = "Measuring sweep " + (run.count + 1) + " of " + limit + "…";
      else chart.replaceChildren();
      try {
        const result = await request("spectrum", target);
        if (selection !== target || (run && run !== live)) return;
        if (!run) {
          spectrum.note.textContent = "";
          renderSpectrum(result);
        }
        const peak = result.peaks[0];
        if (result.state !== "ended" || !result.rows.length || !peak) {
          endWaterfall(result.empty_reason || "Incomplete sweep. Waterfall stopped.");
          return;
        }
        const time = new Date(result.rows[0][0] * 1000).toLocaleTimeString();
        if (place) {
          Object.assign(spots.get(place), { peak, time });
          showSpots();
        }
        if (run) {
          addLine(result, time, peak);
          run.count++;
          progress.textContent = run.count + " of " + limit + " sweeps complete.";
          if (run.count === limit) endWaterfall(progress.textContent);
        }
      } catch (error) {
        if (selection !== target || (run && run !== live)) return;
        if (run) endWaterfall(error.message);
        else spectrum.note.textContent = error.message;
      } finally {
        sweeping = false;
        updateControls();
      }
    }
    function addLine(result, time, peak) {
      const plot = svg("svg");
      plot.setAttribute("viewBox", "0 0 800 16");
      plot.setAttribute("preserveAspectRatio", "none");
      plot.setAttribute("role", "img");
      plot.setAttribute("aria-label", "Spectrum at " + time + " · Peak " + reading(peak));
      const scale = 800 / (result.stop_hz - result.start_hz);
      for (const [, bins] of result.rows) {
        for (const bin of bins) {
          const bar = svg("rect"), title = svg("title");
          title.textContent = reading(bin);
          bar.setAttribute("x", (bin.freq_hz - result.start_hz - bin.width_hz / 2) * scale);
          bar.setAttribute("width", bin.width_hz * scale);
          bar.setAttribute("height", 16);
          bar.setAttribute("class", level(bin.power_db));
          bar.append(title);
          plot.append(bar);
        }
      }
      const line = group("sdr-line", el("time", time), plot, el("span", reading(peak)));
      waterfall.replaceChildren(line, ...waterfall.children);
    }
    const range = el("div", "", "field-note");
    progress.setAttribute("role", "status");
    const saved = el("select"), libraryNote = el("div", "", "field-note"), comparison = el("div");
    libraryNote.setAttribute("role", "status");
    const pageSize = 50;
    let offset = 0;
    const newer = button("Newer", () => listSaved(Math.max(0, offset - pageSize)), true);
    const older = button("Older", () => listSaved(offset + pageSize), true);
    const holder = el("div");
    const browse = button("Saved sweeps", () => {
      const show = !holder.children.length;
      browse.setAttribute("aria-expanded", String(show));
      holder.replaceChildren(...(show ? [library] : []));
      if (show) listSaved(0);
    });
    browse.setAttribute("aria-expanded", "false");
    const slots = ["A", "B"].map(name => {
      const note = el("div", "", "field-note");
      note.setAttribute("role", "status");
      const slot = { note, plot: el("div") };
      slot.open = button("Open " + name, async () => {
        slot.open.disabled = true;
        note.textContent = "Opening " + name + "…";
        try {
          const result = await request("spectrum/" + encodeURIComponent(saved.value));
          renderSpectrum(result, slot.plot, name + " · " + savedTime(result.rows[0]?.[0]) + " · ");
          slot.peak = result.peaks[0];
          note.textContent = "";
          compareSaved();
        } catch (error) {
          note.textContent = "Could not open " + name + ". " + error.message;
        } finally {
          slot.open.disabled = false;
        }
      });
      return slot;
    });
    const picker = group("field-row", field("Time and receiver", saved), ...slots.map(s => s.open));
    const library = group("field-card", group("field-row", el("h3", "Saved sweeps"),
      button("Reload list", () => listSaved(0)), newer, older), libraryNote, picker,
      ...slots.map(s => s.note), comparison, ...slots.map(s => s.plot));
    picker.hidden = true;
    function savedTime(seconds) {
      return seconds == null ? "Time unknown" : new Date(seconds * 1000).toLocaleString();
    }
    async function listSaved(cursor) {
      if (browse.disabled) return;
      browse.disabled = true;
      libraryNote.textContent = "Loading saved sweeps…";
      try {
        const page = await request("spectrum?cursor=" + cursor + "&limit=" + pageSize);
        choices(saved, page.rows.map(r => [r.id, [savedTime(r.time_utc), r.receiver_id,
          mhz(r.start_hz) + " to " + mhz(r.stop_hz), r.state, r.id].join(" · ")]));
        offset = cursor;
        newer.disabled = !offset;
        older.disabled = !page.has_more;
        picker.hidden = !page.rows.length;
        libraryNote.textContent = (picker.hidden ? "No saved sweeps on this page." :
          "Open two sweeps to compare their strongest bins. Power is relative to each receiver.") +
          (page.dropped ? " Unreadable entries skipped: " + page.dropped + "." : "");
      } catch (error) {
        libraryNote.textContent = error.message;
      } finally {
        browse.disabled = false;
      }
    }
    function compareSaved() {
      const [a, b] = slots.map(s => s.peak);
      comparison.replaceChildren();
      if (!a || !b) return;
      comparison.append(table(["Strongest bin", "A", "B", "B minus A"], [
        ["Frequency (Hz)", a.freq_hz, b.freq_hz, b.freq_hz - a.freq_hz],
        ["Relative power (dB)", a.power_db.toFixed(1), b.power_db.toFixed(1),
          (b.power_db - a.power_db).toFixed(1)],
      ]));
    }
    spectrum.root?.append(group("field-row", browse), holder);
    spectrum.root?.append(group("field-card", el("h3", "Receive-only sweep"),
      group("field-row", field("Receiver", source), field("Band", band)), sweepActions,
      el("div", "Take a snapshot, then start the waterfall to compare it with live readings. " +
        "The waterfall saves up to " + limit + " sweeps locally and stops when you leave this tab.", "field-note"),
      el("div", "Relative power in dB for the waterfall and heatmap. Peaks do not identify transmitters.", "field-note"),
      group("sdr-scale", el("span", "<" + levels[0], "sdr-level-0"),
        ...levels.map(min => el("span", min + "+", level(min))))), chart,
      group("field-card", el("h3", "Live waterfall"), range, progress, waterfall),
      group("field-card", el("h3", "Local signal heatmap"),
        el("p", "Use the grid as a floor plan. Each sweep updates the selected spot with its peak in dB. " +
          "Select the spot again to pause mapping. Changing receiver or band resets the grid.", "field-note"),
        heatmap, detail));
    function renderSpectrum(result, target = chart, prefix = "") {
      const bins = result.rows.flatMap(row => row[1]);
      const box = group("field-card", el("h3", prefix + result.receiver_id + " · " + mhz(result.start_hz) +
        " to " + mhz(result.stop_hz)));
      target.replaceChildren(box);
      if (!bins.length) {
        box.append(el("p", result.empty_reason || "No measurement. Check the receiver, permissions and power.", "field-warn"));
        return;
      }
      if (result.state !== "ended") box.append(el("p", "Incomplete sweep.", "field-warn"));
      const plot = svg("svg");
      plot.setAttribute("viewBox", "0 0 800 180");
      plot.setAttribute("role", "img");
      plot.setAttribute("aria-label", "Relative power in dB by frequency, increasing from left to right");
      const scale = 800 / (result.stop_hz - result.start_hz);
      const powers = bins.map(b => b.power_db);
      const floor = Math.min(...powers) - 1, span = Math.max(...powers) - floor;
      for (const bin of bins) {
        const bar = svg("rect"), title = svg("title");
        title.textContent = reading(bin);
        const height = 178 * (bin.power_db - floor) / span;
        bar.setAttribute("x", (bin.freq_hz - result.start_hz - bin.width_hz / 2) * scale);
        bar.setAttribute("width", Math.max(1, bin.width_hz * scale - 1));
        bar.setAttribute("y", 180 - height);
        bar.setAttribute("height", height);
        bar.append(title);
        plot.append(bar);
      }
      box.append(plot, el("h4", "Strongest bins"), group("sdr-peaks",
        ...result.peaks.map(b => el("span", reading(b)))));
    }

    function selectSpectrum() {
      const preset = bands.find(b => b.key === band.value);
      const next = source.value && preset ? {
        receiver_id: source.value, start_hz: preset.low_hz, stop_hz: preset.high_hz,
        bin_hz: Math.max(25000, Math.ceil((preset.high_hz - preset.low_hz) / 200)), seconds: 8,
      } : null;
      if (JSON.stringify(next) === JSON.stringify(selection)) return;
      if (selection) spot = null;
      selection = next;
      endWaterfall("");
      chart.replaceChildren();
      waterfall.replaceChildren();
      for (const sample of spots.values()) sample.peak = null;
      showSpots();
      spectrum.note.textContent = "";
      progress.textContent = "No sweeps yet.";
      range.textContent = next ? mhz(next.start_hz) + " to " + mhz(next.stop_hz) +
        " from left to right · Newest first · Peak at right" : "Choose a receiver and band.";
    }
    function receiverBusy() {
      const id = source.value;
      return Object.hasOwn(state.owners, id) ? state.owners[id] : receivers?.find(r => r.id === id)?.owner;
    }
    function updateControls() {
      start.disabled = !state.local || !state.available || !device.value || !decoder.value;
      const unavailable = sweeping || !state.local || !selection || !!receiverBusy();
      sweep.disabled = unavailable || !!live;
      toggle.disabled = unavailable && !live;
      toggle.textContent = live ? "Stop waterfall" : "Start waterfall";
    }
    let lastInventory;
    function renderState() {
      const rows = (receivers || []).map(r => ({ ...r, owner: Object.hasOwn(state.owners, r.id) ? state.owners[r.id] : r.owner }));
      active.status.textContent = (!state.local ? "Start at this computer only · " : "") +
        (rows.length ? "Receivers " + rows.length + " · Active decoders " + state.active :
          receivers ? "No receivers detected." : "Saved sweeps work without a receiver.");
      if (active === sticks) {
        const key = JSON.stringify([rows, state.operations, state.local]);
        if (key !== lastInventory) inventory.replaceChildren(...rows.map(receiverCard));
        lastInventory = key;
      } else {
        const select = active === decoders ? device : source;
        choices(select, rows.filter(r => r.kind === "rtlsdr" || (select === source && r.kind === "hackrf"))
          .map(r => [r.id, r.label + (r.owner ? " · Busy" : ""),
            !!r.owner && !(select === source && source.value === r.id)]), "Choose a receiver");
        if (active === spectrum) {
          selectSpectrum();
          stops.replaceChildren(...state.operations.filter(o => o.kind === "spectrum")
            .map(o => group("field-row", el("span", o.receiver_id), stop(spectrum, o.id, o.receiver_id))));
          if (!state.local) endWaterfall("Waterfall stopped. Receiver controls are local only.");
        }
        updateControls();
      }
    }
    for (const input of [source, band]) input.addEventListener("change", selectSpectrum);
    for (const input of [device, source, band, decoder]) input.addEventListener("change", updateControls);
    async function refreshTab(full, pollState = true, discover = true) {
      env.clearTimeout(timer);
      const token = ++generation;
      const tab = active;
      if (!tab) return;
      let retrySetup = full;
      try {
        if (full) {
          tab.status.textContent = discover ? "Checking receivers…" : "Loading bands…";
          const [list, config] = await Promise.all([discover ? request("receivers") : { rows: receivers },
            request(tab === sticks ? "programs" : tab === decoders ? "decoders" : "bands")]);
          if (token !== generation) return;
          receivers = list.rows;
          if (tab === sticks) renderPrograms(config);
          if (tab === decoders) {
            choices(decoder, config.rows.map(d => [d.name, d.name]));
            if (!frequency.value) frequency.value = config.rows[0]?.options.frequency_hz.default || "";
          }
          if (tab === spectrum) {
            bands = config.rows.filter(b => b.high_hz > b.low_hz && b.high_hz - b.low_hz <= 40e6);
            choices(band, bands.map(b => [b.key, b.title]));
          }
          retrySetup = false;
        }
        if (pollState) {
          const run = !sweeping && live;
          const current = await request("state");
          if (token !== generation) return;
          state = current;
          renderState();
          if (tab === spectrum && run && run === live && !sweeping) {
            if (receiverBusy()) endWaterfall("Waterfall stopped. Receiver busy.");
            else measure(run);
          }
        }
        if (tab === decoders) await showJobs(token);
      } catch (error) {
        if (token === generation) {
          tab.status.textContent = error.message;
          if (tab === spectrum) endWaterfall("Waterfall stopped. Could not refresh receiver state.");
        }
      } finally {
        if (token === generation) timer = env.setTimeout(
          () => refreshTab(retrySetup, retrySetup || tab !== decoders || !pollState, discover), tab === decoders ? 1000 : 2000);
      }
    }
    function syncVisibility() {
      const next = tabs.find(tab => tab.root && env.visible(tab.name));
      if (active === next) return;
      if (active === spectrum) endWaterfall("Stopped when this tab was hidden.");
      active = next;
      if (active === sticks && spectrum.root && !receivers) {
        env.clearTimeout(timer);
        generation++;
        sticks.status.textContent = "Choose Spectrum to open saved sweeps without a receiver.";
        return;
      }
      return refreshTab(true, true, active !== spectrum);
    }
    return { syncVisibility };
  }

  return { mount };
});
