(() => {
  "use strict";

  function reload() {
    for (const id of ["machine.read", "uploadKeys.read"]) window.workspace.invoke(id, {});
  }

  CCPanel.arrange("preferences", "reset", {
    parts: [],
    says: {"preferences.reset": () => { reload(); return ""; }},
    unknown: {"preferences.reset": "Reset could not be confirmed. Reload settings to check."}
  });
  document.getElementById("document").addEventListener("workspaceCommandUnknown", event => {
    if (event.detail === "preferences.reset") reload();
  });
})();
