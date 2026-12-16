(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("../../kit/grid.js"));
  else root.CCRules = factory(root.CCGrid);
})(globalThis, function (grid) {
  "use strict";

  const targetTypes = ["ap", "client", "ble", "subghz", "nfc", "rfid", "alpr"];
  const fields = ["Time", "Action", "Target", "Device", "Status"].map(label => ({
    id: label.toLowerCase(), label, type: "string", unit: null, cardinality: "one", nullable: true,
  }));
  const state = rule => rule.enabled === true ? "Armed" : rule.enabled === false ? "Disabled" : "Unknown";
  const risk = rule => [rule.offensive === true ? "Offensive" :
    rule.offensive === false ? "" : "Risk unknown", rule.danger].filter(Boolean).join(" · ");

  function invalid(rule, devices) {
    if (!rule.name) return "Enter a rule name.";
    if (!rule.command_template) return "Enter a command template.";
    if (!rule.device_port) return "Choose a destination device port.";
    if (!devices.some(d => d.connected && d.port === rule.device_port)) return "Device unavailable.";
    if (rule.target_type !== "" && !targetTypes.includes(rule.target_type)) return "Check the target type.";
    if (typeof rule.ssid_pattern !== "string") return "SSID scope unknown.";
    if (!Number.isInteger(rule.min_rssi) || rule.min_rssi < -100 || rule.min_rssi > 0) {
      return "Enter a minimum RSSI from -100 to 0 dBm.";
    }
    if (!Number.isFinite(rule.cooldown) || rule.cooldown < 0 || rule.cooldown > 3600) {
      return "Enter a cooldown from 0 to 3600 seconds.";
    }
    if (typeof rule.offensive !== "boolean" ||
        (rule.danger && (!rule.offensive || !["lab-only", "illegal-tx"].includes(rule.danger)))) {
      return "Command classification unavailable. Check the simulated template.";
    }
    return "";
  }

  function result(id, reply) {
    if (reply?.status === "not_found") return "Rule not found. Refresh the list.";
    if (reply?.status === "denied") return "Access denied. Check your role.";
    if (reply?.status === "failed") return "Change failed. Check the rule and try again.";
    if (reply?.status === "added" && id === "rules.add") {
      if (reply.enabled === false) return "Rule added disabled. Review Enable separately to arm it.";
      if (reply.enabled === true && reply.offensive === false) return "Rule added and armed.";
    }
    if (id === "rules.enable" && reply?.status === "ok" && reply.enabled === true) return "Rule armed.";
    if (id === "rules.disable" && reply?.status === "ok" && reply.enabled === false) return "Rule disabled.";
    if (id === "rules.remove" && reply?.status === "removed") return "Rule removed.";
    if (id === "rules.clearHistory" && reply?.status === "cleared") return "Action history cleared.";
    return "Unknown result. Refresh the snapshot before trying again.";
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const page = add(host, "section", "", "rules");
    page.setAttribute("aria-label", "Rules");
    let current, selected, history, review, message;
    let pending = null;

    function add(parent, tag, text = "", style = "") {
      const el = doc.createElement(tag);
      el.className = style;
      el.textContent = text;
      parent.append(el);
      return el;
    }

    function disable(el, reason) {
      el.disabled = Boolean(reason);
      el.title = reason || "";
      el.setAttribute("aria-description", el.title);
    }

    function button(parent, label, action, reason = "") {
      const el = add(parent, "button", label);
      el.type = "button";
      el.onclick = action;
      disable(el, reason);
      return el;
    }

    function heading(parent, text) {
      const bar = add(parent, "div", "", "rules-band");
      add(bar, "h2", text);
      return bar;
    }

    function command(id) {
      return current.registry.commands.find(item => item.id === id);
    }

    function label(id) {
      const item = command(id);
      return [item.label, ...item.dangerClass, ...item.qualifiers].join(" · ");
    }

    function reason(id) {
      return current.registry.reason(id, current) ||
        (current.document?.readOnly ? "This document is read-only." :
          current.connected !== true || current.fixture.status === "stale" ? "Stale snapshot. Reconnect first." :
          !current.rehearse ? "Simulation unavailable." : "");
    }

    function describe(parent, rule) {
      const list = add(parent, "dl");
      for (const [name, value] of [
        ["Rule name", rule.name], ["Rule device", rule.device_port],
        ["Command template", rule.command_template],
        ["Match target type", rule.target_type === "" ? "Any type" : rule.target_type?.toUpperCase()],
        ["SSID contains", rule.ssid_pattern === "" ? "Any SSID" : rule.ssid_pattern],
        ["Minimum RSSI", rule.min_rssi == null ? null : rule.min_rssi + " dBm"],
        ["Per-target cooldown", rule.cooldown == null ? null : rule.cooldown + " s"],
      ]) {
        add(list, "dt", name);
        add(list, "dd", value ?? "Unknown", "ws-data");
      }
    }

    function cancel() {
      if (!review) return;
      const { dialog, opener } = review;
      review = null;
      dialog.close();
      dialog.remove();
      opener.focus();
    }

    async function accept(ticket) {
      if (review !== ticket || !ticket.dialog.open || pending || reason(ticket.event.id)) return;
      if (ticket.consent && !ticket.consent.checked) return;
      const { event } = ticket;
      current.registry.resolve(event, current);
      cancel();
      pending = event;
      message.textContent = "Simulation only. Waiting for the result…";
      let reply;
      try {
        reply = await current.rehearse(event);
      } catch {
        reply = null;
      }
      if (pending !== event) return;
      pending = null;
      if (reply?.fixture) {
        if (!Number.isSafeInteger(reply.revision) || reply.revision <= current.revision) {
          message.textContent = "Stale simulation result. Refresh the snapshot.";
          return;
        }
        if (!update({ ...current, revision: reply.revision, fixture: reply.fixture })) return;
      }
      message.textContent = "Simulation only. " + result(event.id, reply);
    }

    function confirm(id, opener, rule) {
      if (review || pending || !opener.isConnected || reason(id)) return;
      const request = {};
      for (const key of Object.keys(command(id).requestSchema)) request[key] = rule[key];
      const event = Object.freeze({ id, request: Object.freeze(request), documentId: current.documentId,
        revision: current.revision, registryRevision: current.registry.revision });
      current.registry.resolve(event, current);
      const dialog = add(page, "dialog");
      const ticket = review = { dialog, opener, event };
      const arm = id === "rules.enable" && rule.offensive;
      const title = arm ? "Arm the offensive rule?" : command(id).label;
      dialog.setAttribute("aria-label", title);
      const bar = heading(dialog, title);
      const stop = button(bar, "STOP ALL", () => {
        cancel();
        current.requestStop();
      });
      stop.className = "emergency";
      const body = add(dialog, "div", "", "rules-body");
      add(body, "strong", label(id) + " · Simulation · Revision " + event.revision, "ws-danger");
      if (rule) {
        if (risk(rule)) add(body, "p", risk(rule), "ws-danger");
        describe(body, rule);
      }
      const consequences = {
        "rules.add": rule?.offensive ? "This rule starts disabled. Enabling it needs separate consent."
          : "The rule starts armed and sends its command on each match.",
        "rules.enable": "The command will fire automatically on every matching target until disabled.",
        "rules.disable": "This prevents new matches from triggering the rule. It cannot stop earlier actions.",
        "rules.remove": "This removes the selected rule. Earlier actions stay in history.",
        "rules.clearHistory": "This clears all actions in this simulation, including filtered rows.",
      };
      add(body, "p", consequences[id]);
      if (rule?.offensive && (id === "rules.enable" || id === "rules.add")) {
        add(body, "p", "Nearby devices can report invented names and addresses. Use only with authorization.",
          "ws-warning");
        const consent = add(body, "label", "", "rules-actions");
        ticket.consent = add(consent, "input");
        ticket.consent.type = "checkbox";
        consent.append("Authorized use");
      }
      const actions = add(body, "div", "", "rules-actions");
      const back = button(actions, "Cancel", cancel);
      const apply = button(actions, label(id), () => accept(ticket));
      apply.className = "ws-danger";
      if (ticket.consent) {
        ticket.consent.onchange = () =>
          disable(apply, !ticket.consent.checked && "Check Authorized use to continue.");
        ticket.consent.onchange();
      }
      dialog.oncancel = e => { e.preventDefault(); cancel(); };
      dialog.onkeydown = e => {
        if (e.key !== "Tab") return;
        const last = apply.disabled ? back : apply;
        if (e.shiftKey && e.target === stop || !e.shiftKey && e.target === last) {
          e.preventDefault();
          (e.shiftKey ? last : stop).focus();
        }
      };
      dialog.showModal();
      back.focus();
    }

    function editor(parent, opener, close) {
      parent.replaceChildren();
      heading(parent, "Add Auto-Routing Rule");
      const form = add(parent, "form", "", "rules-body");
      form.noValidate = true;
      form.autocomplete = "off";
      function field(title, tag = "input", name = title) {
        const label = add(form, "label", title);
        const el = add(label, tag);
        el.setAttribute("aria-label", name);
        return el;
      }
      function number(title, min, max, value) {
        const input = field(title);
        Object.assign(input, { type: "number", min, max, value });
        return input;
      }
      function option(select, value, text) {
        add(select, "option", text).value = value;
      }
      const name = field("Rule name");
      const device = field("Send to device port", "select", "Rule device");
      option(device, "", "Choose a device");
      for (const d of current.devices) if (d.connected) option(device, d.port, d.port);
      const type = field("Match target type", "select");
      option(type, "", "Any type");
      for (const value of targetTypes) option(type, value, value.toUpperCase());
      const ssid = field("SSID contains");
      ssid.placeholder = "Any SSID";
      const min = number("Minimum RSSI (dBm)", -100, 0, -100);
      const cooldown = number("Per-target cooldown (s)", 0, 3600, 30);
      const template = field("Command template", "input", "Rule command");
      const examples = current.fixture.templates || [];
      add(form, "p", "Simulated templates · " +
        (examples.map(t => t.command_template).join(", ") || "Unavailable"), "ws-secondary");
      const error = add(form, "p", "", "ws-danger");
      error.setAttribute("role", "alert");
      const actions = add(form, "div", "", "rules-actions");
      function dismiss() {
        close();
        opener.focus();
      }
      button(actions, "Cancel", dismiss);
      const ok = button(actions, "OK · " + label("rules.add"));
      ok.type = "submit";
      form.onkeydown = e => { if (e.key === "Escape") dismiss(); };
      form.oninput = () => {
        cancel();
        error.textContent = "";
      };
      form.onsubmit = e => {
        e.preventDefault();
        const command_template = template.value.trim();
        const classification = examples.find(item => item.command_template === command_template);
        const rule = { ...classification, command_template, name: name.value.trim(),
          device_port: device.value, target_type: type.value, ssid_pattern: ssid.value,
          min_rssi: min.valueAsNumber, cooldown: cooldown.valueAsNumber };
        const problem = invalid(rule, current.devices);
        if (problem) error.textContent = "Invalid Rule. " + problem;
        else confirm("rules.add", ok, rule);
      };
      name.focus();
    }

    function policies(rules) {
      const split = add(page, "div", "", "rules-split");
      const left = add(split, "section");
      const bar = heading(left, "Auto-Routing Rules");
      const right = add(split, "section");
      const devices = current.devices || [];
      const problem = reason("rules.add") ||
        (!devices.some(d => d.connected) ? "No device. Connect a simulated device." : "");
      if (command("rules.add")) {
        const create = button(bar, label("rules.add"), () => editor(right, create, details), problem);
      }
      add(left, "p", "When a matching target is discovered, an armed rule sends its command automatically.",
        "rules-note ws-secondary");
      if (problem) add(left, "p", problem, "rules-note ws-warning");
      const choices = add(left, "div");
      choices.setAttribute("role", "radiogroup");
      choices.setAttribute("aria-label", "Saved rules");
      if (!rules.length) add(choices, "p", "No rules. Add a rule to begin.", "rules-note");
      if (!rules.some(r => r.name === selected)) selected = rules[0]?.name;
      for (const rule of rules) {
        const row = add(choices, "label", "", "rules-choice");
        const radio = add(row, "input");
        radio.type = "radio";
        radio.name = "saved-rule";
        radio.checked = rule.name === selected;
        radio.onchange = () => {
          cancel();
          selected = rule.name;
          details();
        };
        const summary = add(row, "span");
        add(summary, "strong", rule.name);
        add(summary, "span", rule.device_port || "Unknown", "ws-data ws-secondary");
        if (risk(rule)) add(summary, "span", risk(rule), "ws-danger");
        add(row, "span", state(rule), rule.enabled === false ? "ws-secondary" : "ws-warning");
      }
      function details() {
        right.replaceChildren();
        const rule = rules.find(r => r.name === selected);
        const bar = heading(right, "Rule scope");
        if (!rule) {
          add(right, "p", "Select a rule to review its scope.", "rules-note");
          return;
        }
        add(bar, "span", state(rule) + " · Revision " + current.revision, "ws-secondary");
        const body = add(right, "div", "", "rules-body");
        describe(body, rule);
        const actions = add(body, "div", "", "rules-actions");
        const toggle = rule.enabled ? "rules.disable" : "rules.enable";
        const blocked = reason(toggle) || (typeof rule.enabled !== "boolean" ? "Rule state unknown." :
          !rule.enabled && invalid(rule, devices));
        for (const id of [toggle, "rules.remove"]) {
          if (!command(id)) continue;
          const action = button(actions, label(id), () => confirm(id, action, rule),
            id === toggle ? blocked : reason(id));
          if (id === "rules.remove" || (rule.offensive && !rule.enabled)) action.className = "ws-danger";
        }
        if (blocked && blocked !== problem) add(body, "p", blocked, "ws-warning");
        if (rule.offensive && rule.enabled === false) {
          add(body, "p", "Offensive rules start disabled. Enabling requires a separate authorized use review.",
            "ws-warning");
        }
      }
      details();
    }

    function records() {
      const { events } = current.fixture;
      const stream = heading(page, "Live Event Stream");
      const log = add(page, "div", "", "rules-log ws-data");
      log.setAttribute("role", "log");
      log.setAttribute("aria-label", "Live Event Stream");
      if (!events) add(log, "p", "Event stream unavailable. Refresh the snapshot.");
      else if (!events.length) add(log, "p", "Waiting for events.");
      else for (const line of events) add(log, "p", line);
      if (command("rules.clearLog")) {
        const clear = button(stream, command("rules.clearLog").label, () => {
          log.replaceChildren("Waiting for events.");
          disable(clear, "No events to clear.");
        }, current.registry.reason("rules.clearLog", current) || (!events?.length && "No events to clear."));
      }
      const bar = heading(page, "Action History");
      const count = add(bar, "span", "Unknown", "ws-secondary");
      const erase = command("rules.clearHistory") && button(bar, label("rules.clearHistory"),
        () => confirm("rules.clearHistory", erase), "History unavailable.");
      if (!current.post) {
        add(page, "p", "Action history unavailable. Refresh the snapshot.", "rules-note");
        return;
      }
      const area = add(page, "div", "", "rules-history");
      history = grid.mount(area, {
        documentId: current.documentId, revision: current.revision, post: current.post,
        table: "rules.actions", schemaVersion: 1, label: "Action History", fields,
        rowKey: "id", sort: [{ id: "time", direction: "desc" }], density: doc.body.dataset.density,
        emit(event) {
          if (event.type === "status") {
            if (erase) disable(erase, reason("rules.clearHistory") ||
              (event.status !== "ready" && "Show available actions first."));
            count.textContent = ["ready", "noRows", "noMatches"].includes(event.status)
              ? event.total + (event.total === 1 ? " action" : " actions") : "Unknown";
            if (event.status === "noRows") count.textContent += " · No actions yet";
          }
          current.emit?.(event);
        },
      });
    }

    function update(next) {
      if (!page.isConnected || next.documentId !== initial.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current?.revision) return;
      const expired = Boolean(review);
      const restoreFocus = page.contains(doc.activeElement);
      cancel();
      pending = null;
      history?.destroy();
      history = null;
      current = next;
      page.replaceChildren();
      message = add(page, "p", "", "rules-note ws-warning");
      message.setAttribute("role", "status");
      const { fixture, registry } = current;
      const statuses = {
        denied: "Access denied. Check your role.", failed: "Rules failed to load. Try again.",
        loading: "Loading rules…", unavailable: "Rules unavailable. Refresh the snapshot.",
      };
      if (fixture?.synthetic !== true || !registry || registry.reason("rules.list", current)) {
        message.textContent = "Rules unavailable. Check access to the simulation.";
        return;
      }
      if (statuses[fixture.status] || !Array.isArray(fixture.rules)) {
        message.textContent = statuses[fixture.status] || statuses.unavailable;
        return;
      }
      message.textContent = "Simulation only. No commands will be sent." +
        (expired ? " Scope changed. Review again." : "");
      policies(fixture.rules);
      records();
      if (restoreFocus) page.querySelector("input:checked, button:enabled")?.focus();
      return true;
    }

    doc.addEventListener("cancelConfirmation", cancel);
    update(initial);
    return {
      update,
      destroy() {
        doc.removeEventListener("cancelConfirmation", cancel);
        cancel();
        pending = null;
        history?.destroy();
        page.remove();
      },
    };
  }

  return Object.freeze({ version: 1, mount });
});
