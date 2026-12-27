(function (root) {
  "use strict";

  // Saved layouts still address this pane. Preferences supplies its panels.
  function mount() {
    return { update() {}, destroy() {} };
  }

  const equipment = Object.freeze({ version: 1, mount });
  if (typeof module === "object" && module.exports) module.exports = equipment;
  else root.CCEquipment = equipment;
})(globalThis);
