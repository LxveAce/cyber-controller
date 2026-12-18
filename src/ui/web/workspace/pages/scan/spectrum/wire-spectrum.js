"use strict";

WorkspaceRoutes.registerExtension("spectrum", "wire-spectrum", (root, initial) => {
  const doc = root.ownerDocument;
  const host = root.closest("#document");
  const life = new AbortController();
  const options = {signal: life.signal};
  const rank = "spectrum.rank", list = "spectrum.recordings", measure = "spectrum.reference";
  const raw = host.querySelector("#work-raw");
  const sizes = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  let context = initial, opened = "", recordings = [], generation = 0;

  function add(parent, tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    if (tag === "p" || tag === "h3") node.style.paddingBlock = "var(--ws-gap-xs)";
    parent.append(node);
    return node;
  }

  function button(parent, id, label) {
    const control = add(parent, "button", label);
    control.type = "button";
    control.addEventListener("click", async () => {
      const ticket = ++generation;
      if (id === rank) peaks.replaceChildren();
      if (id === measure) result.replaceChildren();
      status.textContent = "Reading saved data…";
      const reply = await context.attempt(id, context.requests[id]);
      if (ticket !== generation || life.signal.aborted) return;
      status.textContent = reply.state === "done" ? "" :
        doc.getElementById("command-announcement").textContent || "Read interrupted. Try again.";
    }, options);
    return control;
  }

  root.style.fontSize = "var(--ws-control-size)";
  root.style.overflowWrap = "anywhere";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Saved spectrum analysis");
  const sweep = add(root, "div", "", "ws-filter-bar");
  const rankButton = button(sweep, rank, "Rank peaks");
  const selection = add(sweep, "span");
  const peaks = add(root, "div");
  add(root, "h3", "Reference tone · saved SigMF samples");
  const controls = add(root, "div", "", "ws-filter-bar");
  const refresh = button(controls, list, "List IQ recordings");
  const recording = add(add(controls, "label", "IQ recording "), "select");
  const frequency = add(add(controls, "label", "Reference (Hz) "), "input");
  frequency.type = "number";
  frequency.step = "any";
  frequency.min = "0";
  const analyze = button(controls, measure, "Measure reference");
  const catalog = add(root, "p");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const result = add(root, "div");

  function publish(control, id, data, reason = "") {
    control.title = context.registry.reason(id, context) ||
      (context.connected === false ? "Reconnect to the desktop app." : reason);
    control.disabled = Boolean(control.title);
    if (control.disabled) delete context.requests[id];
    else context.requests[id] = data;
  }

  function choose() {
    const selected = recordings.find(row => row.record === recording.value);
    frequency.value = selected?.frequency ?? "";
    recording.disabled = frequency.disabled = !selected;
    edit();
  }

  function edit() {
    ++generation;
    result.replaceChildren();
    const referenceHz = frequency.valueAsNumber;
    publish(analyze, measure, {record: recording.value, referenceHz},
      !recording.value ? "Choose a saved IQ recording." :
      !(referenceHz > 0 && referenceHz <= Number.MAX_SAFE_INTEGER) ? "Enter a positive frequency in Hz." : "");
    status.textContent = recording.value ? analyze.title : "";
  }

  function selectSweep(id) {
    opened = id;
    peaks.replaceChildren();
    publish(rankButton, rank, {id}, id ? "" : "Use Saved sweeps, then Open A or Open B.");
    selection.textContent = rankButton.title || "Last opened sweep · " + id;
  }

  function showPeaks(data) {
    peaks.replaceChildren();
    const quality = {complete: "Complete sweep", missing: "No measurement", incomplete: "Incomplete sweep"};
    add(peaks, "p", quality[data.quality] + " · " + data.state + " · " + count(data.bins, "bin") +
      " · " + data.distinct + " distinct frequencies · " + data.uncoveredHz + " Hz uncovered · " +
      count(data.withheld, "bin") + " withheld", data.quality === "complete" ? "" : "ws-warning");
    if (!data.peaks.length) return;
    const list = add(peaks, "div", "", "ws-data");
    list.style.display = "grid";
    list.style.gridTemplateColumns = "repeat(auto-fit, minmax(min(100%, var(--ws-pane-min)), 1fr))";
    list.style.gap = "var(--ws-gap-sm)";
    data.peaks.forEach((peak, i) => {
      const item = add(list, "div");
      add(item, "strong", (i + 1) + ". " + peak.freq_hz + " Hz · " + peak.power_db + " dB");
      add(item, "div", peak.width_hz + " Hz bin · ±" + format(peak.uncertaintyHz, 4) + " Hz", "ws-secondary");
    });
    add(peaks, "p", "Power is receiver-relative. Standard uncertainty assumes uniform rounding within each bin.");
  }

  function format(value, precision = 14) {
    return String(Number(value.toPrecision(precision)));
  }

  function decibels(value) {
    return String(Number(value.toFixed(2)));
  }

  function count(n, label) {
    return n + " " + label + (n === 1 ? "" : "s");
  }

  function plot(row) {
    const chart = add(result, "div");
    chart.style.height = "var(--ws-dock-open)";
    chart.style.background = "var(--ws-canvas)";
    const canvas = add(chart, "canvas");
    canvas.setAttribute("role", "img");
    canvas.setAttribute("aria-label", "Averaged bin power in dB relative to amplitude one");
    canvas.width = row.power_db.length;
    canvas.height = chart.clientHeight;
    canvas.style.width = "100%";
    canvas.style.height = "100%";
    const pen = canvas.getContext("2d");
    const floor = Math.min(...row.power_db);
    const top = Math.max(...row.power_db);
    pen.fillStyle = getComputedStyle(root).getPropertyValue("--ws-focus");
    row.power_db.forEach((level, i) => {
      pen.fillRect(i, canvas.height, 1, -canvas.height * (level - floor) / (top - floor || 1));
    });
    const axis = add(result, "div", "", "ws-filter-bar ws-data");
    axis.style.justifyContent = "space-between";
    const center = row.center_hz ?? 0;
    const span = row.bin_hz * canvas.width / 2;
    add(axis, "span", format(center - span) + " Hz");
    add(axis, "span", decibels(floor) + " to " + decibels(top) + " dB relative to amplitude one");
    add(axis, "span", format(center + span - row.bin_hz) + " Hz");
  }

  function showReference(data) {
    result.replaceChildren();
    const {average, measurement: reading} = data;
    if (data.missingSamples || data.partialSamples || data.priorFrames) {
      add(result, "p", "Incomplete recording · " + data.missingSamples + " missing samples · " +
        data.partialSamples + " samples outside full frames" +
        (data.missingSamples || data.priorFrames ? " · Averaging reset. " +
          count(data.priorFrames, "earlier frame") + " excluded." : ""), "ws-warning");
    }
    if (reading.reason) {
      const reasons = {
        missing_center: "Center frequency missing. Frequencies are offsets.",
        missing_peak: "No clear peak near the reference.",
        competing_peaks: "Competing peaks near the reference.",
        incomplete_frame: "No complete frame in the last segment."
      };
      add(result, "p", "No measurement. " + (reasons[reading.reason] || "Check the recording."), "ws-warning");
    } else {
      add(result, "h3", format(reading.measured_hz) + " Hz · error " + format(reading.error_hz) +
        " Hz (" + format(reading.error_ppm, 5) + " ppm) · standard uncertainty ±" +
        format(reading.uncertainty_hz, 4) + " Hz");
      add(result, "p", "Reference " + data.referenceHz + " Hz · search ±" + data.windowHz +
        " Hz · " + count(data.frames, "independent frame") + " · " +
        (reading.repeatability_hz == null ? "repeatability unknown" :
          "repeatability " + format(reading.repeatability_hz, 4) + " Hz") +
        ". Uncertainty excludes calibration and reference error.");
    }
    if (average) {
      const peak = average.peak;
      add(result, "p", "Averaged power · " + average.power_db.length + " bins · " +
        format(average.bin_hz) + " Hz per bin · " + (peak ? "peak " +
        format(peak.frequency_hz) + " Hz at " + decibels(peak.power_db) + " dB" : "no peak"));
      plot(average);
    }
    add(result, "p", count(data.dropped, "older averaged row") + " omitted · " +
      data.withheldSamples + " raw IQ samples withheld.", "ws-secondary");
  }

  host.addEventListener("result", ({detail: data}) => {
    if (data?.kind === "sweepSnapshot" && !data.measured) selectSweep(data.id);
    if (data?.kind === "rankedSweep" && data.id === opened) showPeaks(data);
    if (data?.kind === "spectrumRecordings") {
      recordings = data.recordings;
      recording.replaceChildren();
      for (const row of recordings) {
        add(recording, "option", row.record.slice(0, 8) + " · " + row.samples +
          " samples at " + row.sampleRate + " Hz").value = row.record;
      }
      choose();
      catalog.textContent = (recordings.length ? count(recordings.length, "IQ recording") : "No IQ recordings") +
        " · " + data.withheld + " unavailable or over limit · up to " + data.maxSamples + " samples each.";
    }
    if (data?.kind === "referenceSpectrum" && data.record === recording.value &&
        data.referenceHz === frequency.valueAsNumber) showReference(data);
  }, options);
  recording.addEventListener("change", choose, options);
  frequency.addEventListener("input", edit, options);

  function update(next) {
    context = next;
    selectSweep("");
    publish(refresh, list, {});
    recordings = [];
    recording.replaceChildren();
    choose();
    catalog.textContent = refresh.title || "List paired SigMF files in SDR recordings.";
  }

  raw.style.maxBlockSize = "var(--ws-dock-open)";
  raw.style.overflow = "auto";
  update(initial);
  return {update, unmount() {
    life.abort();
    Object.assign(raw.style, sizes);
  }};
});
