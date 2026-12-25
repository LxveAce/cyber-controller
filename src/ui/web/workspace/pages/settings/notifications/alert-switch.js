"use strict";

WorkspaceRoutes.registerExtension("notifications", "alert-switch", (root, initial) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const read = "driveNotices.read";
  const apply = "driveNotices.apply";
  const modes = {
    all: "Local and external detector notices",
    local: "Local notices only",
    paused: "Pause all notices and keep evidence"
  };
  let context = initial;
  let snapshot;
  let busy = false;

  function add(parent, tag, text, className = "") {
    const el = doc.createElement(tag);
    el.className = className;
    el.textContent = text;
    parent.append(el);
    return el;
  }

  const panel = add(root, "section", "", "notifications");
  panel.setAttribute("aria-label", "Live drive notices");
  const fields = add(panel, "div", "", "notice-fields");
  const line = add(fields, "div", "", "notice-line");
  const check = add(line, "button", "Check live notices");
  const choice = add(add(line, "label", "Notice delivery"), "select", "");
  choice.setAttribute("aria-label", "Notice delivery");
  add(choice, "option", "Choose delivery").value = "";
  for (const [value, label] of Object.entries(modes)) add(choice, "option", label).value = value;
  const change = add(line, "button", "Change live notices · WRITES");
  check.type = change.type = "button";
  const status = add(fields, "p", "", "ws-status");
  status.setAttribute("role", "status");
  status.setAttribute("aria-label", "Live notice status");
  const current = add(fields, "p", "");
  const totals = add(fields, "p", "");
  add(fields, "p", "Changes start with the next item the watch processes. Recording continues. " +
    "The next drive uses saved preferences. Restoring notices does not replay earlier reports.", "ws-secondary");

  function sync() {
    const reason = context.registry.reason(read, context);
    check.disabled = busy || !!reason;
    check.title = reason || "";
    choice.disabled = busy || !snapshot;
    const problem = context.registry.reason(apply, context) ||
      (!snapshot && "Check live notices first.") || (!choice.value && "Choose delivery.") ||
      (choice.value === snapshot?.mode && "Already in effect.");
    change.disabled = busy || !!problem;
    change.title = problem || "";
    if (check.disabled) delete context.requests[read];
    else context.requests[read] = {};
    if (change.disabled) delete context.requests[apply];
    else context.requests[apply] = {stamp: snapshot.stamp, mode: choice.value};
  }

  function reset(message) {
    snapshot = null;
    choice.value = "";
    current.textContent = totals.textContent = "";
    status.textContent = message;
    sync();
  }

  function show(data) {
    if (data.reason) return reset(data.reason);
    snapshot = data;
    choice.value = data.mode === "off" ? "" : data.mode;
    status.textContent = "Recording " + data.recording + " · " + ({
      all: "Local and external detector notices enabled.",
      local: "External detector notices detached by choice. Local notices enabled.",
      paused: "All notices paused by choice. Matching evidence continues.",
      off: "Drive alerts and alert evidence disabled in the starting preferences."
    })[data.mode];
    current.textContent = data.observations + " observations · " + data.notices + " recorded alerts · " +
      data.saved + " evidence records saved during this run" + (data.quiet_hours_until ?
        " · Quiet hours on until " + data.quiet_hours_until.replace("T", " ") :
        data.quiet ? " · Quiet mode on" : "");
    totals.textContent = data.dropped + " dropped · " + data.errors + " watch errors including " +
      data.missed + " missed evidence records";
    sync();
  }

  async function run(id) {
    const owner = context;
    const request = owner.requests[id];
    if (!request || busy) return;
    const opener = doc.activeElement;
    busy = true;
    sync();
    const reply = await owner.attempt(id, request);
    if (life.signal.aborted || owner !== context) return;
    busy = false;
    if (reply.state !== "done") {
      reset(reply.state === "unknown" ? "Outcome unknown. Check live notices before retrying." :
        "Cancelled or refused. Check live notices again.");
    } else sync();
    if (doc.activeElement === doc.body) (opener?.isConnected && !opener.disabled ? opener : check).focus();
  }

  check.onclick = () => run(read);
  change.onclick = () => run(apply);
  choice.onchange = () => {
    if (busy) context.emit("cancelConfirmation");
    sync();
    if (snapshot && choice.value === snapshot.mode) show(snapshot);
    else status.textContent = "Pending choice. Review the change to apply it to this drive.";
  };
  doc.getElementById("document").addEventListener("result", ({detail}) => {
    if (detail?.kind === "liveNotices") show(detail);
  }, {signal: life.signal});
  reset("Check live notices to see the current recording.");
  return {
    update(next) {
      context = next;
      busy = false;
      reset("Workspace changed. Check live notices again.");
    },
    unmount() {
      life.abort();
      delete context.requests[read];
      delete context.requests[apply];
      panel.remove();
    }
  };
});
