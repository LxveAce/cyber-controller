"use strict";

WorkspaceRoutes.registerExtension("map", "wire-map", (root, context) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const raw = doc.getElementById("work-raw");
  const command = "map.coverage";
  const life = new AbortController();
  const reasons = {
    no_fix: "No fix", future_fix: "No earlier fix", gap: "Trail gap", stale: "Stale fix",
    untrusted: "Untrusted fix", no_position: "No position", poor_accuracy: "Poor or unknown accuracy",
    damaged_track: "Damaged trail", missing_channel: "Missing channel", missing_signal: "Missing signal",
    estimated_signal: "Estimated signal", unsupported: "Unsupported measurement", invalid: "Invalid position"
  };
  let generation = 0;

  function add(parent, tag, text, style) {
    const node = doc.createElement(tag);
    node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  root.classList.add("geo-map");
  const bar = add(root, "div", "", "geo-line");
  const source = add(add(bar, "label", "Recording"), "select", "");
  const check = add(bar, "button", "Check coverage");
  check.type = "button";
  const status = add(bar, "span", "", "ws-secondary");
  status.setAttribute("role", "status");
  const output = add(root, "div", "");

  function clear() {
    ++generation;
    output.replaceChildren();
    if (["localCoverage", "coverageSources"].includes(context.document.result?.kind)) {
      raw.textContent = "";
    }
  }

  function describe(data) {
    output.replaceChildren();
    const count = data.grid.cells.length;
    status.textContent = count + (count === 1 ? " cell" : " cells") + " · " + data.samples +
      " measurements · " + data.grid.resolutionDeg + "° grid · " + data.trailPoints + " trail records";
    const loss = [data.recordingInterrupted && "Recording interrupted",
      data.gaps && data.gaps + (data.gaps === 1 ? " trail break" : " trail breaks"),
      data.dropped && data.dropped + " dropped", data.missing && data.missing + " missing",
      data.damaged && data.damaged + " damaged",
      data.withheld && data.withheld + " withheld"];
    if (loss.some(Boolean)) add(output, "div", loss.filter(Boolean).join(" · "), "geo-line ws-warning");
    const skipped = Object.entries(data.skipped);
    if (skipped.length) add(output, "div", "Excluded from coverage · " +
      skipped.map(([reason, n]) => reasons[reason] + " (" + n + ")").join(" · "), "geo-line ws-warning");
    if (data.references) add(output, "div", "Reference lines have no timed fixes.", "geo-line");
    if (!count) add(output, "div", "No measurements with a usable position.", "geo-line");
    else {
      add(output, "div", "Only measured cells are counted. Locations stay hidden. " +
        "Trail matches use an earlier or simultaneous fix within 5 s and 25 m accuracy.", "geo-line ws-secondary");
      const list = add(output, "div", "");
      list.setAttribute("role", "list");
      list.setAttribute("aria-label", "Measured cells");
      data.grid.cells.forEach((cell, index) => {
        const row = add(list, "div", "", "geo-line");
        row.setAttribute("role", "listitem");
        add(row, "strong", "Cell " + (index + 1), "geo-key");
        add(row, "span", [cell.layer, cell.band, "Channel " + cell.channel].filter(Boolean).join(" · "));
        add(row, "span", cell.samples + (cell.samples === 1 ? " sample" : " samples") +
          " · Mean " + Number(cell.meanSignal.toFixed(2)) + " " + cell.scale, "ws-data");
      });
    }
    if (data.credits.length) add(output, "div", data.credits.join(" · "), "geo-line ws-secondary");
  }

  function select() {
    clear();
    context.requests[command] = {record: source.value};
    check.disabled = !source.value;
    status.textContent = source.value ? "Ready to check saved measurements." : "Choose a recording.";
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "localCoverage") {
      if (detail.record === source.value) describe(detail);
      else raw.textContent = "";
    }
  }, {signal: life.signal});

  function unavailable() {
    clear();
    status.textContent = "Coverage unavailable. Reopen Map and check access.";
  }

  // Menu refusals reach the shell announcement without a result event.
  const announcement = doc.getElementById("command-announcement");
  const refusal = new MutationObserver(() => {
    if (source.value && announcement.textContent.startsWith("Refused.")) unavailable();
  });
  refusal.observe(announcement, {childList: true});

  async function read() {
    clear();
    const ticket = generation;
    const request = context.requests[command];
    status.textContent = request.record ? "Checking coverage…" : "Reading saved recordings…";
    const data = await context.invoke(command, request);
    if (ticket !== generation) return;
    if (!data) return unavailable();
    if (data.kind === "coverageSources") {
      source.replaceChildren();
      for (const id of data.records) {
        add(source, "option", id === "reviewed" ? "Reviewed map selection" : id).value = id;
      }
      if (data.records.length) {
        source.disabled = data.records.length === 1;
        select();
      } else status.textContent = "No saved recordings. Open a reviewed map selection.";
    }
  }

  function update(next) {
    clear();
    context = next;
    source.replaceChildren();
    source.disabled = check.disabled = true;
    context.requests[command] = {record: ""};
    const reason = context.registry.reason(command, context);
    if (reason) status.textContent = reason;
    else return read();
  }

  source.addEventListener("change", select, {signal: life.signal});
  check.addEventListener("click", read, {signal: life.signal});
  update(context);
  return {update, unmount() {
    life.abort();
    refusal.disconnect();
    clear();
    delete context.requests[command];
    root.replaceChildren();
  }};
});
