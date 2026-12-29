(function (root) {
  "use strict";

  // The panels of this page draw everything on it. Its two web sign-in commands still need a
  // manifest, and a manifest needs this file beside it.
  const api = Object.freeze({version: 1, mount: () => ({update() {}, destroy() {}})});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCAccess = api;
})(globalThis);
