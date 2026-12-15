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
    let receivers = [], state = { operations: [], owners: {} };
    const tabs = ["receivers", "decoders", "spectrum"].map(name => {
      const root = doc.getElementById("sdr-" + name + "-root");
      const status = el("div", null, "field-note");
      const note = el("div", null, "field-note");
      note.setAttribute("role", "status");
      const refresh = button("Refresh", () => refreshTab(true));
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
    function stop(tab, id) {
      return button("Stop", () => act(tab, "Stopping…", () => request(jobPath(id) + "/stop", {})));
    }

    const inventory = group("sdr-inventory"), programs = el("div");
    sticks.root?.append(inventory, group("field-card", el("h3", "Receiver programs"), programs));
    function renderPrograms(data) {
      const rows = data.rows.map(p => {
        const cells = [p.name, p.available ? p.version || "Ready" : "Missing"];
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
      programs.replaceChildren(table(data.local ? ["Program", "Version", "Location"] : ["Program", "Version"], rows));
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
    let bands = [];
    let sweeping = false;
    const sweep = button("Check spectrum", () => act(spectrum, "Measuring for up to 8 seconds…", async () => {
      const preset = bands.find(b => b.key === band.value);
      chart.replaceChildren();
      sweeping = sweep.disabled = true;
      try {
        const result = await request("spectrum", { receiver_id: source.value, start_hz: preset.low_hz,
          stop_hz: preset.high_hz, bin_hz: Math.max(25000, Math.ceil((preset.high_hz - preset.low_hz) / 200)), seconds: 8 });
        renderSpectrum(result);
      } finally { sweeping = false; }
    }));
    spectrum.root?.append(group("field-card", el("h3", "Receive-only sweep"),
      group("field-row", field("Receiver", source), field("Band", band)), sweepActions,
      el("div", "Relative power by frequency bin. Peaks do not identify transmitters.", "field-note")), chart);
    function renderSpectrum(result) {
      const bins = result.rows.flatMap(row => row[1]);
      const box = group("field-card", el("h3", result.receiver_id + " · " + mhz(result.start_hz) +
        " to " + mhz(result.stop_hz)));
      chart.replaceChildren(box);
      if (!bins.length) {
        box.append(el("p", result.empty_reason || "No measurement. Check the receiver, permissions and power.", "field-warn"));
        return;
      }
      if (result.state !== "ended") box.append(el("p", "Incomplete sweep.", "field-warn"));
      const svg = tag => doc.createElementNS("http://www.w3.org/2000/svg", tag);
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

    function updateControls() {
      start.disabled = !state.local || !state.available || !device.value || !decoder.value;
      sweep.disabled = sweeping || !state.local || !source.value || !band.value;
    }
    let lastInventory;
    function renderState() {
      const rows = receivers.map(r => ({ ...r, owner: Object.hasOwn(state.owners, r.id) ? state.owners[r.id] : r.owner }));
      active.status.textContent = (!state.local ? "Start at this computer only · " : "") +
        (rows.length ? "Receivers " + rows.length + " · Active decoders " + state.active : "No receivers detected.");
      if (active === sticks) {
        const key = JSON.stringify([rows, state.operations, state.local]);
        if (key !== lastInventory) inventory.replaceChildren(...rows.map(receiverCard));
        lastInventory = key;
      } else {
        const select = active === decoders ? device : source;
        choices(select, rows.filter(r => r.kind === "rtlsdr" || (select === source && r.kind === "hackrf"))
          .map(r => [r.id, r.label + (r.owner ? " · Busy" : ""), !!r.owner]), "Choose a receiver");
        updateControls();
        if (active === spectrum) {
          sweepActions.replaceChildren(sweep, ...state.operations.filter(o => o.kind === "spectrum")
            .map(o => group("field-row", el("span", o.receiver_id), stop(spectrum, o.id))));
        }
      }
    }
    for (const input of [device, source, band, decoder]) input.addEventListener("change", updateControls);
    async function refreshTab(full, pollState = true) {
      env.clearTimeout(timer);
      const token = ++generation;
      const tab = active;
      if (!tab) return;
      let retrySetup = full;
      try {
        if (full) {
          tab.status.textContent = "Checking receivers…";
          const [list, config] = await Promise.all([request("receivers"),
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
          const current = await request("state");
          if (token !== generation) return;
          state = current;
          renderState();
        }
        if (tab === decoders) await showJobs(token);
      } catch (error) {
        if (token === generation) tab.status.textContent = error.message;
      } finally {
        if (token === generation) timer = env.setTimeout(
          () => refreshTab(retrySetup, retrySetup || tab !== decoders || !pollState), tab === decoders ? 1000 : 2000);
      }
    }
    function syncVisibility() {
      const next = tabs.find(tab => tab.root && env.visible(tab.name));
      if (active === next) return;
      active = next;
      return refreshTab(true);
    }
    return { syncVisibility };
  }

  return { mount };
});
