"use strict";

WorkspaceRoutes.registerExtension("receivers", "parity-receiver-handoff", (root, initial) => {
  const read = "receivers.drive.check";
  const start = "receivers.drive.start";
  const stop = "receivers.drive.cancel";
  const life = new AbortController();
  const {signal} = life;
  let context, blocked, waiting, current;
  let ticket = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.className = "receivers";
  root.dataset.workspace = "";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Receiver drive");
  const choices = add(root, "div", "", "rx-actions");

  function option(label) {
    const input = add(add(choices, "label", label), "input");
    input.type = "checkbox";
    input.addEventListener("change", edit, {signal});
    return input;
  }

  const mesh = option("Mesh");
  const aircraft = option("Include aircraft when an RTL-SDR becomes available");
  mesh.checked = true;
  const bar = add(root, "div", "", "rx-bar");
  const check = add(bar, "button", "Check drive sources");
  const request = add(bar, "button", "", "ws-warning");
  const cancel = add(bar, "button", "Cancel receiver drive");
  const status = add(root, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const detail = add(root, "p", "", "rx-result");
  for (const button of [check, request, cancel]) button.type = "button";

  function inputs() {
    return {mesh: mesh.checked, aircraft: aircraft.checked};
  }

  function names(data) {
    return [data.mesh && "Mesh", data.aircraft && "Aircraft"].filter(Boolean).join(" + ");
  }

  function controls() {
    const data = context.requests;
    data[read] = inputs();
    const retry = waiting && current?.state === "ready" && waiting.scope === current.scope;
    request.textContent = "Request receiver drive" + (retry ? " · Retry" : "") + " · WRITES";
    request.disabled = !!blocked || !current || !!current.reason || !!context.registry.reason(start, context);
    cancel.disabled = !!blocked || !(current?.record || waiting) || !!context.registry.reason(stop, context);
    if (request.disabled) delete data[start];
    else data[start] = {...inputs(), scope: current.scope, generation: current.generation};
    if (cancel.disabled) delete data[stop];
    else data[stop] = {generation: waiting?.generation ?? current.generation};
  }

  function edit() {
    ++ticket;
    current = current?.record ? {...current, reason: "Inputs edited."} : null;
    status.textContent = blocked || "Check the new sources before confirming.";
    detail.textContent = waiting ? "Waiting choice · " + names(waiting) : "";
    controls();
  }

  function show(data) {
    current = data;
    if (data.queued) waiting = data;
    if (waiting && waiting.generation !== data.generation) waiting = null;
    const info = [];
    if (data.aircraft) info.push("RTL-SDRs in last inventory · " + data.receivers);
    if (data.mesh && data.region) info.push("Mesh region · " + data.region);
    if (data.record) info.push("Recording · " + data.record);
    if (data.progress.aircraft) info.push("Aircraft · " + data.progress.aircraft);
    if (data.progress.planes != null) info.push("Aircraft recorded · " + data.progress.planes);
    if (data.progress.mesh) info.push("Mesh · " + data.progress.mesh);
    if (waiting) info.push("Waiting choice · " + names(waiting));
    detail.textContent = info.join(" · ");
    if (data.state === "running") {
      status.textContent = data.record ? "Recording locally. Cancel to stop and keep the recording." : data.reason;
    } else if (data.reason) {
      status.textContent = data.reason;
    } else if (data.state === "releasing") {
      status.textContent = "Waiting for receiver release. Check again before retrying. " +
        (waiting ? "Closing this screen cancels the restart." : "You can confirm a waiting choice.");
    } else if (waiting) {
      status.textContent = waiting.scope === data.scope ? "Receiver released. Retry to start." :
        "Sources changed. Review and confirm the new choice.";
    } else {
      status.textContent = "Ready for review · " + names(data);
    }
    controls();
  }

  async function run(id) {
    const data = context.requests[id];
    if (!data || blocked) return;
    const mine = ++ticket;
    status.textContent = id === read ? "Checking sources…" :
      id === stop ? "Cancelling. Waiting for release…" : "Review the receiver drive.";
    if (id === stop) cancel.disabled = true;
    request.disabled = true;
    const reply = await context.attempt(id, data);
    if (mine !== ticket) return;
    if (reply.state !== "done") {
      current = null;
      controls();
      status.textContent = reply.state === "refused" ?
        "Cancelled or refused. Check drive sources again." : "State unknown. Check drive sources again.";
      return;
    }
    if (id === stop) {
      waiting = current = null;
      controls();
      status.textContent = reply.result.saved ? "Recording stopped and saved locally." :
        "Request cancelled. Check drive sources for the current state.";
      detail.textContent = reply.result.releasing ?
        "Receiver release pending. Check drive sources before starting again." : "";
    } else show(reply.result);
  }

  check.addEventListener("click", () => run(read), {signal});
  request.addEventListener("click", () => run(start), {signal});
  cancel.addEventListener("click", () => run(stop), {signal});
  root.ownerDocument.addEventListener("stopRequested", () => {
    waiting = current = null;
    edit();
  }, {signal});

  function update(next) {
    context = next;
    waiting = current = null;
    root.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.stale || next.connected === false ?
      "Reconnect to check drive sources." : next.registry.reason(read, next);
    check.disabled = mesh.disabled = aircraft.disabled = !!blocked;
    edit();
    if (!blocked) status.textContent = "Choose sources and check availability. Recordings stay on this computer.";
  }

  update(initial);
  return {update, unmount() {
    ++ticket;
    waiting = current = null;
    life.abort();
    for (const id of [read, start, stop]) delete context.requests[id];
    root.replaceChildren();
  }};
});
