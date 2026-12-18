"use strict";

WorkspaceRoutes.registerExtension("protection", "setup", (root, context) => {
  const id = "protection.prepareReview";
  const life = new AbortController();
  const {signal} = life;
  let pending = false;

  function add(parent, tag, text = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  }

  root.setAttribute("role", "region");
  root.setAttribute("aria-label", "Local protection setup");
  root.setAttribute("data-workspace", "");
  Object.assign(root.style, {display: "grid", gap: "var(--ws-gap-sm)", overflowWrap: "anywhere"});
  const steps = add(root, "div");
  const fields = add(root, "div");
  Object.assign(fields.style, {display: "flex", flexWrap: "wrap", alignItems: "end",
    gap: "var(--ws-gap-md)"});

  function choice(label) {
    const field = add(fields, "label", label);
    Object.assign(field.style, {display: "grid", gap: "var(--ws-gap-xs)"});
    const select = add(field, "select");
    select.addEventListener("change", refresh, {signal});
    return select;
  }

  function fill(select, options, label) {
    const previous = select.value;
    select.replaceChildren();
    for (const value of options) add(select, "option", label(value)).value = value;
    select.value = options.includes(previous) ? previous : options[0];
  }

  const chip = choice("Chip");
  const size = choice("Flash size");
  const variant = choice("Layout");
  const button = add(fields, "button");
  button.type = "button";
  const warning = add(root, "div", "An installed, armed switch can permanently erase data or " +
    "prevent the board from booting. Provisioning requires separate approval.");
  warning.className = "ws-warning";
  const status = add(root, "div");
  status.setAttribute("role", "status");
  const receipt = add(root, "div");
  receipt.className = "ws-data";

  function unavailable() {
    return context.registry.reason(id, context) ||
      (context.connected !== true && "Reconnect to review a bundle.") ||
      ((context.madeHere !== true || context.localOnly !== true) &&
        "Open Protection on this computer with remote access off.");
  }

  function refresh() {
    const reason = unavailable() || (!steps.textContent && "Loading supported layouts…");
    if (reason || pending) delete context.requests[id];
    else context.requests[id] = {chip: chip.value, flash_size: size.value, variant: variant.value};
    for (const node of [chip, size, variant, button]) node.disabled = Boolean(reason || pending);
    receipt.replaceChildren();
    status.textContent = reason || (pending ? "Checking the local layout and runtime…" :
      "This review does not read the board. The saved bundle cannot be flashed.");
  }

  button.addEventListener("click", async () => {
    const draft = context.requests[id];
    if (!draft || pending || signal.aborted) return;
    const active = context;
    pending = true;
    refresh();
    let outcome;
    try {
      outcome = await active.attempt(id, draft);
    } catch {
      outcome = {state: "unknown"};
    }
    if (signal.aborted || active !== context) return;
    pending = false;
    refresh();
    if (root.ownerDocument.activeElement === root.ownerDocument.body) button.focus();
    const result = outcome.result;
    if (outcome.state === "refused") {
      status.textContent = "No bundle created. Check the choices before trying again.";
    } else if (outcome.state === "done" && result?.flashable === false &&
               result.bundleRef && /^[a-f0-9]{64}$/.test(result.sha256)) {
      status.textContent = "Review saved locally. No board write requested. This bundle cannot be flashed.";
      add(receipt, "div", "Bundle · " + result.bundleRef);
      add(receipt, "div", "SHA-256 · " + result.sha256);
    } else {
      status.textContent = "Save status unknown. Check the local protection folder before retrying.";
    }
  }, {signal});

  async function update(next) {
    delete context.requests[id];
    context = next;
    pending = false;
    steps.textContent = "";
    root.setAttribute("data-theme", root.ownerDocument.body?.dataset.theme || "dark");
    const command = context.registry.commands.find(item => item.id === id);
    button.textContent = command ? command.label + " · " + command.dangerClass.join(" + ") :
      "Prepare review bundle";
    refresh();
    if (unavailable()) return;
    let choices;
    try {
      choices = await next.invoke("protection.steps", {});
    } catch {
      choices = null;
    }
    if (signal.aborted || next !== context) return;
    if (!choices?.chips?.length || !choices.sizes?.length || !choices.variants?.length) {
      status.textContent = "Layouts unavailable. Reopen Protection to try again.";
      return;
    }
    fill(chip, choices.chips, value => value.toUpperCase());
    fill(size, choices.sizes, value => value.replace("MB", " MB"));
    fill(variant, choices.variants, value => value[0].toUpperCase() + value.slice(1));
    steps.textContent = choices.steps;
    refresh();
  }

  update(context);
  return {update, unmount() {
    life.abort();
    delete context.requests[id];
    root.replaceChildren();
  }};
});
