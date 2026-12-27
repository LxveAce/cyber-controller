"use strict";

WorkspaceRoutes.registerExtension("preferences", "parity-exit-review", (root, context) => {
  const review = "preferences.reviewExit";
  const exit = "preferences.saveAndExit";
  const doc = root.ownerDocument;

  function add(parent, tag, text, style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  const panel = add(root, "section", "", "preferences");
  panel.setAttribute("aria-label", "Exit review");
  add(panel, "p", "Check background work and retry unsaved scans before closing. " +
    "Save edits in other windows first. This review applies only to Save and exit.");
  const bar = add(panel, "div", "", "pref-actions");
  const check = add(bar, "button", "Review exit");
  const close = add(bar, "button", "Save and exit · WRITES");
  check.type = close.type = "button";
  const detail = add(panel, "div", "", "pref-column");
  const status = add(panel, "p", "", "ws-status");
  status.setAttribute("role", "status");
  let revision = 0;
  let reviewed;

  function reset() {
    ++revision;
    reviewed = null;
    close.disabled = true;
    detail.replaceChildren();
  }

  function update(next) {
    reset();
    context = next;
    const reason = context.registry.reason(review, context);
    check.disabled = !!reason;
    status.textContent = reason || "Review exit to check whether the desktop can close.";
  }

  async function permission() {
    try {
      const result = await doc.defaultView.navigator.permissions.query({name: "screen-wake-lock"});
      return result.state;
    } catch {
      return "unknown";
    }
  }

  function show(plan) {
    detail.replaceChildren();
    add(detail, "p", plan.sleep, "ws-warning");
    add(detail, "p", plan.work.length ? "Background work" : "No tracked work running.");
    for (const line of plan.work) add(detail, "p", line);
    add(detail, "p", plan.unsaved.length ? "Scans held in memory until saved" : "No pending scan saves.");
    for (const key of plan.unsaved) add(detail, "code", key);
    for (const message of plan.blocked) add(detail, "p", message, "ws-warning");
  }

  function outcome(result) {
    const lines = [];
    if (result.saved.length) lines.push("Saved " + result.saved.join(", ") + ".");
    if (result.failed.length) lines.push("Save failed for " + result.failed.join(", ") + ".");
    if (result.unknown.length) lines.push("Save uncertain for " + result.unknown.join(", ") + ".");
    if (result.work) show(result);
    status.textContent = [...lines, result.message].join(" ");
    check.disabled = result.closing;
  }

  function cancelled() {
    reset();
    check.disabled = false;
    status.textContent = "Cancelled or refused. Review exit again before closing.";
  }

  async function run(id) {
    const plan = reviewed;
    if (id === exit && !plan) return;
    reset();
    const ticket = revision;
    check.disabled = true;
    status.textContent = id === review ? "Checking work and saves…" : "Confirm exit or cancel to keep working.";
    const confirmation = WorkspaceRoutes.confirmationSignal(doc);
    const screen = await permission();
    if (ticket !== revision) return;
    if (confirmation.aborted) return cancelled();
    if (plan && id === exit && screen !== plan.screen) {
      status.textContent = "Screen wake lock permission changed. Review exit again.";
      check.disabled = false;
      check.focus();
      return;
    }
    const request = id === review ? {screen} : {screen, proof: plan.proof};
    const {state, result} = await context.attempt(id, request);
    if (ticket !== revision) return;
    check.disabled = false;
    if (id === review && confirmation.aborted) return cancelled();
    if (state === "done" && result?.kind === "exitReview") {
      show(result);
      const reason = result.blocked[0] || context.registry.reason(exit, context);
      if (!reason) {
        reviewed = {screen, proof: result.proof};
        close.disabled = false;
      }
      status.textContent = reason || "Ready to review Save and exit. Cancel leaves the app open.";
    } else if (state === "done" && result?.kind === "exitOutcome") {
      outcome(result);
    } else if (id === review) {
      status.textContent = "Could not verify current work. Reopen Preferences and review exit again.";
    } else if (state === "refused") {
      cancelled();
    } else {
      status.textContent = "Save and close status unknown. Check the window and review exit again.";
    }
    if (!check.disabled) (close.disabled ? check : close).focus();
  }

  function cancelPlan() {
    if (reviewed) cancelled();
  }
  doc.addEventListener("cancelConfirmation", cancelPlan);
  check.onclick = () => run(review);
  close.onclick = () => run(exit);
  update(context);
  return {
    update,
    unmount() {
      reset();
      doc.removeEventListener("cancelConfirmation", cancelPlan);
      check.onclick = close.onclick = null;
      panel.remove();
    }
  };
});
