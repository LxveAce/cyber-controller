"use strict";

WorkspaceRoutes.registerExtension("notifications", "parity-alert-policy", (root, initial) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const life = new AbortController();
  let context = initial;
  let snapshot;
  let busy = false;
  let restoring = false;
  let dirty = false;
  const commands = new Map();

  function add(parent, tag, text = "", className = "") {
    const el = doc.createElement(tag);
    el.textContent = text;
    el.className = className;
    parent.append(el);
    return el;
  }

  function action(parent, name, label, request) {
    const button = add(parent, "button", label);
    button.type = "button";
    const id = "driveAlerts." + name;
    commands.set(id, {button, request});
    button.onclick = () => run(id);
    return button;
  }

  function number(parent, label, min, max, value) {
    const input = add(add(parent, "label", label), "input");
    input.setAttribute("aria-label", label);
    Object.assign(input, {type: "number", min, max, value, required: true});
    return input;
  }

  function choice(parent, label) {
    const select = add(add(parent, "label", label), "select");
    select.setAttribute("aria-label", label);
    return select;
  }

  function summary(p) {
    const timing = p.again ? "repeat after " + Math.max(600, p.again) + " s" : "repeats off";
    return (p.enabled ? "" : "Alerts off · ") + p.minimum + " or higher · " + p.floor +
      " dBm · " + timing + " · " + p.categories.join(", ") + " · sounds " +
      (p.tones ? "on" : "off") + " · " + p.overrides + " custom assignments · " + p.muted + " muted";
  }

  const panel = add(root, "section", "", "notifications");
  panel.setAttribute("aria-label", "Drive alert policy");
  const bar = add(panel, "div", "", "notice-line notice-bar");
  const status = add(bar, "p", "Loading drive preferences…", "ws-status");
  status.setAttribute("role", "status");
  const reload = action(bar, "load", "Reload drive alerts", () => ({}));
  const body = add(panel, "fieldset");
  const left = add(body, "div", "", "notice-column");
  const right = add(body, "div", "", "notice-column");

  function group(parent, heading) {
    const section = add(parent, "section");
    add(section, "h3", heading);
    return add(section, "div", "", "notice-fields");
  }

  const prefs = group(left, "Drive thresholds");
  const active = add(prefs, "p");
  const local = add(prefs, "p");
  const fields = add(prefs, "div", "", "notice-line");
  const minimum = choice(fields, "Minimum confidence");
  for (const grade of ["low", "medium", "high"]) add(minimum, "option", grade).value = grade;
  const floor = number(fields, "Signal floor (dBm)", -127, 0, -100);
  const again = number(fields, "Repeat after (s)", 0, 86400, 0);
  add(prefs, "p", "Zero turns repeats off. Returning devices need at least 600 seconds. Fixed devices do not repeat. Incidents can take longer.", "ws-secondary");
  const version = () => ({versionKey: snapshot.versionKey});
  const thresholds = () => ({...version(), minimum: minimum.value, floor: floor.valueAsNumber,
    again: again.valueAsNumber});
  const save = action(prefs, "save", "Save drive thresholds · WRITES", thresholds);

  const example = group(left, "Saved Bluetooth example");
  add(example, "p", "Replay two sightings at −68 dBm with a high confidence Axon match. The same interval applies to the selected Bluetooth notice. Replay runs locally without scanning or saving evidence.");
  const clock = add(example, "div", "", "notice-line");
  const elapsed = number(clock, "Between sightings (s)", 1, 86400, 900);
  const pause = number(clock, "Unobserved time (s)", 0, 86400, 360);
  pause.required = false;
  add(example, "p", "Leave unobserved time blank if listening was interrupted for an unknown duration.", "ws-secondary");
  const defaults = add(add(example, "label", "Preview category, tone and mute defaults"), "input");
  defaults.setAttribute("aria-label", "Preview category, tone and mute defaults");
  defaults.type = "checkbox";
  defaults.parentNode.prepend(defaults);
  const replay = action(example, "preview", "Replay Bluetooth history", () => ({
    ...thresholds(), elapsed: elapsed.valueAsNumber, notice: picker.value,
    pause: pause.value === "" ? -1 : pause.valueAsNumber, defaults: defaults.checked
  }));
  const output = add(example, "div", "", "notice-fields");
  output.setAttribute("aria-live", "polite");
  const reset = action(example, "reset", "Restore alert defaults · WRITES", version);
  reset.hidden = true;

  const notices = group(right, "Current drive notices");
  const health = add(notices, "p");
  const picker = choice(notices, "Notice");
  const silenceState = add(notices, "p");
  const duration = choice(notices, "Silence for");
  add(duration, "option", "This drive only").value = "session";
  add(duration, "option", "This and future drives").value = "saved";
  const selected = () => snapshot?.notices.find(row => row.notice === picker.value);
  const silence = action(notices, "silence", "Silence notice · WRITES", () => ({
    ...version(), notice: picker.value, duration: duration.value, undo: selected().duration !== "off"
  }));
  const scope = group(right, "What gets recorded");
  const counts = add(scope, "p");
  add(scope, "p", "Drive exclusions filter matching names or addresses before recording and alert evidence. They do not erase earlier records or filter other sources.");
  add(scope, "p", "Silence affects notices for that address. Matching observations and local evidence can still be saved. Category mutes affect sound only.");

  function sync() {
    body.disabled = busy || !snapshot;
    reload.disabled = busy;
    const item = selected();
    const undo = item && item.duration !== "off";
    if (undo) duration.value = item.duration;
    duration.options[1].disabled = !undo && snapshot?.saved >= 32;
    if (!undo && duration.options[1].disabled) duration.value = "session";
    duration.disabled = !item || !!item.reason || !!undo;
    picker.disabled = !item;
    silence.textContent = (undo ? "Undo silence" : "Silence notice") + " · WRITES";
    silenceState.textContent = item?.reason || (!item ? "No current notice selected." :
      item.duration === "saved" ? "Silenced for this and future drives." :
      undo ? "Silenced until this drive ends." : duration.options[1].disabled ?
      "Saved list full. Only this drive is available." : "No individual silence.");
    reset.hidden = !restoring;
    const invalid = !floor.validity.valid || !again.validity.valid;
    const issues = new Map([
      [save, invalid && "Enter valid thresholds."],
      [replay, (invalid || !elapsed.validity.valid || !pause.validity.valid ||
        pause.valueAsNumber > elapsed.valueAsNumber) && "Check thresholds and listening intervals."],
      [reset, !restoring && "Replay with defaults first."],
      [silence, !item ? "Select a current notice." : item.reason]
    ]);
    for (const [id, {button, request}] of commands) {
      const reason = context.registry.reason(id, context) ||
        (button !== reload && !snapshot && "Reload drive alerts.") || issues.get(button);
      button.disabled = !!reason || busy;
      button.title = reason || "";
      if (reason || busy) delete context.requests[id];
      else context.requests[id] = request();
    }
    if (dirty && !busy) status.textContent = issues.get(replay) || "Pending changes. Replay to compare with local preferences.";
  }

  function clearPreview() {
    output.replaceChildren();
    restoring = false;
  }

  function display(data) {
    const chosen = picker.value;
    snapshot = data;
    clearPreview();
    if (data.action === "load" || data.action === "save") {
      minimum.value = data.local.minimum;
      floor.value = data.local.floor;
      again.value = data.local.again;
    }
    if (data.action === "reset" || data.action === "load") defaults.checked = false;
    dirty = false;
    active.textContent = data.active ? "Active drive · " + summary(data.active) :
      data.watchAvailable ? "No active drive." : "Drive status unavailable.";
    local.textContent = (data.written ? "Saved locally" : "Until the app closes") +
      " · Next drive · " + summary(data.local);
    counts.textContent = data.excluded + " drive exclusions · " + data.saved + " local silence entries";
    health.textContent = data.dropped || data.errors ?
      "Incomplete input. " + data.dropped + " dropped, " + data.errors + " errors. Returns are uncertain." :
      data.quiet ? "Quiet mode is on." : data.notices.length ? "Latest notices first." : "No current notices.";
    picker.replaceChildren();
    for (const row of data.notices) {
      add(picker, "option", row.label + " · " + row.transport + " · " +
        new Date(row.at * 1000).toISOString() + " · " + row.notice.slice(0, 8)).value = row.notice;
    }
    if (data.notices.some(row => row.notice === chosen)) picker.value = chosen;
    duration.value = "session";
    status.textContent = !data.written ? "Preferences apply only until the app closes." :
      ({load: "Drive preferences loaded.", save: "Thresholds saved for future drives.",
        reset: "Defaults restored. Past evidence kept.", silence: "Notice preference updated."})[data.action];
  }

  function showReplay(data) {
    clearPreview();
    restoring = data.draft.defaults;
    add(output, "p", "Effective preview · " + summary(data.policy));
    for (const line of data.cases.effective.history) add(output, "p", line);
    for (const [name, label] of [["effective", "Pending policy"], ["silenced", "Silenced"], ["excluded", "Excluded"]]) {
      const result = data.cases[name];
      add(output, "p", label + " · " + result.admitted + " admitted · " + result.evidence +
        " evidence records · " + result.notices + " notices");
    }
    if (data.selected) {
      const {confidence, peak, replay} = data.selected;
      const strength = peak == null ? "unknown signal" : peak + " dBm";
      add(output, "p", "Selected notice on the next drive · " + confidence + " · " +
        strength + " · " + replay.history.at(-1));
    }
    if (restoring) {
      add(output, "p", "Default tones · " + data.fallbacks.join(", "));
      add(output, "p", "Restore changes categories, sounds and mutes only. Uncheck the preview to undo it.");
    }
    dirty = false;
    status.textContent = "Preview only. Local preferences unchanged.";
  }

  panel.addEventListener("input", event => {
    if (notices.contains(event.target)) {
      if (event.target === picker) {
        duration.value = "session";
        clearPreview();
        status.textContent = "Notice changed. Replay to check the new selection.";
      }
    } else {
      dirty = true;
      clearPreview();
    }
    sync();
  });

  async function run(id) {
    const current = context;
    const request = context.requests[id];
    if (!request || busy) return;
    const opener = doc.activeElement;
    busy = true;
    sync();
    const reply = await current.attempt(id, request);
    if (life.signal.aborted || context !== current) return;
    busy = false;
    sync();
    if (reply.state !== "done") {
      if (reply.state === "unknown") {
        snapshot = null;
        clearPreview();
        sync();
        status.textContent = "Change unconfirmed. Reload drive alerts before trying again.";
      } else status.textContent = "Cancelled or refused. Reload drive alerts if the selection changed.";
    }
    if (opener?.isConnected && doc.activeElement === doc.body) {
      (opener.hidden || opener.disabled ? reload : opener).focus();
    }
  }

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "driveAlertPolicy") {
      display(detail);
      sync();
      if (detail.action === "reset" || detail.action === "silence") {
        host.querySelector('[data-command="notifications.load"]:enabled')?.click();
        if (detail.action === "reset") context.attempt("policy.load", {});
      }
    } else if (detail?.kind === "driveAlertPreview") {
      if (detail.draft.versionKey !== snapshot?.versionKey || detail.draft.notice !== picker.value) return;
      showReplay(detail);
      sync();
    } else if (detail?.kind === "policyLoaded" && !snapshot) {
      run("driveAlerts.load");
    } else if (["policySaved", "preferencesSaved"].includes(detail?.kind)) {
      snapshot = null;
      clearPreview();
      sync();
      status.textContent = "Preferences changed. Reload drive alerts.";
    }
  }, {signal: life.signal});

  sync();
  return {
    update(next) {
      context = next;
      snapshot = null;
      busy = false;
      clearPreview();
      picker.replaceChildren();
      active.textContent = local.textContent = counts.textContent = health.textContent = "";
      status.textContent = "Session changed. Reload drive alerts.";
      sync();
    },
    unmount() {
      life.abort();
      for (const id of commands.keys()) delete context.requests[id];
      panel.remove();
    }
  };
});
