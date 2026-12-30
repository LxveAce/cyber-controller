(function (root) {
  "use strict";

  // Saved layouts and links name this pane, and a layout that names a missing pane loses its
  // theme and columns with it. The panels of the page stand at its address too.
  const api = Object.freeze({version: 1, mount: () => ({update() {}, destroy() {}})});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCMacroHistory = api;
})(globalThis);
