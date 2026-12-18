"use strict";

WorkspaceRoutes.registerExtension("evidence", "survey-session", (root, initial) => {
  const life = new AbortController();
  const prefix = "surveySession.";
  let context, view, pending, unwatch;

  function add(parent, tag, text = "", style = "") {
    const element = root.ownerDocument.createElement(tag);
    element.textContent = text;
    element.className = style;
    parent.append(element);
    return element;
  }

  root.classList.add("evidence");
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Passive survey");
  const actions = add(root, "div", "", "ev-line");
  const buttons = {};
  for (const [key, label] of Object.entries({
    check: "Check survey", start: "Start survey · WRITES",
    switch: "Save drive and start survey · WRITES", stop: "Stop survey"
  })) {
    const button = buttons[key] = add(actions, "button", label);
    button.type = "button";
    button.addEventListener("click", () => run(key), {signal: life.signal});
  }
  const notice = add(root, "p");
  notice.setAttribute("aria-live", "polite");
  const status = add(root, "p");
  status.setAttribute("aria-live", "polite");
  const summary = add(root, "dl");

  function sync() {
    const ready = view && !view.reason && {record: view.check};
    const requests = {
      check: {},
      start: !view?.drive && ready,
      switch: view?.drive && ready,
      stop: view?.running && view.record && {record: view.record}
    };
    buttons.switch.hidden = !view?.drive;
    for (const [key, button] of Object.entries(buttons)) {
      const id = prefix + key;
      const reason = context.registry.reason(id, context);
      const data = !reason && requests[key];
      context.requests[id] = data || undefined;
      button.disabled = !data || !!pending;
      button.title = reason || (pending ? "Waiting for the app." : data ? "" :
        !view ? "Check survey first." : key === "stop" ? "No survey started here is running." :
        view.reason || "Save the active drive before switching.");
    }
  }

  function show(data) {
    view = data;
    summary.replaceChildren();
    function item(label, value, warning = false) {
      const pair = add(summary, "div");
      add(pair, "dt", label);
      add(pair, "dd", value, warning ? "ws-warning" : "");
    }
    notice.textContent = (data.supported ? "Detector available. " : "") +
      data.connected + " connected · " + data.supported + " supported · " +
      data.versionReplies + " version replies · " + data.pastReports + " reports since app start.";
    const state = data.running ? data.record ? "Survey running. You can leave Evidence." :
      "Another survey is running." : data.stopped ? "Survey stopped. Report inputs released." :
      data.record ? "Stop unconfirmed. Check again." : "No survey running.";
    status.textContent = [data.message, state, !data.running && data.reason,
      data.drive && "Drive " + data.drive + " is active."].filter(Boolean).join(" ");
    status.className = data.message.includes("failed") || (!data.running && data.reason)
      ? "ws-warning" : "";
    item("Passive inputs", "Board feeds " + data.boards + " · detector links " + data.supported);
    item("Position", data.position ? data.sure ? "Usable · trusted" : "Usable · uncertain"
      : "No usable fix", !data.position);
    item("Permission", context.registry.reason(prefix + "start", context) ||
      (data.running ? "No further start approved" :
        "Each start needs local confirmation. Previous reports grant no access."));
    item("Alert categories", data.categories.join(", ") || "None");
    item("Confidence", "Show from " + data.display + " · alert from " + data.notice);
    item("Survey sound", (data.tones ? "Tones on · " + data.volume : "Tones off") +
      " · " + data.muted + " muted categories");
    item(data.stopped ? "Last local alert log" : "Local alert log",
      "alerts/recon/" + (data.record || "survey_….jsonl") +
      " · redacted · written on qualifying reports");
    if (!data.record) {
      item("Counting limit", data.limit + " distinct device addresses per survey");
    } else {
      item(data.running ? "Survey owns" : "Survey used",
        (data.feedLost ? "Board feed lost. Check Inventory." : "Board feeds " + data.observers) +
        " · detector links " + data.links, data.feedLost);
      item("Reports", data.observations + " processed · " + data.reports + " from detectors" +
        (data.issues ? " · gaps or processing errors" : ""), data.issues);
      item("Distinct device addresses", (data.limited ? "At least " : "") + data.distinct +
        " · limit " + data.limit + " · " + data.retired + " rows retired. " +
        "Detector reports alone cannot identify devices.", data.limited);
      item("Log entries", data.logged + " saved · " + (data.low + data.errors) +
        " missed · " + data.low + " low space · " + data.errors + " write errors" +
        (data.low || data.errors ? ". Check free space and folder access." : ""),
        data.low || data.errors);
    }
    sync();
  }

  root.closest("#document").addEventListener("result", ({detail}) => {
    if (detail?.kind === "surveySession" && detail === context.document.result) show(detail);
  }, {signal: life.signal});

  async function run(key) {
    if (pending || buttons[key].disabled) return;
    const id = prefix + key;
    const ticket = pending = {};
    sync();
    try {
      const reply = await context.attempt(id, context.requests[id]);
      if (pending !== ticket) return;
      if (reply.result?.kind === "surveyReceipt") {
        view = null;
        summary.replaceChildren();
        status.textContent = reply.result.stopped ? "Survey stopped. Report inputs released."
          : "Stop unconfirmed. Check again locally.";
        return;
      }
      if (reply.state === "done") return;
      if (reply.state === "unknown" || key === "check") {
        view = null;
        summary.replaceChildren();
        status.textContent = "Survey state unknown. Check local access and try again.";
      } else status.textContent = "Cancelled or refused. Check survey before retrying.";
    } catch {
      if (pending === ticket) status.textContent = "Survey state unknown. Check survey again.";
    } finally {
      if (pending === ticket) {
        pending = null;
        sync();
        (buttons[key].disabled ? buttons.check : buttons[key]).focus();
      }
    }
  }

  function reset() {
    unwatch?.();
    if (pending) context.emit("cancelConfirmation");
    if (context) for (const key of Object.keys(buttons)) context.requests[prefix + key] = undefined;
    view = pending = null;
    summary.replaceChildren();
  }

  function update(next) {
    reset();
    context = next;
    sync();
    status.textContent = buttons.check.title || "Check survey to review inputs or follow a running survey.";
    let previous;
    unwatch = context.live.watch(({boards}) => {
      const connected = boards.filter(b => b.connected && b.firmware === "dragon-detector").length;
      if (previous === connected) return;
      previous = connected;
      notice.textContent = connected ? "Detector connected. Check survey for support and reports."
        : "No detector connected.";
    });
  }

  update(initial);
  return {update, unmount() {
    life.abort();
    reset();
    root.replaceChildren();
  }};
});
