"use strict";

WorkspaceRoutes.registerExtension("inventory", "parity-home-status", (root, context) => {
  const id = "inventory.homeStatus";
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  const staleAfter = 60;
  let sample;
  let timer;
  let generation = 0;

  function add(parent, tag, text) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  add(root, "style", `
    .home-records { display: flex; flex-wrap: wrap; gap: var(--ws-gap-xs) var(--ws-gap-md); }
    .home-records details[open] { flex-basis: 100%; }
    .home-records summary { cursor: pointer; min-height: var(--control); color: var(--ws-focus); }
    .home-records p { margin: var(--ws-gap-xs) 0; }
  `);
  const tools = add(root, "div");
  tools.className = "dock-line";
  const limit = add(add(tools, "label", "Launcher history "), "select");
  for (const size of [20, 5]) add(limit, "option", "Latest " + size).value = size;
  const refresh = add(tools, "button", "Refresh home status");
  const setup = add(tools, "button", "Review Drive setup");
  refresh.type = setup.type = "button";
  const age = add(tools, "span");
  const message = add(tools, "span");
  message.setAttribute("role", "status");
  const records = add(root, "div");
  records.className = "home-records";
  records.setAttribute("role", "region");
  records.setAttribute("aria-label", "Status records");

  function section(title, count) {
    const body = add(records, "details");
    add(body, "summary", title + " · " + (count ?? "Unknown"));
    if (count == null) add(body, "p", "Unavailable. Refresh home status to try again.");
    return body;
  }

  function when(seconds) {
    return new Date(seconds * 1000).toLocaleString();
  }

  function show({drive, jobs, jobsComplete, receivers, uploads, freeBytes, faults, limit}) {
    records.replaceChildren();
    const recording = section("Drive recordings", drive && Number(drive.active));
    if (drive?.active) {
      const position = drive.positionAge == null ? "Position age unknown" :
        "Position at check · " + drive.positionAge + " s old";
      add(recording, "p", drive.id + " · " + drive.state + " · Started " + when(drive.started) +
        " · " + drive.stored + " rows stored · " + position);
    } else if (drive) add(recording, "p", "No Drive recording in progress.");

    const work = section("Jobs", jobsComplete ? jobs.length : jobs?.length ? jobs.length + "+" : null);
    if (jobsComplete && !jobs.length) add(work, "p", "No tracked background jobs.");
    jobs?.forEach((job, i) => add(work, "p", "Job " + (i + 1) + " · " + job.label +
      (job.mustFinish ? " · Must finish before closing" : "")));

    const radio = section("Receivers in use", receivers?.length);
    if (receivers?.length === 0) add(radio, "p", "No receiver reserved by this app.");
    receivers?.forEach((row, i) => add(radio, "p", [
      "Receiver " + (i + 1), row.kind, row.leases + (row.leases === 1 ? " lease" : " leases"),
      ...row.operations, row.stopping && "Stop requested"
    ].filter(Boolean).join(" · ")));

    const queue = section("Uploads", uploads && uploads.waiting.length + " waiting");
    if (uploads) {
      add(queue, "p", (uploads.mode === "auto" ? "Automatic" : "Manual") +
        (uploads.running ? " uploads" : " uploads · Idle"));
      for (const row of uploads.waiting) {
        const states = Object.entries(row.services).map(([name, state]) => name + " · " + state);
        add(queue, "p", ["File " + row.ref, ...states, row.ready ? "Queued" : "Queue again to send"]
          .join(" · "));
      }
    }

    const disk = section("Storage", freeBytes == null ? null :
      Math.floor(freeBytes / 1048576) + " MiB free");
    if (freeBytes != null) add(disk, "p", "Drive recording storage · " + freeBytes + " bytes free");

    const total = faults?.reduce((sum, group) => sum + group.times.length, 0);
    const log = section("Launcher faults", total);
    if (!faults) return;
    add(log, "p", "Up to " + limit + " recent log entries, grouped by stage and error.");
    if (!total) add(log, "p", "No launcher faults in the recent log.");
    for (const group of faults) {
      const stage = group.stage[0].toUpperCase() + group.stage.slice(1);
      const count = group.times.length;
      add(log, "strong", stage + " · " + count + (count === 1 ? " occurrence" : " occurrences"));
      add(log, "p", group.error + " · details withheld");
      add(log, "p", group.times.map(when).join(" · "));
    }
  }

  function updateAge() {
    clearTimeout(timer);
    setup.disabled = true;
    if (!sample) {
      age.textContent = "Age unknown";
      setup.title = "Refresh home status first.";
      return;
    }
    const seconds = Math.floor(Date.now() / 1000 - sample.observedAt);
    const stale = sample.stale || seconds < 0 || seconds >= staleAfter;
    age.textContent = (stale ? "Stale · " : "") +
      (seconds < 0 ? "Age unknown" : seconds + " s old") + " · " + when(sample.observedAt);
    age.className = stale ? "ws-warning" : "";
    setup.disabled = stale || refresh.disabled;
    setup.title = stale ? "Refresh home status first." : "Opens Drive without starting a recording.";
    if (!root.hidden) timer = setTimeout(updateAge, 1000);
  }

  function draft() {
    context.requests[id] = {limit: Number(limit.value)};
  }

  function display(result) {
    sample = result;
    message.textContent = "";
    show(result);
    updateAge();
  }

  async function load() {
    if (refresh.disabled) return;
    const ticket = ++generation;
    refresh.disabled = limit.disabled = setup.disabled = true;
    message.textContent = "Checking status…";
    const result = await context.invoke(id, context.requests[id]);
    if (ticket !== generation || signal.aborted) return;
    refresh.disabled = limit.disabled = false;
    if (root.hidden) return;
    if (result) return display(result);
    if (sample) sample = {...sample, stale: true};
    message.textContent = "Refresh failed. Check the workspace message and try again.";
    updateAge();
  }

  function update(next) {
    context = next;
    ++generation;
    const reason = context.registry.reason(id, context);
    refresh.disabled = limit.disabled = Boolean(reason);
    message.textContent = reason || "";
    records.replaceChildren();
    sample = null;
    draft();
    updateAge();
    if (!root.hidden) queueMicrotask(() => {
      if (next === context && !signal.aborted && !root.hidden) load();
    });
  }

  const visibility = new MutationObserver(() => {
    if (root.hidden) {
      clearTimeout(timer);
    } else {
      ++generation;
      refresh.disabled = limit.disabled = Boolean(context.registry.reason(id, context));
      load();
    }
  });
  visibility.observe(root, {attributes: true, attributeFilter: ["hidden"]});
  doc.getElementById("document").addEventListener("result", ({detail}) => {
    if (detail?.kind !== "homeStatus" || refresh.disabled) return;
    if (root.hidden) {
      context.emit("openDock", {pane: "extension-inventory--parity-home-status"});
      visibility.takeRecords();
    }
    display(detail);
  }, {signal});
  refresh.addEventListener("click", load, {signal});
  limit.addEventListener("change", () => {
    draft();
    message.textContent = "Refresh to apply the history limit.";
  }, {signal});
  setup.addEventListener("click", () => {
    updateAge();
    if (!setup.disabled) {
      doc.defaultView.location.assign(context.router.resolve("/work/capture/drive").href);
    }
  }, {signal});
  update(context);
  return {update, unmount() {
    life.abort();
    visibility.disconnect();
    clearTimeout(timer);
    delete context.requests[id];
    root.replaceChildren();
  }};
});
