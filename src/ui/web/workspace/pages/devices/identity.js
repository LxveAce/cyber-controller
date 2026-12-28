(function (root) {
  'use strict';

  // Saved layouts and links name this pane, and a layout that names a missing pane loses its
  // theme and columns with it. What it held is in a panel of Inventory, below the first screen,
  // so the address opens there.
  function mount(host) {
    const doc = host.ownerDocument;
    const drawn = new MutationObserver(land);
    function land() {
      // Before its rows are drawn the panel is too short to be brought up.
      const read = doc.querySelector('[data-result="boardGate.read"]');
      if (!read?.hasChildNodes()) return;
      drawn.disconnect();
      const panel = read.closest('section');
      panel.tabIndex = -1;
      panel.focus({ preventScroll: true });
      panel.scrollIntoView({ block: 'start' });
    }
    drawn.observe(doc.getElementById('document'), { childList: true, subtree: true });
    return { beside: true, update() {}, destroy() { drawn.disconnect(); } };
  }

  const api = Object.freeze({ version: 1, mount });
  if (typeof module === 'object' && module.exports) module.exports = api;
  else root.CCIdentity = api;
})(globalThis);
