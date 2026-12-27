"use strict";

WorkspaceRoutes.registerExtension("preferences", "wire-preferences", (root, context) => {
  const doc = root.ownerDocument;
  const panel = doc.createElement("section");
  panel.className = "preferences";
  panel.setAttribute("aria-label", "Display preferences");
  root.append(panel);
  const link = doc.createElement("a");
  link.textContent = "Choose theme and row density in Appearance";
  const target = context.router.resolve("/work/settings/appearance");
  link.href = target.fallback || target.href;
  panel.append(link);

  let update = () => {};
  if (context.scope !== "equipment") {
    const label = doc.createElement("label");
    label.textContent = "Text size";
    const size = doc.createElement("select");
    label.htmlFor = size.id = "preferences-size";
    const status = doc.createElement("span");
    status.className = "ws-status";
    status.setAttribute("role", "status");
    panel.append(label, size, status);
    const choices = doc.defaultView.CCWindow.textChoice(size, context, status);
    update = next => {
      size.disabled = next.role !== "operator" || !next.capabilities?.localOnly || !next.capabilities?.madeHere;
      status.textContent = size.disabled ? "Use Preferences on this computer as an operator with remote access off."
        : "Text size saves immediately in this browser.";
      choices.load();
    };
    update(context);
  }
  return {update, unmount() { panel.remove(); }};
});
