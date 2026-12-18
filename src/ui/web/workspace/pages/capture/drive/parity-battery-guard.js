"use strict";

WorkspaceRoutes.registerExtension("drive", "parity-battery-guard", (root, context) => {
  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const life = new AbortController();
  const choices = new Map();
  const read = "drive.power";
  const write = "drive.protect";
  let computer = "host";
  let busy = false;
  let serial = 0;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "ws-drive drive-body");
  panel.setAttribute("aria-label", "Battery protection");
  const status = add(panel, "div", "", "drive-line drive-heading");
  status.setAttribute("role", "status");
  const power = add(status, "strong", "Checking power…");
  const warning = add(status, "span", "", "ws-warning");
  const controls = add(panel, "div", "", "drive-line");
  const platform = add(add(controls, "label", "Platform "), "select");
  add(platform, "option", "This computer").value = "host";
  for (const name of ["Windows", "macOS", "Linux"]) add(platform, "option", name).value = name;
  const policy = add(add(controls, "label", "Critical charge "), "select");
  add(policy, "option", "Continue recording").value = "continue";
  add(policy, "option", "Save and stop").value = "stop";
  const check = add(controls, "button", "Preview power policy");
  const apply = add(controls, "button", "Apply power policy · WRITES", "ws-danger");
  check.type = apply.type = "button";
  const preview = add(panel, "p");
  const reason = add(panel, "p", "", "ws-secondary");
  const storage = add(panel, "p");
  const last = add(panel, "p");
  const result = add(panel, "p");
  result.setAttribute("role", "status");
  const notice = add(panel, "p", "", "ws-warning");
  notice.setAttribute("role", "alert");
  add(panel, "p", "Drive checkpoints automatically at 5% or below without confirmed charging. " +
    "Choices last for this page. Apply once after review. The computer stays on.", "ws-secondary");

  function invalidate() {
    delete context.requests[write];
    apply.disabled = true;
  }

  function ready() {
    const denied = context.registry.reason(read, context);
    check.disabled = platform.disabled = policy.disabled = !!denied || busy;
    apply.disabled = busy || !context.requests[write] || !!context.registry.reason(write, context);
    if (denied) reason.textContent = denied;
  }

  function show(data) {
    computer = data.host;
    const charge = data.percent == null ? "Charge unknown" : data.percent + "%";
    power.textContent = charge + " · " + data.charging + " · This computer runs " + computer + ".";
    warning.textContent = data.blocked ? "Critical battery. Start drive blocked. Connect power." :
      ["critical", "low"].includes(data.level) ? "Low battery. Check power before starting." :
      data.level === "unknown" ? "Battery level unknown." : "";
    preview.textContent = data.preview;
    reason.textContent = data.reason || context.registry.reason(write, context) || "";
    storage.className = data.risk ? "ws-warning" : "";
    storage.textContent = data.active || data.final ? "Recording " + data.record + " · " +
      (data.active ? "Active" : "Stopped") + " · " + (data.risk || data.pending + " pending.") :
      "No active recording.";
    const point = data.last;
    last.textContent = "Last successful checkpoint · " + (point ?
      new Date(point.at * 1000).toISOString() + " · " + point.record + " · " +
      point.rows + (point.rows === 1 ? " row" : " rows") : "Unknown");
    result.className = data.outcome && data.outcome !== "saved" ? "ws-warning" : "";
    result.textContent = {
      saved: data.active ? "Checkpoint saved. Recording continues." :
        data.final === "stopped" ? "Recording saved and stopped." : "Final save status unknown.",
      incomplete: "Recording stopped. Final save incomplete. Check recovery before resuming.",
      failed: "Checkpoint failed. Check storage and retry.",
      changed: "Checkpoint saved. Power changed. Recording continues."
    }[data.outcome] || "";
    if (data.action) context.requests[write] = data.action;
    else invalidate();
    ready();
  }

  async function run(id, automatic = false) {
    if (busy || life.signal.aborted || context.registry.reason(id, context)) return;
    const request = context.requests[id];
    if (!request) return;
    const ticket = ++serial;
    if (!automatic) notice.textContent = "";
    if (id === read && !automatic) invalidate();
    busy = id === write;
    ready();
    const reply = await context.attempt(id, request);
    if (life.signal.aborted || ticket !== serial) return;
    busy = false;
    if (reply.state !== "done") {
      const message = doc.getElementById("command-announcement").textContent;
      if (id === read) {
        invalidate();
        notice.textContent = "Power reading unavailable. Preview again.";
      } else if (reply.state === "unknown") {
        invalidate();
        notice.textContent = "Save status unknown. Refresh Drive before trying again.";
      } else if (message.startsWith("Refused.")) {
        invalidate();
        notice.textContent = message;
      } else notice.textContent = "Review cancelled.";
    }
    ready();
    if (id === write) (apply.disabled ? check : apply).focus();
  }

  function draft() {
    invalidate();
    context.requests[read] = {platform: platform.value, policy: policy.value};
  }

  const selected = () => platform.value === "host" ? computer : platform.value;
  platform.onchange = () => {
    policy.value = choices.get(selected()) || "continue";
    draft();
    run(read);
  };
  policy.onchange = () => {
    choices.set(selected(), policy.value);
    draft();
    run(read);
  };
  check.onclick = () => run(read);
  apply.onclick = () => run(write);

  host.addEventListener("result", ({detail}) => {
    if (detail?.kind === "powerReview") show(detail);
    if (detail?.kind === "driveCheck" || (detail?.kind === "driveStatus" && detail.record)) {
      if (!doc.querySelector("dialog[open]")) run(read, true);
    }
    if (["driveHalted", "driveEnded", "driveStarted"].includes(detail?.kind)) invalidate();
  }, {signal: life.signal});

  function update(next) {
    ++serial;
    context = next;
    busy = false;
    draft();
    ready();
    if (check.disabled) {
      power.textContent = "Power unavailable.";
      warning.textContent = storage.textContent = last.textContent = result.textContent = "";
      preview.textContent = notice.textContent = "";
    }
  }

  update(context);
  return {update, unmount() {
    life.abort();
    panel.remove();
  }};
});
