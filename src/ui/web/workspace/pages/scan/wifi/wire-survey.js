"use strict";

WorkspaceRoutes.registerExtension("wifi", "wire-survey", (root, initial) => {
  const id = "wifi.channelSummary";
  const host = root.closest("#document");
  const life = new AbortController();
  const panel = root.parentElement;
  panel.setAttribute("aria-label", "Saved channel distribution");
  const button = add(root, "button", "Summarize saved channels");
  button.type = "button";
  const note = add(root, "p");
  note.setAttribute("role", "status");
  const report = add(root, "div");
  root.style.cssText = "display:grid; grid-template-columns:minmax(0,1fr); gap:8px; font-size:13px";
  report.style.overflowX = "auto";
  button.style.justifySelf = "start";
  let context;

  function add(parent, tag, text = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const selection = () => context.requests["wifi.refresh"]?.runId;

  function select(result) {
    const run = result?.kind === "wifiSurvey" && result.runId === selection() &&
      result.runs.find(item => item.runId === result.runId);
    const reason = context.registry.reason(id, context) ||
      (!run || !run.saved || run.state === "running" ? "Choose a saved survey that has ended." : "");
    report.replaceChildren();
    note.textContent = reason || "Count each saved access point once, including those with no channel.";
    button.disabled = !!reason;
    button.title = reason;
    if (reason) delete context.requests[id];
    else context.requests[id] = {runId: run.runId};
  }

  function show(data) {
    if (data.runId !== selection() || data.runId !== context.requests[id]?.runId) return;
    report.replaceChildren();
    note.textContent = [data.runId, data.state, data.startedAt || "Start unknown",
      data.finishedAt || "End unknown"].join(" · ");
    const {accessPoints, known, unknown, channels, stations, dropped} = data;
    const coverage = !accessPoints ? "No saved access points." :
      known ? known + " of " + accessPoints + " access points have a channel." :
        "No known channels among " + accessPoints + " saved access points.";
    add(report, "strong", coverage);
    add(report, "span", " " + stations + " station" + (stations === 1 ? "" : "s") +
      " excluded. " + dropped + " sighting" + (dropped === 1 ? "" : "s") + " dropped.");
    if (data.state === "interrupted") {
      add(report, "p", "Survey interrupted. Board state unknown.").className = "ws-warning";
    }
    if (accessPoints) {
      const table = add(report, "table");
      table.setAttribute("aria-label", "Share of saved access points");
      table.style.cssText = "min-width:0; white-space:nowrap; margin-block:8px";
      const head = add(add(table, "thead"), "tr");
      head.style.textAlign = "right";
      add(head, "th", "Channel");
      add(head, "th", "APs");
      const heading = add(head, "th", "Share of saved APs");
      heading.colSpan = 2;
      heading.style.textAlign = "left";
      const body = add(table, "tbody");
      for (const [label, count] of [...Object.entries(channels), ["Unknown", unknown]]) {
        const row = add(body, "tr");
        row.style.textAlign = "right";
        const share = count / accessPoints * 100;
        add(row, "th", label).scope = "row";
        add(row, "td", count);
        add(row, "td", share.toFixed(1) + "%");
        const track = add(row, "td");
        track.style.width = "100%";
        const bar = add(track, "div");
        bar.style.height = "8px";
        bar.style.width = share + "%";
        bar.style.background = label === "Unknown" ? "var(--warning)" : "var(--focus)";
      }
    }
    add(report, "p", "Counts reflect saved sightings only. Time spent on each channel is unknown. " +
      "This summary omits " + data.withheld.join(" and ") + ".").style.color = "var(--secondary)";
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "wifiChannelSummary") show(detail);
    if (detail?.kind === "wifiSurvey" || detail?.kind === "wifiStart") select(detail);
  }, {signal: life.signal});
  host.addEventListener("change", () => {
    if (context.requests[id]?.runId !== selection()) select(null);
  }, {signal: life.signal});

  button.addEventListener("click", async () => {
    const request = context.requests[id];
    if (!request) return;
    report.replaceChildren();
    note.textContent = "Reading saved sightings…";
    const result = await context.invoke(id, request);
    if (!result && request === context.requests[id]) {
      note.textContent = "Summary unavailable. Refresh surveys and try again.";
    }
  }, {signal: life.signal});

  function update(next) {
    context = next;
    select(null);
  }
  context = initial;
  select(context.document.result);
  return {update, unmount() {
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
