"use strict";

// Two panels of the Wi-Fi page that send the test's commands through their own contexts.
for (const name of ["lanes-a", "lanes-b"]) {
  WorkspaceRoutes.registerExtension("wifi", name, (root, context) => {
    const panels = window.lanesPanels || (window.lanesPanels = {});
    panels[name] = {
      attempt: (id, request = {}) => context.attempt(id, request),
      emit: (...args) => context.emit(...args),
      // Sends a read as asked under the display revision before the one this panel was given.
      readBehind: id => context.emit({type: "invoke", command: {id, documentId: context.documentId,
        revision: context.revision - 1, registryRevision: context.registry.revision, request: {}}})
    };
    const read = root.ownerDocument.createElement("button");
    read.type = "button";
    read.textContent = "Read sample in " + name;
    read.onclick = async () => {
      const outcome = await context.attempt("lanes.read", {});
      read.dataset.outcome = outcome.state + ":" + (outcome.result?.count ?? "");
    };
    root.append(read);
    return {update() {}, unmount() {}};
  });
}
