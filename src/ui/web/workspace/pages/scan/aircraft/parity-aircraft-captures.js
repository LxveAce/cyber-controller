"use strict";

WorkspaceRoutes.registerExtension("aircraft", "parity-aircraft-captures", (root, context) => {
  const life = new AbortController();
  const doc = root.ownerDocument;
  const controls = new Map();
  const states = {saved: "Saved", removed: "Removed", interrupted: "Interrupted"};
  const utc = stamp => new Date(stamp * 1000).toISOString().replace("T", " ");
  let snapshot, pending = false;

  function add(parent, tag, text, css) {
    const node = doc.createElement(tag);
    if (text) node.textContent = text;
    if (css) node.className = css;
    parent.append(node);
    return node;
  }

  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Aircraft captures");
  root.classList.add("air-captures");
  add(root, "style", `
    .air-captures { min-width: 0; overflow-wrap: anywhere; font-size: var(--ws-control-size); }
    .air-captures p { margin-block: var(--ws-gap-sm); }
    .air-captures .ac-tools, .air-captures label {
      display: flex; flex-wrap: wrap; align-items: center; gap: var(--ws-gap-sm);
    }
    .air-captures select { max-width: 100%; }
    .air-captures dl { margin-block: var(--ws-gap-sm); }
    .air-captures dl div {
      display: flex; flex-wrap: wrap; justify-content: space-between;
      gap: var(--ws-gap-xs); padding-block: var(--ws-gap-xs);
      border-bottom: var(--ws-divider-width) solid var(--ws-row-line);
    }
    .air-captures dd { margin: 0; }
    .air-captures [hidden] { display: none; }
  `);
  const tools = add(root, "div", "", "ac-tools");
  const order = add(add(tools, "label", "Recording time"), "select");
  order.setAttribute("aria-label", "Recording time");
  add(order, "option", "Newest first").value = "newest";
  add(order, "option", "Oldest first").value = "oldest";
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const progress = add(root, "div");
  const library = add(root, "div");
  const pick = add(add(library, "label", "Local capture"), "select");
  pick.setAttribute("aria-label", "Local capture");
  const preview = add(library, "dl");
  const changes = add(library, "div", "", "ac-tools");
  const recovered = add(root, "div");

  function command(parent, key) {
    const id = "aircraft." + key;
    const descriptor = context.registry.commands.find(item => item.id === id);
    if (!descriptor) return;
    const risk = descriptor.confirmation === "required" ? " · " + descriptor.dangerClass.join(", ") : "";
    const button = add(parent, "button", descriptor.label + risk, risk && "ws-danger");
    button.type = "button";
    button.onclick = () => send(id);
    controls.set(id, button);
  }

  command(tools, "captureList");
  command(tools, "recordTrack");
  command(tools, "finishTrack");
  command(changes, "salvageTrack");
  command(changes, "removeTrack");
  command(changes, "restoreTrack");

  function enable(key, data, reason) {
    const id = "aircraft." + key;
    const button = controls.get(id);
    if (!button) return;
    const why = context.registry.reason(id, context) || (!data && reason) || (pending && "Request pending.");
    button.disabled = Boolean(why);
    button.title = why || "";
    button.setAttribute("aria-description", why || "");
    if (data) context.requests[id] = data;
    else delete context.requests[id];
  }

  function select() {
    const item = snapshot?.items.find(row => row.key === pick.value);
    preview.replaceChildren();
    for (const file of item?.files || []) {
      const pair = add(preview, "div");
      add(pair, "dt", (file.type === "track" ? "Track CSV" : "Frames AVR") + " · " + file.name);
      add(pair, "dd", file.bytes + " bytes", "ws-data");
    }
    const selected = state => item?.state === state && {record: item.key};
    enable("salvageTrack", selected("interrupted"), "Select an interrupted capture.");
    enable("removeTrack", selected("saved"), "Select a saved capture.");
    enable("restoreTrack", selected("removed"), "Select a removed capture.");
    enable("captureList", {order: order.value});
    const session = snapshot?.input.session;
    const current = snapshot?.progress;
    enable("recordTrack", session && {session}, "Refresh while a viewer or drive is listening.");
    enable("finishTrack", current?.active && {record: current.record}, "No active workspace recording.");
    pick.disabled = pending || !item;
    order.disabled = pending || Boolean(context.registry.reason("aircraft.captureList", context));
  }

  function show({detail}) {
    if (detail?.kind !== "aircraftCaptures") return;
    snapshot = detail;
    const {input, progress: take, items} = detail;
    const previous = pick.value;
    pick.replaceChildren();
    for (const item of items.slice().sort((a, b) => (order.value === "oldest" ? 1 : -1) * (a.time - b.time))) {
      const types = item.files.map(file => file.type === "track" ? "CSV" : "AVR");
      add(pick, "option", states[item.state] + " · " + utc(item.time) + " · " + types.join(" + ") +
        " · " + item.key.slice(0, 8)).value = item.key;
    }
    if (items.some(item => item.key === previous)) pick.value = previous;
    library.hidden = !items.length;
    status.textContent = [detail.message, input.message, input.drive && "Drive listening.",
      items.length ? items.length + " local captures." : "No local captures."].filter(Boolean).join(" ");
    progress.replaceChildren();
    if (input.session || take?.active) {
      add(progress, "p", input.source + (input.raw ? " · Raw AVR available" :
        " · Live raw frames unsupported by this source") +
        (input.session ? " · Session " + input.session.slice(0, 8) : ""));
    }
    if (take) {
      const count = (n, label) => n + " " + label + (n === 1 ? "" : "s");
      const counts = row => count(row.points, "position") + ", " + count(row.frames, "frame");
      add(progress, "p", (take.active ? "Recording" : "Stopped") + " · " + utc(take.time) +
        " · " + take.bytes + " bytes · " + take.clock + (take.reason ? " · " + take.reason : ""),
        take.reason ? "ws-warning" : "");
      add(progress, "p", "Retained " + counts(take.retained) + " · New " + counts(take.added), "ws-data");
      if (take.active) add(progress, "p", "Refresh to check progress. Closing the receiver viewer finishes this capture.");
    }
    recovered.replaceChildren();
    for (const file of detail.recovered) {
      add(recovered, "p", file.name + " · " + file.rows + (file.rows === 1 ? " surviving row" : " surviving rows") + " · " + file.lost +
        " tail bytes excluded" + (file.saved ? " · Saved as " + file.saved : " · No output"));
    }
    select();
  }

  async function send(id) {
    if (pending || controls.get(id)?.disabled) return;
    pending = true;
    select();
    status.textContent = "Checking captures…";
    const reply = await context.attempt(id);
    if (life.signal.aborted) return;
    pending = false;
    if (reply.state !== "done") {
      status.textContent = reply.state === "unknown" ? "State unknown. Refresh captures." :
        "Cancelled or refused. Refresh captures to check the selection.";
    }
    select();
    const button = controls.get(id);
    (button?.disabled ? controls.get("aircraft.captureList") : button)?.focus();
  }

  function update(next) {
    context = next;
    snapshot = null;
    library.hidden = true;
    pick.replaceChildren();
    progress.replaceChildren();
    recovered.replaceChildren();
    status.textContent = context.registry.reason("aircraft.captureList", context) ||
      "Refresh to review local files or record from a listening viewer or drive.";
    select();
  }

  order.onchange = () => send("aircraft.captureList");
  pick.onchange = () => {
    context.emit("cancelConfirmation");
    select();
  };
  root.closest("#document").addEventListener("result", show, {signal: life.signal});
  update(context);
  return {
    update,
    unmount() {
      life.abort();
      for (const id of controls.keys()) delete context.requests[id];
      root.replaceChildren();
    }
  };
});
