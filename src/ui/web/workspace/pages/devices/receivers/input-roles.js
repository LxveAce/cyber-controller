"use strict";

WorkspaceRoutes.registerExtension("receivers", "input-roles", (root, context) => {
  const read = "receivers.reviewRoles";
  const write = "receivers.saveRoles";
  const life = new AbortController();
  const {signal} = life;
  let previous, download, blocked, locked, pending;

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
  root.setAttribute("aria-label", "Survey input roles");
  add(root, "h2", "Survey input roles");
  add(root, "p", "Review the last adapter checks and replay synthetic data. " +
    "No adapters are claimed or restarted.", "rx-result ws-secondary");
  const bar = add(root, "div", "", "rx-actions");
  const plan = add(add(bar, "label", "Listener plan "), "select");
  add(plan, "option", "Saved plan").value = "saved";
  add(plan, "option", "Balanced").value = "balanced";
  add(plan, "option", "Flock").value = "flock";
  const adapter = add(add(bar, "label", "Optional adapter "), "select");
  add(adapter, "option", "Saved adapter").value = "saved";
  add(adapter, "option", "Automatic").value = "auto";
  const data = add(root, "div", "", "rx-actions");
  const samples = add(add(data, "label", "Synthetic observations "), "textarea");
  samples.maxLength = 16384;
  samples.placeholder = "beacon 10 1 2412 -55";
  const load = add(add(data, "label", "CPU samples "), "input");
  load.placeholder = "8 35 10";
  add(root, "p", "Optional replay accepts up to 128 lines. Enter beacon or response, " +
    "seconds, sample number (1 to 65535), MHz and dBm. Separate fields with spaces. " +
    "Use up to 16 CPU percentages, one per interval.", "rx-result ws-secondary");
  const actions = add(root, "div", "", "rx-actions");
  const review = add(actions, "button", "Review input roles");
  const save = add(actions, "button", "Save listener choices · WRITES");
  review.type = save.type = "button";
  const status = add(root, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const details = add(root, "div");

  function fact(label, text) {
    const row = add(details, "div", "", "rx-fact");
    add(row, "span", label, "ws-secondary");
    add(row, "span", text);
  }

  function clear() {
    if (download) URL.revokeObjectURL(download);
    download = null;
    details.replaceChildren();
    delete context.requests[write];
  }

  function controls() {
    review.disabled = samples.disabled = load.disabled = !!(blocked || pending);
    plan.disabled = adapter.disabled = !!(blocked || pending || locked);
    plan.title = adapter.title = blocked || locked || "";
    save.disabled = !!(blocked || pending || !context.requests[write]);
  }

  function draft() {
    clear();
    context.requests[read] = {plan: plan.value, adapter: adapter.value,
      samples: samples.value, load: load.value};
    save.title = "Review your choices before saving.";
    status.textContent = blocked || locked || save.title;
    controls();
  }

  function show(report) {
    clear();
    locked = report.lock;
    const names = Object.keys(report.reasons);
    const chosen = report.draft.adapter;
    adapter.replaceChildren();
    add(adapter, "option", "Automatic").value = "auto";
    for (const name of names) add(adapter, "option", name).value = name;
    if (chosen !== "auto" && !names.includes(chosen)) {
      add(adapter, "option", chosen + " (missing)").value = chosen;
    }
    adapter.value = chosen;
    plan.value = report.draft.plan;
    context.requests[read] = {...context.requests[read], ...report.draft};

    fact("Saved choices", report.saved.plan + " · " + report.saved.adapter);
    if (report.saved.plan !== plan.value || report.saved.adapter !== chosen) {
      fact("Pending changes", plan.value + " · " + chosen + ". Nothing queued.");
    }
    if (previous) {
      const removed = previous.filter(name => !names.includes(name));
      const added = names.filter(name => !previous.includes(name));
      if (removed.length) fact("Removed", removed.join(", "));
      if (added.length) fact("Added", added.join(", "));
    }
    previous = names;
    if (!names.length) fact("Inventory", "No adapters recorded. Check adapter inventory first.");
    for (const name of names) fact(name, report.reasons[name]);
    const helper = report.helper;
    fact("Sweep source", (helper.connected ? "Local helper" : "Direct desktop") +
      " · Helper " + helper.state + " · Desktop supports " + helper.desktop.join(", "));
    fact("Temporary tuning", (report.tuning.requested ? "Requested" : "Off") +
      " · Unavailable. " + report.tuning.reason);
    fact("Replay", report.work.length + " optional readers · Capacity " + report.capacity +
      " · Load reduction level " + report.level);
    for (const row of report.work) {
      fact(row.interface, row.steps + " steps across " + row.bands.join(", ") + " GHz");
    }
    if (report.lost.length) fact("Lost coverage", report.lost.join(", ") + " GHz in the optional plan.");
    const survey = report.survey;
    fact("Synthetic survey", survey.records.length + " accepted · " + survey.omitted + " omitted");
    if (survey.records.length) {
      download = URL.createObjectURL(new Blob([JSON.stringify(survey, null, 2)],
        {type: "application/json"}));
      const link = add(add(details, "div", "", "rx-actions"), "a", "Download survey report");
      link.download = "synthetic-survey.json";
      link.href = download;
    }
    const reason = report.problem || (context.document?.readOnly && "Saved files are read only.") ||
      context.registry.reason(write, context);
    if (!reason) context.requests[write] = {...report.draft, snapshot: report.snapshot};
    save.title = reason || "";
    status.textContent = "Review complete. " + (reason || "Save to use these choices in future surveys.");
    controls();
  }

  async function run(id) {
    const ticket = pending = {};
    controls();
    status.textContent = id === read ? "Checking recorded inputs…" : "Review the changes.";
    const answer = await context.attempt(id, context.requests[id]);
    if (signal.aborted || pending !== ticket) return;
    pending = null;
    if (answer.state !== "done") {
      clear();
      status.textContent = answer.state === "refused" ?
        "Cancelled or refused. Check the inputs and review again." :
        "Result unknown. Review the saved choices again.";
    }
    controls();
  }

  root.closest("#document").addEventListener("result", ({detail}) => {
    if (blocked) return;
    if (detail?.kind === "inputRoles") show(detail);
    if (detail?.kind === "listenerChoices") {
      clear();
      status.textContent = (detail.written ? "Choices saved. " : "Choices apply until exit. ") +
        detail.saved.plan + " · " + detail.saved.adapter + ". No reader started.";
      controls();
    }
  }, {signal});
  for (const node of [plan, adapter, samples, load]) {
    node.addEventListener("input", () => {
      context.emit("cancelConfirmation");
      draft();
    }, {signal});
  }
  review.addEventListener("click", () => run(read), {signal});
  save.addEventListener("click", () => run(write), {signal});

  function update(next) {
    context = next;
    pending = null;
    root.dataset.theme = root.closest("[data-theme]")?.dataset.theme || "dark";
    blocked = next.denied ? "Access denied." : next.stale || next.connected === false ?
      "Reconnect to review inputs." : next.registry.reason(read, next);
    draft();
  }

  update(context);
  return {update, unmount() {
    life.abort();
    clear();
    delete context.requests[read];
    root.replaceChildren();
  }};
});
