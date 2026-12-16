(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    root.CCDevelopment = api;
    api.forget(() => root.localStorage);
  }
})(globalThis, function () {
  "use strict";

  // This browser's own choice of GUI was kept under this key. It sent the app's addresses to the
  // existing pages whatever the app chose. Settings / Appearance alone decides now, so a choice
  // left here is cleared.
  const key = "cc.workspace";

  function forget(storage) {
    try {
      storage().removeItem(key);
    } catch {
      // Blocked storage keeps the old value, and nothing reads it.
    }
  }

  return Object.freeze({version: 1, forget});
});
