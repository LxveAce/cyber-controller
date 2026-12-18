"use strict";

WorkspaceRoutes.registerExtension("receivers", "power-lease", (root, initial) => {
  const check = "receivers.sleep.check";
  const enable = "receivers.sleep.enable";
  const cancel = "receivers.sleep.cancel";
  const life = new AbortController();
  const {signal} = life;
  const doc = root.ownerDocument;
  let context, blocked, latest, expiry;
  let busy = false;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  root.className = "receivers";
  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Computer sleep");
  add(root, "p", "Ask Windows to prevent idle sleep while receivers are in use. " +
    "The display can turn off. The time limit continues even when you leave this page.", "rx-result");
  const form = add(root, "div", "", "rx-actions");
  const minutes = add(add(form, "label", "Time limit in minutes (1–120)"), "input");
  minutes.type = "number";
  minutes.min = "1";
  minutes.max = "120";
  minutes.value = "30";
  minutes.required = true;
  const jobs = add(add(form, "label", "Include tracked background jobs"), "input");
  jobs.type = "checkbox";
  jobs.checked = true;

  const bar = add(root, "div", "", "rx-bar");
  const buttons = new Map();
  for (const [id, text] of [[check, "Check sleep request"], [enable, "Keep computer awake · WRITES"],
    [cancel, "Cancel sleep request"]]) {
    const button = add(bar, "button", text, id === enable ? "ws-warning" : "");
    button.type = "button";
    button.addEventListener("click", () => run(id), {signal});
    buttons.set(id, button);
  }
  const status = add(root, "p", "", "rx-result");
  status.setAttribute("role", "status");
  const hint = add(root, "p", "", "rx-result");
  hint.id = "sleep-request-hint";

  function controls() {
    const active = latest?.active;
    const unavailable = latest?.state === "unsupported";
    minutes.disabled = jobs.disabled = !!blocked || busy || !!active || unavailable;
    const invalid = !minutes.validity.valid;
    hint.textContent = blocked || (busy ? "Waiting for the desktop." : unavailable ?
      "Use a supported Windows desktop." : active ? "Cancel before changing the time limit or jobs." :
      invalid ? "Enter a whole number from 1 to 120." : "Check for an active request before cancelling.");
    for (const [id, button] of buttons) {
      const reason = blocked || context.registry.reason(id, context);
      button.disabled = !!reason || busy || (id === cancel && !active) ||
        (id === enable && (invalid || !!active || unavailable));
      button.setAttribute("aria-describedby", hint.id);
      button.title = button.disabled ? reason || hint.textContent : "";
      if (button.disabled) delete context.requests[id];
      else if (id === enable) context.requests[id] = {minutes: minutes.valueAsNumber, includeJobs: jobs.checked};
      else context.requests[id] = id === cancel ? {generation: latest.generation} : {};
    }
  }

  function show(data) {
    clearTimeout(expiry);
    latest = data;
    if (data?.active) {
      minutes.value = String(data.minutes);
      jobs.checked = data.includeJobs;
      const state = data.state === "held" ? "Windows accepted the request." : "Waiting for work. No sleep request held.";
      const counts = "Receiver claims · " + data.claims +
        (data.includeJobs ? " · Tracked jobs · " + data.jobs : " · Background jobs excluded");
      status.textContent = "Last check · " + state + " " + counts + " · " +
        data.secondsLeft + " seconds left of " + data.minutes + " min.";
      expiry = setTimeout(() => {
        status.textContent = "Time limit reached. Check the sleep request for the latest state.";
      }, data.secondsLeft * 1000);
    } else {
      status.textContent = ({
        off: "Off. This app has no sleep request.",
        cancelled: "Sleep request cancelled.",
        expired: "The time limit expired. The sleep request ended.",
        denied: "Windows denied the request. Check power policy before trying again.",
        unsupported: "Sleep requests are unavailable on this host.",
      })[data?.state] || "Sleep request state unknown. Check the desktop power status.";
    }
    controls();
  }

  async function run(id) {
    const request = context.requests[id];
    if (!request || busy) return;
    const source = context;
    const opener = buttons.get(id);
    const restore = doc.activeElement === opener;
    busy = true;
    controls();
    const reply = await source.attempt(id, request);
    if (signal.aborted || context !== source) return;
    busy = false;
    if (reply.state === "done") show(reply.result);
    else {
      show(null);
      if (reply.state === "refused") status.textContent = "Cancelled or refused. Check the sleep request again.";
    }
    if (restore && doc.activeElement === doc.body) {
      (opener.disabled ? buttons.get(check) : opener).focus();
    }
  }

  function update(next) {
    context = next;
    blocked = !CCHostAdapters.isDesktop(next.host) ? "Open the Windows desktop app to manage sleep." :
      next.denied ? "Access denied." : next.stale || next.connected === false ?
        "Reconnect to check the sleep request." : next.registry.reason(check, next);
    busy = false;
    latest = null;
    clearTimeout(expiry);
    status.textContent = blocked ? "" : "Check the current request or choose a time limit.";
    controls();
  }

  minutes.addEventListener("input", controls, {signal});
  jobs.addEventListener("change", controls, {signal});
  root.closest("#document")?.addEventListener("result", ({detail}) => {
    if (!busy && !blocked && detail?.kind === "hostSleep") show(detail);
  }, {signal});
  doc.addEventListener("stopRequested", () => {
    show(null);
    status.textContent = "Stop requested. Check whether the sleep request ended.";
  }, {signal});
  update(initial);
  return {update, unmount() {
    life.abort();
    clearTimeout(expiry);
    for (const id of buttons.keys()) delete context.requests[id];
    root.replaceChildren();
  }};
});
