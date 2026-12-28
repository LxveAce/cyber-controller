(function (root) {
  'use strict';

  // Saved layouts and links name this pane, and a layout that names a missing pane loses its
  // theme and columns with it. What it held is in the panels of Inventory.
  const mount = () => ({ update() {}, destroy() {} });

  const api = Object.freeze({ version: 1, mount });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCIdentity = api;
})(globalThis);
