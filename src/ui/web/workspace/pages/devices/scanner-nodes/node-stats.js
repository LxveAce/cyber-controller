WorkspaceRoutes.registerExtension("scanner-nodes", "node-stats", function mount(root) {
  "use strict";
  root.textContent = "Rejected adds damaged, unusable and unknown lines. A board starts with fresh counts " +
    "when it reconnects. Not reported means the board has yet to send a status report.";
  return {update() {}, unmount() { root.textContent = ""; }};
});
