"use strict";

WorkspaceRoutes.registerExtension("evidence", "wire-evidence", (root, context) => {
  const id = "evidence.history";
  const exportId = "evidence.exportHistory";
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const raw = doc.getElementById("work-raw");
  const announcement = doc.getElementById("command-announcement");
  const life = new AbortController();
  const options = {signal: life.signal};
  let ticket = 0;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.classList.add("evidence");
  const controls = add(root, "div", "", "ev-line");
  function select(label, choices) {
    const input = add(add(controls, "label", label), "select");
    for (const [key, title] of Object.entries(choices)) add(input, "option", title).value = key;
    input.addEventListener("change", review, options);
    return input;
  }

  const source = select("History", {latest: "Latest saved drive", recent: "Recent drive notices",
    survey: "Recent survey notices"});
  const filter = select("Show", {all: "All entries", flagged: "Flagged only"});
  const order = select("Sort by", {recent: "Most recent", priority: "Priority", signal: "Peak signal"});
  const button = add(controls, "button", "Review evidence");
  button.addEventListener("click", review, options);
  const save = add(controls, "button", "Export redacted evidence · SHARES · WRITES");
  save.addEventListener("click", async () => {
    const request = context.requests[exportId];
    if (!request) return;
    await attempt(exportId, request);
  }, options);
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const output = add(root, "div");
  const stamp = value => new Date(value * 1000).toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC");
  const number = value => value ?? "Unknown";
  const radio = {wifi: "Wi-Fi", ble: "Bluetooth LE", bt: "Bluetooth", lora: "LoRa",
    dragon: "Dragon", "drone-mesh": "Drone detector", aircraft: "Aircraft", mesh: "Mesh"};

  function entry(row) {
    const details = add(output, "details");
    details.setAttribute("aria-label", row.kind + " · " + radio[row.radio]);
    const summary = add(add(details, "summary"), "span");
    for (const text of [row.category, row.kind, row.grade, radio[row.radio],
      row.signal == null ? "Unknown" : row.signal + " dBm" + (row.estimated ? " (est.)" : ""),
      stamp(row.time), "× " + row.count]) add(summary, "span", text);
    const facts = add(details, "dl");
    const fields = [
      ["Evidence", row.reason], ["Assessment", row.assessment],
      ["Source", row.sources.map(s => s.replaceAll("_", " ")).join(", ") || "Unknown"],
      ["Maker clue", row.maker], ["Channel", row.channel],
      ["Frequency", row.frequency && row.frequency + " MHz"],
      ["First seen", row.first != null ? stamp(row.first) : null],
      ["Priority", row.priority], ["State", row.state]
    ];
    for (const [label, value] of fields) {
      if (value == null) continue;
      const pair = add(facts, "div");
      add(pair, "dt", label);
      add(pair, "dd", value);
    }
  }

  function clear() {
    output.replaceChildren();
    delete context.requests[exportId];
    save.disabled = true;
    if (["evidenceHistory", "evidenceExport"].includes(context.document.result?.kind)) {
      raw.textContent = "";
      context.document.result = null;
    }
  }

  function show(data) {
    const {gaps, history} = data;
    save.disabled = !data.proof || Boolean(context.registry.reason(exportId, context));
    if (!save.disabled) context.requests[exportId] = {...data.selection, proof: data.proof};
    else delete context.requests[exportId];
    const selected = source.value;
    for (const item of Array.from(source.options).slice(3)) item.remove();
    for (const record of data.recordings) add(source, "option", "Drive " + record).value = record;
    source.value = selected;
    output.replaceChildren();
    status.textContent = [data.shown + " of " + data.total + " entries",
      selected === "latest" ? data.recording || "No saved drive" : source.selectedOptions[0].textContent,
      "Reports and notices can describe the same event."].join(" · ");
    const losses = [
      gaps.interrupted && "Recording interrupted. Final state unknown.",
      gaps.storageWarning && "Storage warning. Some records may be missing.",
      gaps.surveyWarning && "Survey warning. Some observations may be missing.",
      gaps.damaged && gaps.damaged + " damaged",
      gaps.withheld && gaps.withheld + " withheld",
      gaps.brokenReferences && gaps.brokenReferences + " broken reference" + (gaps.brokenReferences === 1 ? "" : "s"),
      gaps.unknownReports && gaps.unknownReports + " unrecognized report" + (gaps.unknownReports === 1 ? "" : "s"),
      gaps.truncated.length && "Limited to the first 1,000 per stream or less for damaged data · " +
        gaps.truncated.join(", "),
      ...gaps.events.map(([origin, cause, count]) => origin + " · " + cause + " × " + count)
    ].filter(Boolean);
    if (losses.length) add(output, "p", losses.join(" · "), "ws-warning");
    const counts = ["Candidates queued over 1 s " + number(gaps.delayed),
      "Candidates dropped " + number(gaps.candidateDrops), "History lost " + number(gaps.historyDropped),
      "Missed writes " + number(gaps.missedWrites), "Silenced " + gaps.silenced,
      "Suppressed notices " + number(gaps.suppressed)];
    if (data.recordings.includes(data.recording)) counts.push("Recording drops " + number(gaps.dropped));
    if (gaps.writeErrors != null) counts.push("Write errors " + gaps.writeErrors);
    add(output, "p", counts.join(" · "), "ws-data");
    add(output, "p", "Identity, cause and intent are unverified. Withheld fields include " +
      data.withheldFields.join(", ") + ".", "ws-secondary");
    if (data.recordings.includes(data.recording)) {
      add(output, "h3", "Recording references", "ev-line");
      if (!history.references.length && !gaps.brokenReferences) {
        add(output, "p", "No references recorded", "ws-secondary");
      }
      history.references.forEach((ref, index) => {
        const issues = ref.issues.map(issue => issue.replaceAll("_", " "));
        add(output, "div", ["#" + (index + 1), ref.kind, ref.support + " support",
          ref.date ?? "Date unknown", ...issues].join(" · "), "ev-line");
      });
    }
    if (!history.rows.length) add(output, "p", "No entries to show. Missing evidence cannot rule out an event.");
    else {
      const headers = add(output, "div", "", "ev-line ws-secondary");
      headers.textContent = "Category · Record · Confidence · Radio · Signal · Last seen · Count";
      for (const row of history.rows) entry(row);
    }
  }

  function inputs() {
    return {record: source.value, flagged: filter.value === "flagged", order: order.value};
  }

  async function attempt(command, request) {
    const current = ++ticket;
    const previous = announcement.firstChild;
    const {state} = await context.attempt(command, request);
    if (current !== ticket || state === "done") return;
    if (command === exportId && state === "unknown") {
      status.textContent = "Export unconfirmed. The file may be in evidence-exports. Check before trying again.";
      return;
    }
    // Cancel leaves the previous announcement in place.
    const reason = previous === announcement.firstChild ? "" : announcement.textContent.replace(/^Refused\.\s*/, "");
    const message = command === exportId ? "Export not saved." : "Could not read evidence.";
    status.textContent = (message + " " + reason).trim();
  }

  async function review() {
    context.emit("cancelConfirmation");
    clear();
    status.textContent = "Reading history…";
    const request = inputs();
    context.requests[id] = request;
    await attempt(id, request);
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "evidenceExport") {
      status.textContent = "Saved " + detail.rows + " redacted entries in Drive storage · " +
        detail.folder + "/" + detail.file + " · " + detail.bytes + " bytes";
      save.disabled = true;
      delete context.requests[exportId];
      return;
    }
    if (detail?.kind !== "evidenceHistory") return;
    const expected = inputs();
    if (Object.keys(expected).every(key => expected[key] === detail.selection[key])) show(detail);
    else clear();
  }, options);

  function update(next) {
    ++ticket;
    clear();
    context = next;
    source.options.length = 3;
    source.value = "latest";
    const reason = context.registry.reason(id, context);
    for (const control of [button, source, order, filter]) control.disabled = Boolean(reason);
    context.requests[id] = inputs();
    status.textContent = reason || "Review local records. This does not start collection.";
  }
  update(context);
  return {update, unmount() {
    ++ticket;
    life.abort();
    clear();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
