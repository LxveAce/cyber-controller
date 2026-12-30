(function (root) {
  "use strict";

  // The Access panels render their own fields and results.
  const api = Object.freeze({version: 1, mount: () => ({update() {}, destroy() {}})});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCAccess = api;
})(globalThis);
