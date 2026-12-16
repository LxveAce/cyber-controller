(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCMissions = factory();
})(globalThis, function () {
  "use strict";

  const actions = new Map([
    ["Sample clock", "sent"],
    ["Compare readings", "sent"],
    ["Record sample", "sent"],
    ["Restricted sample", "refused-unsafe"],
    ["Closed link", "failed"],
    ["Lost receipt", "not-known"],
  ]);
  const outcomes = {
    sent: ["Sent", "The simulator accepted the line. Device execution is unconfirmed.", ""],
    failed: ["Failed", "The simulated link closed before the write. Later steps did not run.", "ws-danger"],
    "not-known": ["Unknown", "The simulated receipt was lost. The write may have occurred.", "ws-warning"],
    "refused-unsafe": ["Refused", "The simulated device is not armed for this lab-only step.", "ws-danger"],
    "not-run": ["Not run", "The preceding active step did not succeed.", "ws-secondary"],
    skipped: ["Skipped", "", "ws-secondary"],
    planned: ["Planned", "Review the step, then run the simulation.", "ws-secondary"],
  };
  const conditions = new Map([
    ["always", "Always"],
    ["previous_success", "Previous step succeeded"],
    ["device_connected", "Device connected"],
    ["target_found", "Target found"],
    ["handshake_captured", "Handshake captured"],
  ]);
  const devices = ["Demo A", "Demo B"];
  function example(name, command) {
    return {
      name, devices: [...devices], repeat_count: 0,
      steps: [
        { device_port: "Demo A", command: "Sample clock", delay_after: 2 },
        { device_port: "Demo B", command: "Sample clock", condition: "device_connected" },
        { device_port: "Demo A", command, delay_after: 1 },
        { device_port: "Demo A", command: "Record sample", condition: "previous_success" },
      ],
    };
  }
  const examples = [
    example("Clock comparison", "Compare readings"),
    example("Safety refusal", "Restricted sample"),
    example("Link failure", "Closed link"),
    example("Missing receipt", "Lost receipt"),
  ];

  function review(text) {
    if (typeof text !== "string" || text.length > 16384) throw Error("Use up to 16,384 characters.");
    let plan;
    try { plan = JSON.parse(text); }
    catch { throw Error("Check the mission JSON for missing quotes, commas or brackets."); }
    const only = (item, keys) => item && typeof item === "object" && !Array.isArray(item)
      && Object.keys(item).every(key => keys.includes(key));
    if (!only(plan, ["name", "devices", "repeat_count", "steps"])) {
      throw Error("Use a mission object with name, devices, repeat_count and steps.");
    }
    if (typeof plan.name !== "string" || !plan.name.trim() || plan.name.length > 80
        || /\p{C}/u.test(plan.name)) throw Error("Give the mission a name of up to 80 printable characters.");
    if (!Array.isArray(plan.devices) || !plan.devices.length || plan.devices.some(d => !devices.includes(d))
        || new Set(plan.devices).size !== plan.devices.length) throw Error("Declare Demo A or Demo B once each.");
    const { repeat_count: repeats = 0, steps } = plan;
    if (!Number.isInteger(repeats) || repeats < 0 || repeats > 3) throw Error("Set repeat_count to 0, 1, 2 or 3.");
    if (!Array.isArray(steps) || !steps.length || steps.length > 16) throw Error("Include 1 to 16 steps.");

    const schedule = [];
    let delay = 0;
    let active = 0;
    for (let iteration = 0; iteration <= repeats; iteration++) {
      steps.forEach((step, step_index) => {
        const prefix = "Step " + (step_index + 1) + ". ";
        if (!only(step, ["device_port", "command", "condition", "delay_after"])) {
          throw Error(prefix + "Use device_port, command, condition and delay_after only.");
        }
        const { device_port, command, condition = "always", delay_after = 0 } = step;
        if (!plan.devices.includes(device_port)) throw Error(prefix + "Choose a declared demo device.");
        if (!actions.has(command)) throw Error(prefix + "Choose a listed sample command.");
        if (!conditions.has(condition)) throw Error(prefix + "Choose a listed condition.");
        if (!Number.isFinite(delay_after) || delay_after < 0 || delay_after > 60) {
          throw Error(prefix + "Set delay_after between 0 and 60 seconds.");
        }
        const skip_reason = {
          always: "",
          previous_success: active ? "" : "No earlier step was scheduled.",
          device_connected: device_port === "Demo A" ? "" : "Demo B is disconnected.",
          target_found: "No target was found.",
          handshake_captured: "No handshake was captured.",
        }[condition];
        schedule.push(Object.freeze({ seq: schedule.length, iteration, step_index, start_offset: delay,
          step: Object.freeze({ device_port, command, condition, delay_after }), skip_reason, will_run: !skip_reason }));
        if (!skip_reason) {
          delay += delay_after;
          active++;
        }
      });
    }
    return Object.freeze({ mission_name: plan.name, steps: Object.freeze(schedule), active,
      total_delay: delay, text });
  }

  function simulate(plan) {
    let previous;
    let broken = false;
    const results = [];
    for (const planned of plan.steps) {
      if (!planned.will_run) continue;
      const { condition, command } = planned.step;
      const status = broken || (condition === "previous_success" && previous !== "sent")
        ? "not-run" : actions.get(command);
      const detail = broken ? "An earlier write failed or has an unknown outcome." : outcomes[status][1];
      results.push(Object.freeze({ planned, status, detail }));
      previous = status;
      if (status === "failed" || status === "not-known") broken = true;
    }
    return Object.freeze(results);
  }

  function mount(container, initial) {
    const doc = container.ownerDocument;
    function add(parent, tag, text, className) {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    }
    const page = add(container, "section", null, "missions");
    page.setAttribute("aria-label", "Mission simulator");
    const banner = add(page, "div", null, "mission-line");
    add(banner, "h2", "Mission simulator");
    add(banner, "span", "Synthetic fixtures only · Nothing is sent to devices.", "ws-warning");
    let current = initial;
    let plan;
    let runNumber = 0;
    const reviewId = "missions.review";
    const runId = "missions.simulate";
    const reason = id => current.registry
      ? current.registry.reason(id, { ...current, context: "missions" }) : "Command list unavailable.";

    function render(previousDraft) {
      page.replaceChildren(banner);
      plan = null;
      const unavailable = reason(reviewId);
      if (unavailable) {
        add(page, "p", unavailable, "ws-warning").setAttribute("role", "status");
        return;
      }
      const { registry, revision, documentId } = current;
      const controls = add(page, "div", null, "mission-line");
      const picker = add(add(controls, "label", "Example "), "select");
      for (const item of examples) add(picker, "option", item.name);
      add(picker, "option", "Custom").disabled = true;
      const history = add(add(controls, "label", "History "), "select");
      add(history, "option", "Load as draft");
      history.disabled = true;
      const editor = add(page, "details");
      add(editor, "summary", "Edit mission JSON");
      add(editor, "p", "Sample commands · " + [...actions.keys()].join(", ") + ".");
      add(editor, "p", "Conditions · " + [...conditions.keys()].join(", "), "ws-data");
      const input = add(editor, "textarea");
      input.spellcheck = false;
      input.setAttribute("aria-label", "Mission JSON");
      const copy = add(editor, "button", "Copy");
      const copyState = add(editor, "span", "", "ws-secondary");
      copyState.setAttribute("role", "status");
      copy.onclick = async () => {
        const value = input.value;
        try {
          if (!current.copy) throw Error();
          await current.copy(value);
          if (input.value === value) copyState.textContent = "Copied.";
        } catch {
          input.select();
          copyState.textContent = "Press Ctrl+C to copy the selection.";
        }
      };
      const commands = add(page, "div", null, "mission-line");
      function action(id, fallback) {
        const item = registry.commands.find(command => command.id === id);
        const button = add(commands, "button", item?.label || fallback);
        button.onclick = () => invoke(id);
        return button;
      }
      const check = action(reviewId, "Review plan");
      const run = action(runId, "Run simulation");
      run.setAttribute("aria-keyshortcuts", "F5 Control+Enter");
      const hint = add(commands, "span", "", "ws-secondary");
      const message = add(page, "p");
      message.setAttribute("role", "status");
      const view = add(page, "div");
      const saved = [];
      let selected = 0;

      function availability() {
        const why = reason(runId) || (!plan ? "Review the current draft first."
          : !plan.active ? "All steps are skipped. Change a condition." : "");
        run.disabled = Boolean(why);
        run.title = why;
        run.setAttribute("aria-description", why);
        hint.textContent = why || "F5 or Ctrl+Enter";
      }

      function draft() {
        plan = null;
        selected = 0;
        view.replaceChildren();
        input.removeAttribute("aria-invalid");
        message.className = "ws-secondary";
        message.textContent = "Draft · Demo A connected · Demo B disconnected";
        copyState.textContent = "";
        availability();
      }

      function loadExample() {
        input.value = JSON.stringify(examples[picker.selectedIndex], null, 2);
        draft();
      }
      picker.onchange = loadExample;
      input.oninput = () => {
        picker.value = "Custom";
        draft();
      };
      history.onchange = () => {
        if (!history.selectedIndex) return;
        input.value = saved[history.selectedIndex - 1];
        history.selectedIndex = 0;
        input.oninput();
        check.focus();
      };

      function show(results) {
        const restoreFocus = view.contains(doc.activeElement);
        const seconds = value => Number(value.toPrecision(12)) + " s";
        const byStep = new Map(results?.map(item => [item.planned.seq, item]));
        const skipped = plan.steps.length - plan.active;
        message.className = "mission-line";
        message.replaceChildren();
        add(message, "strong", plan.mission_name);
        add(message, "span", plan.active + " scheduled · " + skipped + " skipped · "
          + seconds(plan.total_delay) + " planned delay", "ws-secondary");
        add(message, "span", results ? "Simulation " + runNumber + " · Results" : "Plan reviewed",
          results ? "ws-warning" : "ws-valid");
        view.replaceChildren();
        const split = add(view, "div", null, "mission-split");
        const left = add(split, "section");
        add(left, "h3", "Plan preview · Pass and step");
        const tabs = add(left, "div");
        tabs.setAttribute("role", "tablist");
        tabs.setAttribute("aria-label", "Planned steps");
        tabs.setAttribute("aria-orientation", "vertical");
        const detail = add(split, "section");
        detail.id = "mission-detail";
        detail.setAttribute("role", "tabpanel");
        detail.tabIndex = 0;
        const buttons = [];

        function select(index, focus) {
          selected = index;
          buttons.forEach((button, i) => {
            button.tabIndex = i === index ? 0 : -1;
            button.setAttribute("aria-selected", String(i === index));
          });
          const planned = plan.steps[index];
          const { step, iteration, step_index, start_offset, skip_reason } = planned;
          const result = byStep.get(index);
          detail.setAttribute("aria-labelledby", buttons[index].id);
          detail.replaceChildren();
          add(detail, "h3", "Pass " + (iteration + 1) + " · Step " + (step_index + 1));
          const fields = add(detail, "dl");
          for (const [key, value] of [
            ["Device", step.device_port], ["Command", step.command],
            ["Condition", conditions.get(step.condition)], ["Planned start", seconds(start_offset)],
            ["Delay after", skip_reason ? "Skipped" : seconds(step.delay_after)],
          ]) {
            add(fields, "dt", key, "ws-secondary");
            add(fields, "dd", value);
          }
          if (step.command === "Restricted sample") add(detail, "p", "TX · lab-only", "ws-danger");
          add(detail, "h3", results ? "Simulated result" : "Plan decision");
          const [label, note, tone] = outcomes[result?.status || (skip_reason ? "skipped" : "planned")];
          add(detail, "p", label, tone);
          add(detail, "p", skip_reason || result?.detail || note);
          if (focus) buttons[index].focus();
        }

        for (const { seq, iteration, step_index, step, start_offset, skip_reason } of plan.steps) {
          const tab = add(tabs, "button");
          tab.id = "mission-step-" + seq;
          tab.setAttribute("role", "tab");
          tab.setAttribute("aria-controls", detail.id);
          const [label, , tone] = outcomes[byStep.get(seq)?.status || (skip_reason ? "skipped" : "planned")];
          add(tab, "span", (iteration + 1) + "." + (step_index + 1), "ws-data ws-secondary");
          add(tab, "span", step.command);
          add(tab, "span", step.device_port, "ws-secondary");
          add(tab, "span", "+" + seconds(start_offset), "ws-data ws-number");
          add(tab, "strong", label, tone);
          if (step.command === "Restricted sample") add(tab, "span", "TX · lab-only", "ws-danger");
          tab.onclick = () => select(seq, true);
          buttons.push(tab);
        }
        tabs.onkeydown = event => {
          const count = buttons.length;
          const target = { ArrowUp: (selected + count - 1) % count, ArrowDown: (selected + 1) % count,
            Home: 0, End: count - 1 }[event.key];
          if (!Number.isInteger(target)) return;
          event.preventDefault();
          select(target, true);
        };
        select(selected, restoreFocus);
        add(left, "p", "Demo A connected · Demo B disconnected · Times exclude skipped delays.", "ws-secondary");
        if (results) {
          const request = add(view, "details");
          add(request, "summary", "Submitted request · Simulation " + runNumber);
          add(request, "pre", plan.text);
        }
      }

      function invoke(id) {
        if (!current || current.revision !== revision || reason(id)) return;
        if (id === runId && (!plan?.active || plan.text !== input.value)) return draft();
        try {
          const item = registry.resolve({ id, registryRevision: registry.revision, revision, documentId,
            request: { plan: input.value } }, { ...current, context: "missions" });
          if (item.handler !== id || item.dangerClass.join() !== "READ") throw Error();
        } catch {
          draft();
          message.textContent = "Command unavailable. Reopen Missions.";
          return;
        }
        if (id === reviewId) {
          draft();
          try { plan = review(input.value); }
          catch (error) {
            message.className = "ws-danger";
            message.textContent = "Rejected. " + error.message;
            editor.open = true;
            input.setAttribute("aria-invalid", "true");
            input.focus();
            return;
          }
          editor.open = false;
          availability();
          show();
        } else {
          runNumber++;
          saved.push(plan.text);
          add(history, "option", "Simulation " + runNumber + " · " + plan.mission_name);
          history.disabled = false;
          show(simulate(plan));
        }
      }
      page.onkeydown = event => {
        if (event.defaultPrevented || event.shiftKey || event.metaKey || event.altKey || event.isComposing) return;
        if ((!event.ctrlKey && event.key === "F5") || (event.ctrlKey && event.key === "Enter")) {
          event.preventDefault();
          if (!event.repeat && !run.disabled) invoke(runId);
        }
      };
      if (previousDraft === undefined) {
        loadExample();
        invoke(reviewId);
      } else {
        input.value = previousDraft;
        input.oninput();
      }
    }

    render();
    return {
      update(next) {
        if (!current || next.documentId !== current.documentId || !Number.isSafeInteger(next.revision)
            || next.revision <= current.revision) return false;
        current = { ...current, ...next };
        page.onkeydown = null;
        render(page.querySelector("textarea")?.value);
        return true;
      },
      destroy() {
        current = null;
        page.onkeydown = null;
        page.remove();
      },
    };
  }

  return Object.freeze({ version: 1, mount, examples, review, simulate });
});
