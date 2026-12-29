"use strict";

WorkspaceRoutes.registerExtension("sharing", "parity-radio-file-sharing", (root, context) => {
  const list = "sharing.radioFiles";
  const review = "sharing.radioReview";
  const queue = "sharing.radioQueue";
  const host = root.closest("#document");
  const commands = new Map(context.registry.commands.map(item => [item.id, item]));
  const names = {wdgwars: "WDG Wars", wardrift: "Wardrift"};
  const states = {new: "No receipt", changed: "Different version", pending: "Pending", done: "Accepted",
    unconfirmed: "Answered without confirming",
    rejected: "Refused", duplicate: "Duplicate", retry: "Retry", auth: "Awaiting access",
    nothing: "Nothing to send", conflict: "Conflicting receipt", unknown: "Unknown"};
  let generation = 0;

  function add(parent, tag, text = "", style = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    if (style) node.className = style;
    if (tag === "p") node.style.margin = "0";
    if (tag === "label") Object.assign(node.style, {
      display: "grid", minInlineSize: "0", gap: "var(--ws-gap-xs)"
    });
    parent.append(node);
    return node;
  }

  const panel = add(root, "section");
  panel.dataset.workspace = "";
  Object.assign(panel.style, {
    display: "grid", gap: "var(--ws-gap-sm)", overflowWrap: "anywhere",
    fontSize: "var(--ws-control-size)", padding: "var(--ws-pane-inset)"
  });
  panel.setAttribute("aria-label", "Saved radio summaries");
  const bar = add(panel, "div");
  Object.assign(bar.style, {display: "flex", flexWrap: "wrap", alignItems: "end", gap: "var(--ws-gap-sm)"});
  const load = add(bar, "button", commands.get(list).label);
  const file = add(add(bar, "label", "Recording and summary"), "select");
  const destination = add(add(bar, "label", "Share with"), "select");
  for (const [value, name] of Object.entries(names)) add(destination, "option", name).value = value;
  const check = add(bar, "button", commands.get(review).label);
  add(panel, "p", "Only saved compressed summaries are listed. Viewer tracks, raw frames and CSV files stay local. " +
    "WiGLE does not accept these summaries.", "ws-secondary");
  const status = add(panel, "p");
  status.setAttribute("role", "status");
  const details = add(panel, "div");
  Object.assign(details.style, {display: "grid", gap: "var(--ws-gap-xs)"});
  const send = add(add(panel, "div"), "button",
    commands.get(queue).label + " · " + commands.get(queue).dangerClass.join(" · "));

  function reset(clearRaw = true) {
    ++generation;
    delete context.requests[queue];
    delete context.requests[review];
    send.hidden = true;
    details.replaceChildren();
    if (clearRaw && ["radioReview", "radioQueued", "radioFiles"].includes(context.document.result?.kind)) {
      host.querySelector("#work-raw").textContent = "";
    }
    check.disabled = !file.value;
    if (file.value) context.requests[review] = {summary: file.value, destination: destination.value};
  }

  function changed() {
    context.emit("cancelConfirmation");
    reset();
    status.textContent = file.value ? "Review this selection before sharing." : "List saved summaries first.";
  }

  function show({detail: result}) {
    if (result?.kind === "radioFiles") {
      file.replaceChildren();
      for (const [id, item] of Object.entries(result.summaries)) {
        add(file, "option", item.recording + " · " + item.family + " · " + id.slice(0, 8)).value = id;
      }
      file.disabled = !file.value;
      reset(false);
      status.textContent = file.value ? "Select a summary and destination to review." :
        "No saved summaries. Open a completed recording in Library.";
      return;
    }
    if (!["radioReview", "radioQueued"].includes(result?.kind) ||
        result.summary !== file.value || result.destination !== destination.value) return;
    delete context.requests[queue];
    send.hidden = true;
    details.replaceChildren();
    const drift = result.destination === "wardrift";
    const queued = result.kind === "radioQueued";
    add(details, "strong", result.family + " for " + names[result.destination] + " · " +
      result.eligible + " eligible · " + result.excluded + " excluded");
    add(details, "p", "SHA-256 " + result.sha256, "ws-data");
    if (result.family === "Aircraft") {
      add(details, "p", result.old + " older than 72 hours · " + result.undated + " undated · " +
        result.missing + " without positions. " + (drift ?
          "Wardrift recalculates observation ages for each batch of up to " + result.batchSize + "." :
          "WDG Wars receives the compressed summary intact."));
    } else if (drift) {
      add(details, "p", result.missing + " eligible without positions. Wardrift accepts up to " +
        result.batchSize + " nodes per batch. " +
        "Invalid identities or hearing times are excluded.");
    } else {
      add(details, "p", result.unplaced + " lack a node-reported position. WDG Wars requires valid coordinates, " +
        "identity and first contact time. Receiver locations are excluded.");
      const counts = result.counts;
      add(details, "p", counts ? counts.new + " new or merged · " + counts.seen + " already seen · " +
        counts.refused + " refused" : "Provider counts unknown.");
    }
    add(details, "p", "Data fields · " + (result.fields.join(", ") || "None"), "ws-secondary");
    add(details, "p", (queued ? "Before queueing · " : "") + (states[result.receipt] || "Unknown") +
      (drift ? " · " + (result.confirmed ?? "Unknown") + " confirmed · " +
        (result.remaining ?? "Unknown") + " unresolved" : ""));
    if (queued) {
      status.textContent = "Queued. Review again to check the provider receipt.";
      check.focus();
    } else {
      const reason = result.reason || context.registry.reason(queue, context);
      status.textContent = reason || "Check the destination and digest. Sharing can expose identifiers and locations.";
      if (!reason) {
        context.requests[queue] = {...context.requests[review], proof: result.proof};
        send.hidden = false;
      }
    }
  }

  async function submit(id) {
    if (id !== queue) reset();
    const ticket = generation;
    status.textContent = id === queue ? "Waiting for your decision." : "Checking saved summaries…";
    const outcome = await context.attempt(id);
    if (ticket !== generation || outcome.state === "done") return;
    reset();
    if (id === queue) check.focus();
    status.textContent = outcome.state === "unknown" ? "State unknown. Check receipts before retrying." :
      "Cancelled or refused. Review the selection again.";
  }

  function update(next) {
    context = next;
    panel.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    file.replaceChildren();
    file.disabled = true;
    reset();
    const reason = context.registry.reason(list, context);
    load.disabled = destination.disabled = !!reason;
    status.textContent = reason || "List saved summaries to start a local review.";
  }

  load.onclick = () => submit(list);
  check.onclick = () => submit(review);
  send.onclick = () => submit(queue);
  file.onchange = destination.onchange = changed;
  host.addEventListener("result", show);
  update(context);
  return {
    update,
    unmount() {
      reset(false);
      host.removeEventListener("result", show);
      load.onclick = check.onclick = send.onclick = file.onchange = destination.onchange = null;
      panel.remove();
    }
  };
});
