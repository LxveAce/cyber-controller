"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-receiver-diagnostics", (root, initial) => {
  const read = "receivers.diagnostics";
  const replace = read + ".replace";
  const reset = read + ".reset";
  const life = new AbortController();
  const page = root.closest("#document");
  let context, blocked, shown, writing = false, ticket = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.className = "receivers";
  root.dataset.workspace = "";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Receiver diagnostics");
  const bar = add(root, "div", "", "rx-bar");
  const choose = add(add(bar, "label", "Cached receiver "), "select");
  const refresh = add(bar, "button", "Review cached reports");
  const details = add(root, "div");
  const actions = add(root, "div", "", "rx-actions");
  const save = add(actions, "button", "Replace correction · WRITES", "ws-warning");
  const clear = add(actions, "button", "Reset to 0 ppm · WRITES", "ws-warning");
  const status = add(root, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const buttons = new Map([[read, refresh], [replace, save], [reset, clear]]);

  function control(id, reason, request) {
    const button = buttons.get(id);
    button.title = reason || "";
    button.disabled = !!reason;
    if (reason) delete context.requests[id];
    else context.requests[id] = request;
  }

  function disable(reason) {
    control(replace, reason);
    control(reset, reason);
  }

  function show(row) {
    shown = row;
    details.replaceChildren();
    choose.replaceChildren();
    add(choose, "option", "Choose a receiver").value = "";
    for (const key of row.receivers) add(choose, "option", key).value = key;
    choose.value = row.receiver || "";
    choose.disabled = !row.receivers.length;
    control(read, "", {receiver: choose.value});
    if (!row.receiver) {
      status.textContent = row.receivers.length ? "Choose a receiver to review its correction." :
        "No cached reports or corrections. Review again after a receiver check.";
      disable(status.textContent);
      return;
    }

    const line = text => add(details, "p", text, "rx-result");
    const check = row.check;
    line(!check ? "Self-check unknown" : "Self-check " + (check.ok ? "Passed" : "Failed") +
      " · " + check.detail + (check.sample_loss == null ? "" : " · Sample loss " + check.sample_loss) +
      " · " + new Date(check.at * 1000).toLocaleString());
    if (row.current != null) {
      line("Current " + row.current + " ppm" + (row.run_only ? " · Temporary for this session" : ""));
      if (row.readings != null) {
        line((row.estimate == null ? "Estimate unknown" : "Estimate " + row.estimate + " ppm") +
          " · " + row.readings + " readings · " + row.age + " s old at review");
      }
    }
    if (row.reason) line(row.reason);
    const lock = context.document?.readOnly ? "Saved files are read only." :
      context.role !== "operator" ? "Only an operator can change corrections." : "";
    const selection = {receiver: row.receiver, current: row.current, report: row.report};
    control(replace, lock || context.registry.reason(replace, context) || row.reason,
      {...selection, ppm: row.estimate});
    control(reset, lock || context.registry.reason(reset, context) ||
      (row.current == null ? row.reason : row.current === 0 ? "Already at 0 ppm." : ""),
      {...selection, ppm: 0});
    status.textContent = row.changed ? (row.run_only ? "Temporary until the app closes. Current " :
      "Saved ") + row.current + " ppm for " + row.receiver + "." :
      lock || "Review a change or keep the current value by cancelling.";
  }

  async function run(id) {
    const current = ++ticket;
    const request = context.requests[id];
    const opener = root.ownerDocument.activeElement;
    writing = id !== read;
    refresh.disabled = true;
    choose.disabled = writing || choose.options.length < 2;
    disable("Review in progress.");
    status.textContent = id === read ? "Reading cached reports…" : "Review the correction…";
    if (id === read) details.replaceChildren();
    let answer;
    try {
      answer = await context.attempt(id, request);
    } catch {
      answer = null;
    }
    if (current !== ticket) return;
    writing = false;
    if (answer?.state === "done" && answer.result?.kind === "receiverDiagnostics" &&
        (answer.result.receiver || "") === request.receiver) {
      show(answer.result);
    } else {
      refresh.disabled = false;
      choose.disabled = choose.options.length < 2;
      status.textContent = (answer?.state === "refused" ? "Cancelled or refused. " :
        "Correction unknown. ") + "Review cached reports again.";
      disable(status.textContent);
    }
    if (root.ownerDocument.activeElement === root.ownerDocument.body && root.contains(opener)) {
      (opener.disabled ? refresh : opener).focus();
    }
  }

  for (const [id, button] of buttons) {
    button.type = "button";
    button.addEventListener("click", () => run(id), {signal: life.signal});
  }
  function select(receiver) {
    context.requests[read] = {receiver};
    run(read);
  }

  choose.addEventListener("change", () => select(choose.value), {signal: life.signal});
  page.addEventListener("reviewReceiver", ({detail}) => {
    if (blocked || writing) return;
    choose.value = detail;
    select(detail);
    details.tabIndex = -1;
    details.focus({preventScroll: true});
    root.closest("section").scrollIntoView({block: "start"});
  }, {signal: life.signal});
  page.addEventListener("result", ({detail}) => {
    if (blocked || refresh.disabled || detail?.kind !== "receiverDiagnostics" ||
        (detail.receiver || "") !== context.requests[read]?.receiver) return;
    // A menu read can arrive after this panel has already saved a different report.
    if (!detail.changed && shown?.receiver && detail.report !== shown.report) run(read);
    else show(detail);
  }, {signal: life.signal});
  page.addEventListener("workspaceCommandUnknown", ({detail}) => {
    if (blocked || (detail !== replace && detail !== reset)) return;
    select(choose.value);
  }, {signal: life.signal});

  function update(next) {
    ++ticket;
    context = next;
    writing = false;
    shown = null;
    root.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.stale || next.connected === false ?
      "Reconnect to review cached reports." : next.registry.reason(read, next);
    details.replaceChildren();
    choose.replaceChildren();
    choose.disabled = true;
    status.textContent = blocked || "Review saved corrections and cached checks without probing receivers.";
    control(read, blocked, {receiver: ""});
    disable(status.textContent);
  }

  update(initial);
  return {update, unmount() {
    ++ticket;
    life.abort();
    for (const id of buttons.keys()) delete context.requests[id];
    root.replaceChildren();
  }};
});
