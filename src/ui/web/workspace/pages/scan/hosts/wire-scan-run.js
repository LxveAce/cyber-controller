(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WorkspaceRoutes.registerExtension("hosts", "wire-scan-run", api.mount);
})(globalThis, function () {
  "use strict";

  const RUN = "hosts.run";
  const FOLLOW = "hosts.runFollow";
  const STOP = "hosts.runStop";
  const PROFILES = ["polite", "normal", "fast"];
  const ENDED = new Set(["completed", "stopped", "failed", "state unknown"]);
  const POLL_MS = 1000;
  const RETRY_MS = 5000;

  const list = text => String(text || "").split(/[\s,]+/).filter(Boolean).join(",");

  // The engine's own command line (python -m src.core.netscan) without --started-by.
  function formatLine(form) {
    const words = ["netscan", list(form.targets) || "<targets>"];
    if (list(form.exclude)) words.push("--exclude", list(form.exclude));
    words.push("--ports", String(form.ports || "").replace(/\s+/g, "") || "top:10");
    words.push("--profile", PROFILES.includes(form.profile) ? form.profile : "polite");
    if (!form.discovery) words.push("--no-discovery");
    if (!form.services) words.push("--no-services");
    return words.join(" ");
  }

  function badge(registry, id) {
    const command = registry?.commands?.find(item => item.id === id);
    return command ? [...command.dangerClass, ...command.qualifiers].join(" · ") : "";
  }

  function isRun(result) {
    return result && result.kind === "netscan" && typeof result.runId === "string";
  }

  function mount(root, context, clock = globalThis) {
    const doc = root.ownerDocument;
    let snapshot = context;
    let run = null;
    let output = "";
    let timer = null;
    let asking = false;
    let closed = false;
    const history = [];

    function add(parent, tag, text, name) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (name) node.className = name;
      parent.append(node);
      return node;
    }

    function field(parent, label, tag = "input") {
      const wrap = add(parent, "label", label + " ");
      const input = add(wrap, tag);
      return input;
    }

    const panel = add(root, "section", null, "hosts-run");
    panel.setAttribute("aria-label", "Run a scan");
    const form = add(panel, "fieldset");
    add(form, "legend", "Engine · netscan (built in)");
    const targets = field(form, "Target");
    const profile = field(form, "Profile", "select");
    for (const name of PROFILES) add(profile, "option", name).value = name;
    profile.value = "polite";
    const ports = field(form, "Ports");
    ports.value = "top:10";
    const exclude = field(form, "Exclude");
    const discovery = field(form, "Discovery (ping, neighbour table, ports 22, 80 and 443)");
    discovery.type = "checkbox";
    discovery.checked = true;
    const services = field(form, "Service detection");
    services.type = "checkbox";
    services.checked = true;
    const scope = field(panel, "Authorized scope");
    scope.setAttribute("placeholder", "Addresses, networks or ranges you may scan");
    const bar = add(panel, "div", null, "hosts-run-line");
    const line = field(bar, "Command");
    line.setAttribute("aria-describedby", "hosts-run-custom");
    line.setAttribute("spellcheck", "false");
    const custom = add(bar, "span", "", "ws-secondary");
    custom.id = "hosts-run-custom";
    const copy = add(bar, "button", "Copy");
    const recall = field(bar, "History", "select");
    const go = add(bar, "button", "Run");
    go.className = "ws-danger";
    const halt = add(bar, "button", "Stop");
    for (const button of [copy, go, halt]) button.type = "button";
    const status = add(panel, "p", "", "hosts-run-status");
    status.setAttribute("role", "status");
    add(panel, "h3", "Raw output");
    const raw = add(panel, "pre", "", "hosts-run-output");
    raw.setAttribute("aria-label", "Current run output");
    raw.tabIndex = 0;
    add(panel, "h3", "Hosts");
    const hostRows = add(panel, "table", null, "hosts-run-hosts");
    add(panel, "h3", "Services");
    const serviceRows = add(panel, "table", null, "hosts-run-services");

    function draft() {
      line.value = formatLine({ targets: targets.value, exclude: exclude.value, ports: ports.value,
        profile: profile.value, discovery: discovery.checked, services: services.checked });
      custom.textContent = "";
      publish();
      render();
    }

    function publish() {
      const requests = snapshot.requests;
      if (!requests) return;
      requests[RUN] = { scope: scope.value, line: line.value };
      if (run) {
        requests[FOLLOW] = { runId: run.runId, offset: run.offset };
        requests[STOP] = { runId: run.runId };
      }
    }

    function unavailable(id) {
      return snapshot.registry?.reason?.(id, snapshot) || "";
    }

    function reason() {
      if (asking) return "Waiting for the last request.";
      if (!scope.value.trim()) return "Set the authorized scope first.";
      if (!line.value.trim() || line.value.includes("<targets>")) return "Enter the targets.";
      return unavailable(RUN);
    }

    function table(node, columns, rows) {
      node.replaceChildren();
      const head = add(node, "tr");
      for (const [, title] of columns) add(head, "th", title);
      for (const row of rows) {
        const tr = add(node, "tr");
        for (const [key] of columns) add(tr, "td", row[key] == null ? "" : String(row[key]));
      }
    }

    function render() {
      const why = reason();
      const kind = badge(snapshot.registry, RUN);
      go.textContent = kind ? "Run · " + kind : "Run";
      go.disabled = Boolean(why);
      go.title = why;
      // STOP never waits for another request of the panel.
      const live = run && !ENDED.has(run.state) && run.state !== "stopping";
      halt.disabled = !live || Boolean(unavailable(STOP));
      recall.replaceChildren();
      add(recall, "option", history.length ? "Earlier lines" : "No earlier lines").value = "";
      for (const item of history) add(recall, "option", item).value = item;
    }

    function describe(report) {
      const parts = ["Run " + report.runId, report.state];
      const percent = report.progress?.percent;
      if (report.state === "running" && Number.isFinite(percent)) parts.push(Math.round(percent) + "%");
      if (report.message) parts.push(report.message);
      if (report.state === "running") parts.push("Use Stop to end the run and keep partial results.");
      return parts.join(" · ");
    }

    function show(report) {
      run.state = report.state;
      status.textContent = describe(report);
      if (Array.isArray(report.hosts)) {
        table(hostRows, [["address", "Address"], ["name", "Name"], ["state", "State"],
          ["mac", "MAC"], ["open", "Open ports"], ["reason", "Evidence"]], report.hosts);
      }
      if (Array.isArray(report.services)) {
        table(serviceRows, [["address", "Address"], ["protocol", "Protocol"], ["port", "Port"],
          ["state", "State"], ["service", "Service"], ["product", "Product"],
          ["version", "Version"]], report.services);
      }
      publish();
      render();
    }

    function adopt(report, submitted) {
      if (!isRun(report) || run?.runId === report.runId) return;
      run = { runId: report.runId, offset: 0, done: false, state: report.state, stops: 0 };
      output = "";
      raw.textContent = "";
      if (submitted && !history.includes(submitted)) history.unshift(submitted);
      show(report);
      schedule(0);
    }

    function apply(report) {
      if (!run || report.runId !== run.runId) return;
      const piece = report.output;
      if (piece && typeof piece.text === "string" && Number.isSafeInteger(piece.next)) {
        output += piece.text;
        raw.textContent = output;
        run.offset = piece.next;
        run.done = piece.done === true;
      }
      show(report);
    }

    function schedule(delay = POLL_MS) {
      clock.clearTimeout(timer);
      timer = null;
      if (!closed && run && !(ENDED.has(run.state) && run.done)) {
        timer = clock.setTimeout(poll, delay);
      }
    }

    async function ask(id, data) {
      asking = true;
      render();
      try {
        return await snapshot.attempt(id, data);
      } finally {
        asking = false;
        render();
      }
    }

    function refused(prefix) {
      const said = doc.getElementById("command-announcement")?.textContent || "";
      status.textContent = prefix + (said ? " " + said : "");
    }

    async function poll() {
      timer = null;
      if (closed || !run) return;
      // A follow request while a review is open would void that review.
      if (asking || doc.querySelector("dialog[open]")) return schedule();
      const asked = run;
      const stops = asked.stops;
      const { result: report } = await ask(FOLLOW, { runId: asked.runId, offset: asked.offset });
      if (closed || run !== asked) return;
      if (isRun(report)) {
        apply(report);
        schedule();
      } else if (asked.stops !== stops) {
        // A STOP sent meanwhile replaced this read; read again.
        schedule(0);
      } else {
        refused("Could not read the run just now. Trying again.");
        schedule(RETRY_MS);
      }
    }

    async function start() {
      if (reason()) return;
      const submitted = line.value;
      publish();
      const { state, result: report } = await ask(RUN, { scope: scope.value, line: submitted });
      if (closed) return;
      if (report?.started) adopt(report, submitted);
      else if (state === "refused") refused("Not started.");
      else status.textContent = "Outcome unknown. The scan may be running. Check the log. " +
        "STOP ALL stops every network scan of this app.";
    }

    async function stop() {
      if (!run || halt.disabled) return;
      run.stops += 1;
      const { state, result: report } = await snapshot.attempt(STOP, { runId: run.runId });
      if (closed) return;
      if (isRun(report)) {
        if (report.runId === run.runId && !ENDED.has(run.state)) show(report);
        schedule(0);
      } else if (state === "refused") {
        refused("Not stopped.");
      } else {
        status.textContent = "Stop outcome unknown. Reading the run again.";
        schedule(0);
      }
    }

    // Runs started from the menu or with F5 arrive as results of the page.
    function heard(event) {
      const report = event.detail;
      if (report?.started) adopt(report, snapshot.requests?.[RUN]?.line);
      else if (isRun(report) && report.state === "stopping" && run?.runId === report.runId &&
        !ENDED.has(run.state)) show(report);
    }

    function keys(event) {
      if (event.key !== "F5" || event.ctrlKey || event.altKey || event.metaKey) return;
      event.preventDefault();
      if (event.repeat) return;
      if (event.shiftKey) stop();
      else start();
    }

    for (const input of [targets, ports, exclude]) input.addEventListener("input", draft);
    for (const input of [profile, discovery, services]) input.addEventListener("change", draft);
    scope.addEventListener("input", () => { publish(); render(); });
    line.addEventListener("input", () => {
      custom.textContent = "Custom";
      publish();
      render();
    });
    recall.addEventListener("change", () => {
      if (!recall.value) return;
      line.value = recall.value;
      custom.textContent = "Custom";
      publish();
      render();
    });
    copy.addEventListener("click", () => clock.navigator?.clipboard?.writeText(line.value));
    go.addEventListener("click", start);
    halt.addEventListener("click", stop);
    panel.addEventListener("keydown", keys);
    const page = doc.getElementById("document");
    page?.addEventListener("result", heard);
    draft();
    render();

    return {
      update(next) {
        snapshot = next;
        publish();
        render();
      },
      unmount() {
        closed = true;
        clock.clearTimeout(timer);
        page?.removeEventListener("result", heard);
        root.replaceChildren();
      }
    };
  }

  return Object.freeze({ formatLine, badge, mount, RUN, FOLLOW, STOP });
});
