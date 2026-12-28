"use strict";

WorkspaceRoutes.registerExtension("receivers", "receiver-checks", (root, initial) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  const prefix = "receivers.checks.";
  const find = prefix + "find", start = prefix + "start";
  const progress = prefix + "progress", stop = prefix + "stop";
  let context, ticket, state, generation = 0;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.className = "receivers";
  root.dataset.workspace = "";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Receiver checks");
  const bar = add(root, "div", "", "rx-bar");
  const discover = add(bar, "button", "Find receivers for checks");
  const receiver = add(add(bar, "label", "Receiver to check "), "select");
  const type = add(add(bar, "label", "Diagnostic type "), "select");
  add(type, "option", "Health and sample loss").value = "health";
  const clock = add(type, "option", "Clock error");
  clock.value = "clock";
  const actions = add(root, "div", "", "rx-actions");
  const line = add(add(actions, "label", "Diagnostic request "), "input");
  const run = add(actions, "button", "Run receiver check");
  const halt = add(actions, "button", "Stop receiver check");
  const read = add(actions, "button", "Read diagnostic progress");
  const status = add(root, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const health = add(root, "p", "", "rx-result");
  const estimate = add(root, "p", "", "rx-result");
  const review = add(estimate, "button", "Review this correction");
  review.type = "button";
  review.addEventListener("click", () => {
    root.closest("#document").dispatchEvent(new CustomEvent("reviewReceiver", {detail: review.value}));
  }, {signal});
  const buttons = new Map([[find, discover], [start, run], [stop, halt], [progress, read]]);

  function control(id, reason, data) {
    const button = buttons.get(id);
    button.disabled = !!reason;
    button.title = reason || "";
    if (reason) delete context.requests[id];
    else context.requests[id] = data;
  }

  function draft() {
    clock.disabled = receiver.selectedOptions[0]?.dataset.clock !== "true";
    if (clock.disabled) type.value = "health";
    const request = {ticket, receiver: receiver.value, check: type.value};
    line.value = receiver.value ? JSON.stringify(request) : "";
    line.disabled = type.disabled = !receiver.value;
    control(start, receiver.value ? "" : "Choose an available receiver.", request);
  }

  function edit() {
    let data;
    try { data = JSON.parse(line.value); } catch { data = null; }
    const valid = data && typeof data === "object" && typeof data.receiver === "string" &&
      typeof data.ticket === "string" && ["health", "clock"].includes(data.check) &&
      Object.keys(data).length === 3;
    control(start, valid ? "" : "Enter a receiver, check and ticket as JSON.", data);
    status.textContent = valid ? "Custom request. Review it before running." : run.title;
  }

  function results(row) {
    review.hidden = !row.clock?.ok || row.cancelled || !!row.message ||
      !["ready", "released"].includes(row.state);
    if (!review.hidden) review.value = row.clock.receiver;
    const label = report => report.receiver + " · " + new Date(report.at * 1000).toLocaleString();
    if (row.health) {
      const report = row.health;
      const loss = report.sample_loss == null ? "Sample loss unknown" :
        "Sample loss " + report.sample_loss + " bytes";
      health.textContent = "Last health check · " + label(report) +
        (report.ok ? " · Passed · " : " · Failed · ") + report.detail + " · " + loss;
    }
    if (row.clock) {
      const report = row.clock;
      const result = report.ok ? "Estimate " + report.ppm_pending + " ppm" :
        "Estimate rejected. " + report.detail;
      estimate.textContent = "Last clock check · " + label(report) + " · " + result +
        " · " + report.readings + " readings · Applied at measurement " + report.ppm_applied +
        " ppm. No correction changed.";
      estimate.append(" ", review);
    }
  }

  function lock(reason) {
    receiver.disabled = type.disabled = line.disabled = true;
    for (const id of buttons.keys()) control(id, reason);
  }

  function show(row) {
    if (row?.kind !== "receiverCheck" || (!row.devices && row.ticket !== ticket)) return;
    ++generation;
    state = row.state;
    ticket = row.ticket;
    results(row);
    if (state === "ready") {
      lock("Choose an available receiver.");
      control(find, "", {});
      if (!row.devices) {
        status.textContent = "No check started. Find receivers again.";
        return;
      }
      receiver.replaceChildren();
      add(receiver, "option", "Choose a receiver").value = "";
      for (const device of row.devices) {
        const reason = !device.stable ? "Identity uncertain" : device.busy ? "In use" : "";
        const option = add(receiver, "option", device.key + " · Index " + device.index +
          (reason ? " · " + reason : ""));
        option.value = device.key;
        option.dataset.clock = String(device.clock);
        option.disabled = !!reason;
      }
      receiver.disabled = !row.devices.length;
      status.textContent = row.devices.length ? "Choose an idle receiver with a stable identity." :
        "No receivers found. Check the connection and try again.";
      draft();
      return;
    }
    lock("Wait for receiver release.");
    if (state === "released") {
      status.textContent = (row.cancelled ? "Cancelled. " : row.message ? row.message + " " : "") +
        "Release confirmed. Find receivers to run another check.";
      control(find, "", {});
    } else if (state === "unknown") {
      status.textContent = row.message;
    } else {
      status.textContent = state === "stopping" ? "Stopping. Waiting for receiver release." :
        row.readings ? "Measuring · " + row.readings + " readings · Latest " + row.latest +
          " ppm. Stability pending." : "Checking receiver…";
      control(stop, state === "stopping" ? "Stop requested." : "", {ticket});
      control(progress, "", {ticket, after: -1});
      follow(row.readings);
    }
  }

  async function follow(after) {
    const current = generation;
    const answer = await context.attempt(progress, {ticket, after});
    if (current === generation && answer.state !== "done") {
      status.textContent = "Progress interrupted. Read diagnostic progress or stop the check.";
    }
  }

  async function submit(id) {
    const request = context.requests[id];
    const current = ++generation;
    if (id === find || id === start) {
      review.hidden = true;
      lock("Request pending.");
      state = id === start ? "starting" : "finding";
      status.textContent = id === start ? "Starting check…" : "Finding receivers…";
      if (id === start) control(stop, "", {ticket});
    }
    const outcome = await context.attempt(id, request);
    if (current !== generation || outcome.state === "done") return;
    status.textContent = "Request refused or interrupted. Check the workspace message.";
    if (state === "finding" || state === "starting") {
      control(find, "", {});
      if (state === "starting") control(progress, "", {ticket, after: -1});
    }
  }

  for (const [id, button] of buttons) {
    button.type = "button";
    button.addEventListener("click", () => submit(id), {signal});
  }
  receiver.addEventListener("change", draft, {signal});
  type.addEventListener("change", draft, {signal});
  line.addEventListener("input", edit, {signal});
  root.closest("#document").addEventListener("result", event => show(event.detail), {signal});

  function leave() {
    ++generation;
    if (!ticket || !["ready", "starting", "running", "stopping"].includes(state)) return;
    const leaving = ticket;
    context.stopOnLeave(stop, {ticket}, result => result?.ticket === leaving &&
      (result.state === "released" || result.cancelled === true));
  }

  function update(next) {
    leave();
    context = next;
    ticket = null;
    state = "idle";
    root.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    receiver.replaceChildren();
    review.hidden = true;
    health.textContent = estimate.textContent = line.value = "";
    const blocked = next.document.readOnly ? "Saved files are read only." :
      next.denied || next.stale || next.connected === false ? "Reconnect to check receivers." :
        next.registry.reason(find, next);
    status.textContent = blocked || "Find receivers to check health or measure clock error.";
    lock(status.textContent);
    control(find, blocked, {});
  }

  update(initial);
  return {update, unmount() {
    leave();
    life.abort();
    for (const id of buttons.keys()) delete context.requests[id];
    root.replaceChildren();
  }};
});
