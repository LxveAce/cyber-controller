"use strict";

WorkspaceRoutes.registerExtension("drive-report", "wire-comparison", (root, context) => {
  const list = "drive-report.savedList", read = "drive-report.savedRead";
  const compare = "drive-report.savedCompare", cancel = "drive-report.cancelRead";
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const raw = doc.getElementById("work-raw");
  const life = new AbortController();
  const options = {signal: life.signal};
  const buttons = {};
  let drives = [], ticket = 0, pending, download, last;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.className = "drive-report";
  const form = add(root, "div", "", "drive-report-row");
  function field(label) {
    const node = add(add(form, "label", label), "select");
    node.setAttribute("aria-label", label);
    return node;
  }
  const first = field("Drive A");
  const part = field("Report scope");
  const second = field("Drive B");
  const actions = add(root, "div", "", "drive-report-row");
  for (const id of [list, read, compare, cancel]) {
    const command = context.registry.commands.find(item => item.id === id);
    const button = buttons[id] = add(actions, "button", command.label);
    button.type = "button";
    button.addEventListener("click", () => run(id), options);
  }
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const output = add(root, "div", "", "drive-report-output");
  output.setAttribute("role", "region");
  output.setAttribute("aria-label", "Saved drive results");

  function clear() {
    if (download) URL.revokeObjectURL(download);
    download = null;
    output.replaceChildren();
    if (last && last === context.document.result) raw.textContent = "";
    last = null;
  }

  function controls() {
    const busy = Boolean(pending);
    first.disabled = second.disabled = busy || !drives.length;
    part.disabled = busy || part.options.length < 2;
    for (const [id, button] of Object.entries(buttons)) {
      button.disabled = Boolean(context.registry.reason(id, context)) ||
        !context.requests[id] || (busy && (id !== cancel || pending === cancel));
    }
  }

  function edit() {
    context.emit("cancelConfirmation");
    clear();
    const requests = context.requests;
    for (const id of [read, compare, cancel]) delete requests[id];
    if (first.value) {
      ticket++;
      requests[read] = {session: first.value, part: Number(part.value), ticket};
      if (second.value && first.value !== second.value) {
        requests[compare] = {a: first.value, b: second.value, ticket};
      }
      requests[cancel] = {ticket};
    }
    status.className = "ws-secondary";
    status.textContent = !first.value ? "Refresh to list retained drives." :
      requests[compare] ? "Reports use drive A. Comparisons use both whole drives." :
        "Choose a different drive B to compare whole drives.";
    controls();
  }

  function parts() {
    part.replaceChildren();
    add(part, "option", "Whole drive").value = "-1";
    const selected = drives.find(item => item.id === first.value);
    for (const item of selected?.parts || []) {
      add(part, "option", "WiGLE " + item.index + " · " + item.rows + " rows · " + item.state).value = item.index;
    }
  }

  function fill(items) {
    drives = items;
    for (const select of [first, second]) {
      const previous = select.value;
      select.replaceChildren();
      for (const item of drives) {
        const label = item.id + " · " + item.origin + " · " + item.recorded + " rows" +
          (item.incomplete ? " · Incomplete" : "");
        add(select, "option", label).value = item.id;
      }
      if (items.some(item => item.id === previous)) select.value = previous;
      else if (select === second && items.length > 1) select.selectedIndex = 1;
    }
    parts();
    edit();
  }

  function table(parent, title, columns, rows) {
    const section = add(parent, "section");
    add(section, "h3", title);
    const grid = add(section, "table");
    grid.tabIndex = 0;
    grid.setAttribute("aria-label", title);
    const header = add(add(grid, "thead"), "tr");
    for (const label of columns) add(header, "th", label).scope = "col";
    const body = add(grid, "tbody");
    for (const [label, ...values] of rows) {
      const row = add(body, "tr");
      add(row, "th", label).scope = "row";
      for (const value of values) {
        const cell = add(row, "td", "", "ws-data");
        if (value instanceof doc.defaultView.Node) cell.append(value);
        else cell.textContent = value ?? "Unknown";
      }
    }
    return section;
  }

  function number(value, suffix = "") {
    return value == null ? "Unknown" : Number(value.toFixed(2)) + suffix;
  }

  function sourceLine([side, source]) {
    const families = Object.entries(source.sources).map(([key, n]) => key.replaceAll("_", " ") + " " + n);
    const loss = [source.incomplete && "Incomplete session", source.dropped && source.dropped + " dropped",
      source.damaged && source.damaged + " damaged or missing"].filter(Boolean);
    add(output, "p", side + " · " + source.id + " · " + source.origin +
      " · " + source.policy + " · " + source.rows + " rows read · " + families.join(" · ") +
      (loss.length ? " · " + loss.join(" · ") : ""), loss.length ? "ws-warning" : "ws-secondary");
    source.files.forEach((file, index) => {
      const format = file.format === "wigle" ? "WiGLE" : "Recorder JSON";
      add(output, "p", side + " · Original " + (index + 1) + " · " + format + " · " + file.origin +
        " · " + file.accepted + " accepted · " + file.rejected + " rejected at import",
        file.rejected ? "ws-warning" : "ws-secondary");
    });
  }

  function comparison(data) {
    const {result, sources} = data;
    table(output, "Unique Wi-Fi by frequency", ["GHz", "A", "B", "Shared", "Union", "Shared / A", "Fewer in B"],
      result.bands.map(row => [row.band, row.a, row.b, row.shared, row.union,
        row.a ? number(100 * row.shared_fraction, "%") : "No baseline", row.regression ? "Yes" : "No"]));
    table(output, "Discovery rate", ["GHz", "A seconds", "A / min", "B seconds", "B / min"],
      result.bands.map(row => [row.band, sources.A.rate_seconds[row.band] ?? "No rows",
        number(row.a_per_minute), sources.B.rate_seconds[row.band] ?? "No rows", number(row.b_per_minute)]));
    add(output, "p", "Each rate counts distinct addresses from the first valid Wi-Fi frequency to the " +
      "last discovery in that band, with a 60 s minimum. Fewer in B marks a count regression.");
    download = URL.createObjectURL(new Blob([JSON.stringify(data, null, 2)], {type: "application/json"}));
    const save = add(output, "a", "Save comparison with counts and time spans (JSON)");
    save.href = download;
    save.download = "drive-comparison.json";
  }

  function summary(result, source, weights) {
    const {overview, signal, journey, grade, security, findings} = result;
    const columns = add(output, "div", "", "drive-report-columns");
    const left = add(columns, "div"), right = add(columns, "div");
    const rows = key => source.first_rows[key]?.join(", ") || "None";
    table(left, "Observations · " + result.rows + " rows", ["Family", "Rows", "Distinct", "First sightings"],
      [["Wi-Fi", "wifi"], ["BLE", "ble"], ["Classic Bluetooth", "bt"]].map(([label, key]) =>
        [label, source.kinds[key] || 0, overview[key], key === "wifi" ? "By band below" : rows(key)]));
    add(left, "p", "The report counts each address once per family. Band and security use the first Wi-Fi row.");
    table(left, "Wi-Fi bands", ["GHz", "Distinct", "First sightings"],
      signal.bands.map(item => [item.band, item.count, rows(item.band)]));
    add(left, "p", "Row numbers count valid observations in the selected scope. Each list shows up to 12 rows.");
    const peaks = table(left, "Peak Wi-Fi signal", ["dBm", "Count", "Share"],
      signal.bins.map(bin => {
        const bar = doc.createElement("meter");
        bar.max = source.signals || 1;
        bar.value = bin.count;
        bar.setAttribute("aria-label", bin.label + " dBm");
        bar.style.maxWidth = "100%";
        return [bin.label, bin.count, bar];
      }));
    add(peaks, "p", source.signals + " of " + overview.wifi + " with nonzero readings · Weakest " +
      number(source.weakest, " dBm") + " · Strongest " + number(source.strongest, " dBm"));
    const score = table(right, "Security · " + (grade ? grade + " (" + result.score + "/100)" : "No Wi-Fi"),
      ["Mode", "Count", "Points"], security.map(row => [row.mode, row.count, weights[row.mode]]));
    add(score, "p", "Unknown or unrecognized · " + source.unknown +
      " counted as Unknown at zero points. An unknown value does not establish open access.",
      source.unknown ? "ws-warning" : "ws-secondary");
    if (grade) add(score, "p", "Deduct 10 for WPS and 15 for TKIP without CCMP except on WPA or WEP. " +
      "Floor each score at 0, then round the mean across " + overview.wifi +
      " Wi-Fi networks. A ≥85, B ≥72, C ≥58, D ≥42, F below 42.");
    const peak = journey.busiest_minute;
    const stats = table(right, "Journey estimates", ["Measure", "Estimate"], [
      ["Duration", number(journey.duration_s, " s")],
      ["Distance", result.rows - source.unplaced < 2 ? "Too few fixes" : number(journey.distance_km, " km")],
      ["Moving time", number(journey.moving_s, " s")],
      ["Moving average", number(journey.average_kmh, " km/h")],
      ["Speed (98th percentile)", number(journey.top_kmh, " km/h")],
      ["Busiest minute", peak ? new Date(peak.time_utc * 1000).toISOString().slice(11, 16) +
        " UTC · " + peak.count + " discoveries" : "No peak"]]);
    const breaks = source.breaks === 1 ? "1 route break at row " + source.break_rows[0] :
      source.breaks + " route breaks" + (source.breaks ? " at rows " + source.break_rows.join(", ") : "");
    add(stats, "p", breaks + " · " + source.unplaced +
      " rows without a usable position. Estimates skip long gaps, jumps and stops.");
    const notes = add(output, "section");
    add(notes, "h3", "Findings");
    for (const note of findings) {
      const basis = note.startsWith("Discoveries") || !overview.wifi ? overview.devices + " distinct observations" :
        note.startsWith("Device statistics") ? result.rows + " rows" : overview.wifi + " Wi-Fi networks";
      add(notes, "p", note + " · Based on " + basis);
    }
  }

  function show(data) {
    if (data?.kind !== "savedDrives" && data?.kind !== "savedReport" && data?.kind !== "readStop") return;
    clear();
    if (data.kind === "savedDrives") {
      fill(Object.values(data.drives));
      status.textContent = drives.length ? drives.length + " retained drives. " + status.textContent :
        "No retained drives. Refresh after saving a drive.";
    } else {
      status.className = data.partial || data.state !== "ok" ? "ws-warning" : "";
      status.textContent = data.message || data.result.message ||
        (data.partial ? "Partial report" : "Report complete");
      if (data.withheld) status.textContent += " · " + data.withheld + " withheld";
      if (data.sources) Object.entries(data.sources).forEach(sourceLine);
      if (data.result?.bands) comparison(data);
      if (data.result?.overview) {
        const source = data.sources.A;
        status.textContent += data.result.part == null ? " · Whole drive" : " · WiGLE part " + data.result.part;
        if (source.cached) status.textContent += " · Cached counts";
        if (data.result.truncated) status.textContent += " · Truncated";
        summary(data.result, source, data.weights);
      }
    }
    last = data;
  }

  async function run(id) {
    const request = context.requests[id];
    if (!request || buttons[id].disabled) return;
    clear();
    pending = id;
    controls();
    status.textContent = id === cancel ? "Requesting cancellation…" : "Reading saved drives…";
    const result = await context.invoke(id, request);
    if (life.signal.aborted || pending !== id) return;
    pending = null;
    if (!result) {
      status.textContent = id === cancel ? "Cancellation unconfirmed. Check the connection." :
        "No report returned. Check access and refresh saved drives.";
      status.className = "ws-warning";
    }
    controls();
  }

  function update(next) {
    context = next;
    pending = null;
    context.requests[list] = {};
    fill([]);
    status.textContent = context.registry.reason(list, context) || status.textContent;
  }

  form.addEventListener("change", event => {
    if (event.target === first) parts();
    edit();
  }, options);
  host.addEventListener("result", event => show(event.detail), options);
  const announcement = doc.getElementById("command-announcement");
  const refusal = new MutationObserver(() => {
    if (last && last === context.document.result && announcement.textContent.startsWith("Refused.")) {
      clear();
      status.textContent = "Request refused. Check access and refresh saved drives.";
      status.className = "ws-warning";
    }
  });
  refusal.observe(announcement, {childList: true});
  update(context);
  return {update, unmount() {
    life.abort();
    refusal.disconnect();
    clear();
    for (const id of Object.keys(buttons)) delete context.requests[id];
    root.replaceChildren();
  }};
});
