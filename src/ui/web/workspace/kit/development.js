(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    root.CCDevelopment = api;
    const next = api.handoff(root.location, () => root.localStorage);
    if (next) {
      // Keep the workspace from starting on a page that is being left.
      root.document.getElementById("workspace-config")?.remove();
      root.location.replace(next);
    }
  }
})(globalThis, function () {
  "use strict";

  // Settings / Appearance keeps this browser's choice under this key.
  const key = "cc.workspace";
  const existing = "/reform?workspace=legacy";

  // Where this browser goes instead of the workspace when the app opens, or null to stay.
  // Only the app's own entry addresses hand off, so every workspace page stays reachable.
  function handoff(location, storage) {
    if (!["/", "/reform"].includes(location.pathname) || location.search) return null;
    let choice;
    try {
      choice = storage().getItem(key);
    } catch {
      return null;
    }
    return choice === "legacy" ? existing + location.hash : null;
  }

  return Object.freeze({version: 1, handoff});
});
