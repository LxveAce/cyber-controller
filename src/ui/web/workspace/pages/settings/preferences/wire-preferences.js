"use strict";

WorkspaceRoutes.registerExtension("preferences", "wire-preferences", (root, context) => {
  // Discard restores the saved display. The parent's Retry loading opens machine settings.
  const load = "preferences.discard";
  const save = "preferences.save";
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  let saved;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = style;
    parent.append(node);
    return node;
  }

  if (context.scope === "equipment") {
    const link = add(root, "a", "Open display preferences");
    link.href = "/work/settings/preferences";
    return {update() {}, unmount() { link.remove(); }};
  }

  const panel = add(root, "section", "", "preferences");
  panel.setAttribute("aria-label", "Display preferences");
  const fields = add(panel, "div", "", "pref-actions");

  function choice(key, label, options) {
    const caption = add(fields, "label", label);
    const select = add(fields, "select");
    caption.htmlFor = select.id = "preferences-" + key;
    for (const value of options) {
      add(select, "option", value[0].toUpperCase() + value.slice(1)).value = value;
    }
    return select;
  }

  const theme = choice("theme", "Theme", ["dark", "light"]);
  const density = choice("density", "Row density", ["default", "compact", "touch"]);
  const size = choice("size", "Text size", []);
  const sizeStatus = add(fields, "span", "", "ws-status");
  sizeStatus.setAttribute("role", "status");
  const displayChoices = doc.defaultView.CCWindow.textChoice(size, context, sizeStatus);
  const actions = add(panel, "div", "", "pref-actions");
  const apply = add(actions, "button");
  const reload = add(actions, "button", "Reload preferences");
  apply.type = reload.type = "button";
  const status = add(actions, "p", "", "ws-status ws-secondary");
  status.setAttribute("role", "status");

  function draft() {
    const denied = context.registry.reason(save, context);
    const changed = saved && (theme.value !== saved.theme || density.value !== saved.density);
    theme.disabled = density.disabled = !saved || !!denied;
    apply.disabled = theme.disabled || !changed;
    context.requests[save] = apply.disabled ? null : {changes: JSON.stringify({
      revision: saved.revision, theme: theme.value, density: density.value
    })};
    if (saved) {
      status.textContent = denied || (changed ? "Unsaved changes. Reload to discard them." :
        "Revision " + saved.revision + ". These settings apply only to your workspace.");
    }
  }

  function display({detail}) {
    if (detail?.kind !== "displayPreferences" || context.registry.reason(load, context) ||
        (saved && detail.revision < saved.revision)) return;
    saved = detail;
    theme.value = saved.theme;
    density.value = saved.density;
    context.appearance.profile(saved, saved.revision);
    draft();
  }

  async function read() {
    const current = context;
    const result = await context.invoke(load, context.requests[load]);
    if (!signal.aborted && current === context && !result && !saved) {
      status.textContent = "Display preferences unavailable. Reload to try again.";
    }
  }

  function update(next) {
    context = next;
    size.disabled = !!context.registry.reason(save, context);
    sizeStatus.textContent = size.disabled ? "" : "Text size saves immediately in this browser.";
    displayChoices.load();
    const command = context.registry.commands.find(item => item.id === save);
    apply.hidden = !command;
    apply.textContent = command?.menuPath.at(-1) || "";
    saved = null;
    theme.selectedIndex = density.selectedIndex = -1;
    context.requests[load] = {};
    draft();
    const reason = context.registry.reason(load, context);
    reload.disabled = !!reason;
    status.textContent = reason || "Loading display preferences…";
    if (!reason) return read();
  }

  doc.getElementById("document").addEventListener("result", display, {signal});
  fields.addEventListener("input", () => {
    context.emit("cancelConfirmation");
    draft();
  }, {signal});
  reload.addEventListener("click", read, {signal});
  apply.addEventListener("click", async () => {
    const request = context.requests[save];
    if (request) await context.invoke(save, request);
  }, {signal});

  update(context);
  return {
    update,
    unmount() {
      life.abort();
      delete context.requests[load];
      delete context.requests[save];
      panel.remove();
    }
  };
});
