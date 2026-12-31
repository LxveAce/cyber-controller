"use strict";

WorkspaceRoutes.registerExtension("drive", "wire-trip", (root, context) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const raw = host.querySelector('.work-results pre[aria-label="Result"]');
  const life = new AbortController();
  const command = "drive.positions";
  const reasons = {
    stale: "Stale fix", no_fix: "No fix", future_fix: "No earlier fix", gap: "Track gap",
    poor_accuracy: "Poor or unknown accuracy", untrusted: "Untrusted fix",
    no_position: "Position lost or withheld", damaged_track: "Damaged track",
    track_limit: "Track truncated"
  };
  let ticket = 0;
  let report = null;

  function add(parent, tag, text, style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.classList.add("ws-drive");
  const status = add(root, "p", "");
  status.setAttribute("role", "status");
  const output = add(root, "div", "");

  function show(data) {
    output.replaceChildren();
    status.className = data.partial ? "ws-warning" : "";
    status.textContent = [data.record, data.partial ? "Partial journey" : "Saved journey",
      data.boards + (data.boards === 1 ? " board" : " boards"),
      data.placed + " placed", data.unplaced + " unplaced",
      data.gaps + (data.gaps === 1 ? " gap" : " gaps")].join(" · ");
    const loss = [data.recordingInterrupted && "Recording interrupted", data.dropped && data.dropped + " dropped",
      data.damaged && data.damaged + (data.damaged === 1 ? " damaged observation" : " damaged observations"),
      data.missing && data.missing + " missing",
      data.damagedTrack && data.damagedTrack + " damaged track records",
      data.withheld && data.withheld + " withheld", data.truncated && "Preview truncated"];
    if (loss.some(Boolean)) add(output, "p", loss.filter(Boolean).join(" · "), "ws-warning");
    if (!data.rows.length) {
      add(output, "p", "No saved board observations to place.");
      return;
    }
    add(output, "p", "Uses the last saved fix at or before each observation. Limits are " +
      data.maxAge + " s and " + data.maxAccuracy + " m. Board numbers follow first appearance.",
      "ws-secondary");
    const log = add(output, "div", "");
    log.setAttribute("aria-label", "Position decisions");
    log.setAttribute("role", "list");
    for (const row of data.rows) {
      const item = add(log, "div", "", "drive-line");
      item.setAttribute("role", "listitem");
      item.style.minHeight = "var(--ws-row-height)";
      item.style.borderBottom = "var(--ws-divider-width) solid var(--ws-row-line)";
      const when = new Date(row.heard * 1000).toISOString().slice(11, 23);
      add(item, "span", "#" + row.row + " · " + when + " UTC · Board " + row.board +
        " · " + row.kind, "ws-data");
      if (row.reason === "placed") {
        add(item, "strong", "Segment " + row.segment);
        add(item, "span", row.lat + ", " + row.lon, "ws-data");
      } else {
        add(item, "strong", "Unplaced · " + reasons[row.reason], "ws-warning");
      }
      if (row.age != null) add(item, "span", row.age + " s · " +
        (row.accuracy == null ? "Accuracy unknown" : row.accuracy + " m"), "ws-secondary");
    }
  }

  function reset(next) {
    if (context.document?.result?.kind === "savedPositions") raw.textContent = "";
    context = next;
    ++ticket;
    delete context.requests[command];
    output.replaceChildren();
    status.className = "ws-secondary";
    status.textContent = context.registry.reason(command, context) ||
      "Select a saved recording in the list or open its drive report to check positions.";
  }

  function unavailable() {
    reset(context);
    status.className = "ws-warning";
    status.textContent = "Positions unavailable. Reopen Drive and select a saved recording.";
  }

  async function check(record) {
    reset(context);
    if (context.registry.reason(command, context)) return;
    const current = ticket;
    context.requests[command] = {record};
    status.textContent = "Checking saved positions…";
    const outcome = await context.attempt(command, {record});
    if (ticket === current && outcome.state !== "done") unavailable();
  }

  host.addEventListener("driveReportAsked", ({detail: sent}) => {
    const asked = report = {overtaken: false};
    const ended = () => {
      if (report === asked) report = null;
    };
    sent.then(ended, ended);
  }, {signal: life.signal});
  host.addEventListener("workspace-row", ({detail}) => {
    if (detail.documentId === context.documentId && detail.revision === context.revision) {
      // The picker keeps its own drive, so only this tells a late report that a row came after it.
      if (report) report.overtaken = true;
      check(detail.key);
    }
  }, {signal: life.signal});
  host.addEventListener("change", event => {
    if (event.target.value === context.requests["drive.summary"]?.record) reset(context);
  }, {signal: life.signal});
  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "driveReport") {
      if (report?.overtaken || detail.record !== context.requests["drive.summary"]?.record) return;
      // The report refuses a drive with withheld rows. This check leaves those rows out and counts them.
      if (["ok", "damaged", "empty", "withheld"].includes(detail.state)) check(detail.record);
      else unavailable();
    } else if (detail?.kind === "savedPositions") {
      if (detail.record === context.requests[command]?.record) show(detail);
      else raw.textContent = "";
    } else if (["driveStarted", "driveStatus", "driveHalted", "driveEnded"].includes(detail?.kind)) {
      reset(context);
    }
  }, {signal: life.signal});
  // The shell announces refused menu requests without sending a result.
  const announcement = doc.getElementById("command-announcement");
  const refusal = new MutationObserver(() => {
    if (announcement.textContent && output.hasChildNodes()) unavailable();
  });
  refusal.observe(announcement, {childList: true});
  reset(context);
  return {update: reset, unmount() {
    reset(context);
    life.abort();
    refusal.disconnect();
    root.replaceChildren();
  }};
});
