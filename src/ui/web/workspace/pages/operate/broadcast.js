(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/frame.js"), require("../../kit/run-bar.js"));
  } else {
    root.CCBroadcast = factory(root.WorkspaceFrame, root.CCRunBar);
  }
})(globalThis, function (frame, runBar) {
  "use strict";

  const text = value => typeof value === "string" ? value.trim() : "";

  function inspectPlan(intent, ports) {
    const invalid = reason => ({ rows: [], ready: null, badge: "Unavailable", reason });
    const { plan, skipped_boards: skipped, held_ports: held, category, verb } = intent;
    const stop = verb === "stop_all";
    if (!text(intent.signature) || !Array.isArray(plan?.boards) || !Array.isArray(skipped)
        || !Array.isArray(held) || !plan.boards.every(board => Array.isArray(board?.lines)
          && board.lines.length && board.lines.every(line => text(line)))) {
      return invalid("Incomplete plan. Look again.");
    }
    const risks = [plan.danger, ...plan.boards.map(board => board.danger)];
    if (!(stop ? category === "utility" : ["scan", "capture", "attack"].includes(category))
        || risks.some(risk => !["", "lab-only", "illegal-tx"].includes(risk))
        || (stop && risks.some(Boolean))) return invalid("Unknown classification. Look again.");

    const active = new Map(plan.boards.map(board => [board.port, board]));
    const excluded = new Map(skipped.map(board => [board?.port, board]));
    if (new Set(ports).size !== ports.length || plan.boards.length + skipped.length !== ports.length
        || !ports.every(port => active.has(port) || excluded.has(port))
        || held.some(port => !active.has(port)) || new Set(held).size !== held.length
        || intent.ready !== active.size - held.length) {
      return invalid("Device scope changed. Look again.");
    }
    const qualifier = risks.includes("illegal-tx") ? "illegal-tx"
      : risks.includes("lab-only") || category === "attack" ? "lab-only" : "";
    const risk = stop ? "STOP" : qualifier ? "TX" : "READ";
    const badge = qualifier ? risk + " · " + qualifier : risk;
    const rows = ports.map(port => {
      const board = active.get(port) || excluded.get(port);
      const firmware = text(board.firmware) || "Unknown firmware";
      const state = excluded.has(port) ? "Skipped" : held.includes(port) ? "Held" : "Ready";
      const detail = state === "Skipped" ? text(board.reason) || text(board.kind) || "Reason unknown"
        : board.lines.join(" → ");
      return { port, firmware, state, detail };
    });
    let reason = "";
    if (!stop && skipped.some(board => board.kind === "at_gate")) {
      reason = "A checked device is at its safety gate. The whole request is blocked.";
    } else if (!stop && !intent.ready) reason = "No checked device is ready.";
    return { rows, ready: intent.ready, risk, badge, qualifier, reason,
      id: stop ? "broadcast.stop" : qualifier ? "broadcast.transmit" : null };
  }

  function delivery(ports, status, body, typed = false) {
    if (typed && Array.isArray(body?.results)) {
      body = { results: body.results.map(row => ({
        port: row?.port, status: row?.status ?? (row?.error ? "failed" : "unknown"),
        detail: row?.error || row?.note,
      })) };
    }
    const receipt = frame.receipt(status, body, ports.map(port => ({ port })));
    if (status === 409 && !Array.isArray(body?.skipped)) {
      return { rows: [], note: text(body?.error) || "Plan changed. Look again." };
    }
    if ([400, 401, 403, 503].includes(status)) return receipt;
    const byPort = new Map();
    for (const row of receipt.rows) byPort.set(row.port, byPort.has(row.port) ? null : row);
    return { note: receipt.note, rows: ports.map(port => byPort.get(port)
      || { port, outcome: "Unknown", details: "No unique receipt for this device." }) };
  }

  function mount(container, context) {
    const { registry, plans, replay, requestStop, copy } = context;
    const initial = context.documentId ? context : context.initial;
    const doc = container.ownerDocument;
    const { documentId } = initial;
    let snapshot;
    let revision = 0;
    let generation = 0;
    let checked = [];
    let options = [];
    let choice = "";
    let notice = "";
    let pending;
    let press = 0;
    const listeners = new AbortController();

    function add(parent, tag, words = "", style = "") {
      const node = doc.createElement(tag);
      node.textContent = words;
      node.className = style;
      parent.append(node);
      return node;
    }

    function button(parent, words, action) {
      const node = add(parent, "button", words);
      node.type = "button";
      node.onclick = action;
      return node;
    }

    function disable(node, reason) {
      node.disabled = Boolean(reason);
      node.title = reason || "";
      if (reason) node.setAttribute("aria-description", reason);
      else node.removeAttribute("aria-description");
    }

    const page = add(container, "section", "", "bc");
    if (!container.closest("[data-workspace]")) {
      page.dataset.workspace = "";
      page.dataset.theme = doc.body.dataset.theme || "dark";
    }
    page.setAttribute("aria-label", "Broadcast");
    const top = add(page, "div", "", "bc-band");
    add(top, "h2", "Unified Action Broadcast");
    add(top, "strong", "Simulation · No device writes", "ws-warning");
    const look = button(top, "", refresh);
    const scope = add(page, "div", "", "bc-scope");
    const devices = add(scope, "div", "", "bc-row");
    devices.setAttribute("role", "group");
    devices.setAttribute("aria-label", "Devices to send to");
    const warning = add(scope, "label", "", "ws-warning");
    const consent = add(warning, "input");
    consent.type = "checkbox";
    consent.id = "bc-consent";
    warning.append("Authorized use (arms transmitting commands)");
    const split = add(page, "div", "", "bc-split");
    const left = add(split, "div");
    add(left, "h3", "Named intent", "bc-band");
    const choices = add(left, "div", "", "bc-options");
    choices.setAttribute("role", "radiogroup");
    choices.setAttribute("aria-label", "Intent");
    const right = add(split, "div");
    const heading = add(right, "h3", "Intent plan", "bc-band");
    const preview = add(right, "div", "", "bc-plan");
    const controls = add(right, "div", "", "bc-row");
    const send = button(controls, "", () => start(false));
    const status = add(controls, "span", "", "ws-secondary");
    status.setAttribute("role", "status");
    add(page, "h3", "Typed line", "bc-band");
    const command = add(page, "div", "", "bc-row");
    const line = add(command, "input", "", "ws-data");
    line.setAttribute("aria-label", "Broadcast command");
    line.placeholder = "Same line for every checked device";
    line.autocomplete = "off";
    line.spellcheck = false;
    const copyButton = button(command, "Copy", async () => {
      try {
        await copy(line.value);
        typedStatus.textContent = "Command copied.";
      } catch {
        typedStatus.textContent = "Copy failed. Select the line to copy it.";
      }
    });
    const history = add(command, "select");
    history.setAttribute("aria-label", "History");
    add(history, "option", "History").value = "";
    const broadcast = button(command, "", () => start(true));
    const typedStatus = add(page, "p", "", "bc-note ws-secondary");
    typedStatus.setAttribute("role", "status");
    const title = add(page, "div", "", "bc-band");
    add(title, "h3", "Broadcast results");
    add(title, "span", "Sent means written. Device action remains unknown.", "ws-secondary");
    const results = add(page, "div");
    add(results, "p", "No simulated requests yet.", "bc-note ws-secondary");

    const dialog = add(page, "dialog");
    dialog.setAttribute("aria-labelledby", "bc-review");
    const header = add(dialog, "div", "", "bc-band");
    const emergency = button(header, "STOP ALL", () => { cancel(); requestStop(); });
    emergency.className = "emergency";
    const reviewTitle = add(header, "h2");
    reviewTitle.id = "bc-review";
    const details = add(dialog, "div", "", "bc-plan");
    const actions = add(dialog, "div", "", "bc-row");
    const close = button(actions, "Cancel", () => cancel());
    close.autofocus = true;
    const accept = button(actions, "");
    accept.className = "ws-danger";
    dialog.oncancel = event => { event.preventDefault(); cancel(); };
    dialog.onkeydown = event => {
      if (event.key !== "Tab") return;
      if (event.shiftKey && doc.activeElement === emergency) {
        event.preventDefault();
        accept.focus();
      } else if (!event.shiftKey && doc.activeElement === accept) {
        event.preventDefault();
        emergency.focus();
      }
    };

    function closeReview() {
      const { opener } = pending;
      pending = null;
      dialog.close();
      details.replaceChildren();
      accept.onclick = null;
      opener.focus();
    }

    function cancel() {
      if (!pending) return;
      const { bar, message } = pending;
      bar.dismiss();
      closeReview();
      message.textContent = "Cancelled. Nothing sent.";
    }

    function revise(resetConsent = true) {
      revision++;
      cancel();
      if (resetConsent && consent.checked) {
        consent.checked = false;
        consent.dispatchEvent(new Event("change", { bubbles: true }));
      }
    }

    function current() {
      return { ...snapshot, context: "broadcast", revision };
    }

    function resolve(id, request) {
      return registry.resolve({ id, registryRevision: registry.revision, documentId,
        revision, request }, current());
    }

    const commandFor = id => registry.commands.find(command => command.id === id
      && command.roles.includes(snapshot.role) && command.hosts.includes(snapshot.host));
    const selected = () => options.find(option => option.intent.verb === choice);

    function reason(typed) {
      if (!snapshot.connected) return "Offline. Reconnect to review the scope.";
      if (!checked.length) return "Check at least one device.";
      const item = selected();
      if (!typed && !item) return notice || "Choose an intent.";
      if (!typed && item.reason) return item.reason;
      if (!typed && !item.id) return "Preview only. Use Broadcast to plan a send.";
      const id = typed ? "broadcast.line" : item.id;
      const denied = registry.reason(id, current());
      if (denied) return denied;
      if (typed && !line.value.trim()) return "Enter a command.";
      if ((typed || item.qualifier) && !consent.checked) return "Check authorized use to review TX.";
      if (!replay) return "Simulation unavailable.";
      return "";
    }

    function drawActions() {
      const item = selected();
      const intent = commandFor(item ? item.id : "broadcast.transmit");
      const typed = commandFor("broadcast.line");
      send.hidden = !intent;
      broadcast.hidden = !typed;
      line.disabled = !typed;
      consent.disabled = !snapshot.connected || !checked.length
        || (!typed && !commandFor("broadcast.transmit"));
      send.textContent = (intent?.label || "") + (item ? " · " + item.badge : "");
      send.className = item?.qualifier ? "ws-danger" : "";
      broadcast.textContent = typed ? typed.label + " · TX" : "";
      broadcast.className = "ws-danger";
      const intentReason = reason(false);
      const lineReason = reason(true);
      status.textContent = intentReason || "Simulation ready.";
      typedStatus.textContent = lineReason || "Enter or Ctrl+Enter to review.";
      disable(send, intentReason);
      disable(broadcast, lineReason);
      disable(copyButton, !copy ? "Copy unavailable." : !line.value && "Enter a command.");
      disable(history, history.length === 1 && "No previous requests.");
    }

    function showRows(parent, rows) {
      const list = add(parent, "dl");
      for (const row of rows) {
        const key = add(list, "dt", row.port, "ws-data");
        if (row.firmware) add(key, "span", row.firmware, "ws-secondary");
        const value = add(list, "dd");
        const state = row.state || row.outcome;
        add(value, "strong", state, ["Ready", "Sent"].includes(state) ? "" : "ws-warning");
        add(value, "span", row.detail || row.details || "", "ws-data");
      }
    }

    function drawPlan() {
      const item = selected();
      heading.textContent = "Intent plan";
      preview.replaceChildren();
      if (item) {
        const { intent, rows, ready, badge } = item;
        heading.textContent += " · " + intent.label + " · " + badge;
        add(preview, "p", intent.verb === "stop_all"
          ? "Checked devices only. STOP ALL in the toolbar requests a stop on every device."
          : text(intent.description));
        if (text(intent.plan?.words)) add(preview, "p", intent.plan.words, "ws-warning");
        if (rows.length) {
          add(preview, "p", ready + " ready of " + checked.length + " checked", "ws-secondary");
          showRows(preview, rows);
        }
      } else {
        add(preview, "p", notice || "Choose an intent to see each device’s firmware lines and exclusions.");
      }
      drawActions();
    }

    function drawChoices() {
      choices.replaceChildren();
      for (const item of options) {
        const label = add(choices, "label");
        const radio = add(label, "input");
        radio.type = "radio";
        radio.name = "bc-intent";
        radio.value = item.intent.verb;
        radio.checked = choice === radio.value;
        radio.onchange = () => {
          revise();
          choice = radio.value;
          drawPlan();
        };
        add(label, "span", item.intent.label);
        add(label, "span", item.badge, item.qualifier ? "ws-danger" : "ws-secondary");
      }
      drawPlan();
    }

    async function refresh() {
      revise();
      const read = ++generation;
      options = [];
      const denied = registry.reason("broadcast.look", current());
      look.hidden = !commandFor("broadcast.look");
      look.textContent = commandFor("broadcast.look")?.label || "";
      disable(look, denied || (!snapshot.connected && "Reconnect to refresh."));
      notice = denied || (!snapshot.connected ? "Offline. Reconnect to refresh."
        : !checked.length ? "Check devices to preview their firmware lines." : "Loading intent plans…");
      drawChoices();
      if (denied || !snapshot.connected || !checked.length) return;
      try {
        resolve("broadcast.look", {});
        const response = await plans({ documentId, revision, ports: checked.slice() });
        if (read !== generation) return;
        if (response.status !== 200) {
          notice = [401, 403].includes(response.status) ? "Access denied." : "Plans unavailable. Look again.";
        } else {
          const seen = new Set();
          options = structuredClone(response.body).map(intent => {
            if (!text(intent.verb) || !text(intent.label) || seen.has(intent.verb)) {
              throw new Error("Invalid intent");
            }
            seen.add(intent.verb);
            return { intent, ...inspectPlan(intent, checked) };
          });
          notice = options.length ? "" : "No intents available. Look again.";
        }
      } catch {
        if (read !== generation) return;
        notice = "Could not load plans. Look again.";
      }
      drawChoices();
    }

    async function record(job, typed, item) {
      const number = ++press;
      const owner = snapshot;
      const ports = checked.slice();
      const name = typed ? "Typed line" : item.intent.label;
      const badge = typed ? "TX" : item.badge;
      const summary = "#" + number + " · " + name + " · " + badge + " · Revision " + job.revision;
      if (number === 1) results.replaceChildren();
      const entry = doc.createElement("article");
      results.prepend(entry);
      add(entry, "h4", summary);
      const progress = add(entry, "p", "Sending · Simulation", "ws-secondary");
      progress.setAttribute("role", "status");
      const saved = add(history, "option", summary);
      saved.value = typed ? "" : item.intent.verb;
      saved.dataset.typed = String(typed);
      const rows = add(entry, "div");
      showRows(rows, ports.map(port => ({ port, state: "Sending" })));
      if (typed) line.value = "";
      revise();
      drawActions();
      let response;
      try {
        response = await replay({ documentId, revision: job.revision, ports: ports.slice(),
          kind: typed ? "line" : item.id === "broadcast.stop" ? "stop" : "intent" });
      } catch {
        response = null;
      }
      if (!entry.isConnected) return;
      const result = delivery(ports, response?.status, response?.body, typed);
      progress.textContent = result.note || result.rows.filter(row => row.outcome === "Sent").length
        + " of " + ports.length + " reported sent in full.";
      rows.replaceChildren();
      showRows(rows, result.rows);
      if (response?.status === 409 && owner === snapshot && number === press) {
        progress.append(" Review the updated scope before trying again.");
        await refresh();
      }
    }

    function start(typed) {
      if (pending || reason(typed)) return;
      const item = selected();
      const id = typed ? "broadcast.line" : item.id;
      const ports = JSON.stringify(checked);
      const request = typed ? { command: line.value, ports, consent: consent.checked }
        : id === "broadcast.stop" ? { ports }
        : { verb: item.intent.verb, signature: item.intent.signature, ports };
      if (!typed && item.qualifier) request.consent = consent.checked;
      const descriptor = resolve(id, request);
      const message = typed ? typedStatus : status;
      const risk = typed ? "TX" : item.risk;
      if (descriptor.dangerClass.length !== 1 || descriptor.dangerClass[0] !== risk) {
        message.textContent = "Classification changed. Look again.";
        return;
      }
      const label = typed ? "Typed line" : item.intent.label;
      const consequence = "Simulation only. A live TX can transmit on each eligible device.";
      const bar = runBar.create({
        documentId, revision,
        descriptor: { ...descriptor, consequence,
          qualifiers: !typed && item.qualifier ? [item.qualifier] : descriptor.qualifiers,
          fields: [{ id: "action", label: "Action", private: typed }] },
        inputs: { action: typed ? line.value : label },
        context: { objects: checked, scope: checked.join(", ") },
        adapter: {
          validate: draft => draft.revision === revision && !reason(typed)
            && resolve(id, request) === descriptor,
          submit: job => record(job, typed, item),
          cancel: () => cancel(),
        },
      });
      if (!bar.start()) {
        message.textContent = bar.error;
        return;
      }
      const review = bar.review;
      if (!review) return;
      pending = { bar, opener: doc.activeElement, message };
      reviewTitle.textContent = "Confirm broadcast · " + review.badge;
      add(details, "strong", "Broadcast to " + checked.length
        + (checked.length === 1 ? " device" : " devices") + " · Revision " + review.revision);
      add(details, "p", review.scope, "ws-data");
      add(details, "p", typed ? line.value : label, "ws-data");
      if (!typed) {
        if (item.intent.plan.words) add(details, "p", item.intent.plan.words, "ws-warning");
        showRows(details, item.rows);
      }
      add(details, "p", consequence, "ws-warning");
      accept.textContent = descriptor.label + " · " + review.badge;
      accept.onclick = () => {
        if (pending?.bar !== bar) return;
        closeReview();
        if (!bar.confirm(review)) message.textContent = bar.error || "Review expired.";
      };
      dialog.showModal();
      close.focus();
    }

    function update(next) {
      if (next.documentId !== documentId || (snapshot && next.revision <= snapshot.revision)) return;
      const accessChanged = snapshot && (snapshot.role !== next.role || snapshot.host !== next.host);
      const previous = snapshot?.devices || [];
      const { role, host, capabilities, connected, devices: boards } = next;
      snapshot = structuredClone({ documentId, revision: next.revision, role, host, capabilities,
        connected, devices: boards });
      revision = Math.max(revision, next.revision);
      if (accessChanged || registry.reason("broadcast.look", current())) {
        checked = [];
        line.value = "";
        choice = "";
        history.length = 1;
        results.replaceChildren();
        press = 0;
      }
      const available = registry.reason("broadcast.look", current()) || !Array.isArray(snapshot.devices)
        ? [] : snapshot.devices.filter(device => device.connected && text(device.port));
      checked = checked.filter(port => available.some(device => device.port === port
        && previous.some(old => old.port === port && old.id === device.id)));
      devices.replaceChildren();
      add(devices, "strong", "Devices to send to");
      if (!available.length) add(devices, "span", "No connected devices.", "ws-secondary");
      for (const device of available) {
        const label = add(devices, "label");
        const box = add(label, "input");
        box.type = "checkbox";
        box.value = device.port;
        box.checked = checked.includes(device.port);
        box.disabled = !snapshot.connected;
        label.append(device.port + " · " + (device.firmware || "Unknown firmware"));
        box.onchange = () => {
          checked = Array.from(devices.querySelectorAll(":checked"), input => input.value);
          refresh();
        };
      }
      return refresh();
    }

    consent.onchange = () => { revise(false); drawActions(); };
    line.oninput = () => { revise(); drawActions(); };
    history.onchange = () => {
      const saved = history.selectedOptions[0];
      if (!history.selectedIndex) return;
      revise();
      choice = saved.value;
      line.value = "";
      history.selectedIndex = 0;
      drawChoices();
      if (saved.dataset.typed === "true") {
        typedStatus.textContent = "Enter the line again. History omits private text.";
        line.focus();
      }
    };
    page.onkeydown = event => {
      if (dialog.open || event.altKey || event.metaKey || event.shiftKey) return;
      const typed = event.target === line || event.target === broadcast;
      if (event.key === "F5" || (event.key === "Enter" && (event.ctrlKey || event.target === line))) {
        event.preventDefault();
        if (!event.repeat) start(typed);
      }
    };
    for (const name of ["cancelConfirmation", "deviceChanged"]) {
      doc.addEventListener(name, () => { revise(); drawActions(); }, { signal: listeners.signal });
    }
    update(initial);
    return {
      update, refresh,
      destroy() {
        generation++;
        revise();
        listeners.abort();
        page.remove();
      },
    };
  }

  return { version: 1, mount, inspectPlan, delivery };
});
