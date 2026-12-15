window.CCViews = window.CCViews || {};
window.CCViews["operate-macros"] = function (ctx) {
  "use strict";
  const { ensureSocket, refreshSafetyState, notifyDesktop, whenFirstShown } = ctx;

  // macro_editor.js owns the list and editor. The surrounding page
  // supplies the existing controls and the shared socket.
  function initMacros() {
    var root = document.getElementById("macro-editor-root");
    if (!root || !window.CCMacroEditor) return;
    var editor = window.CCMacroEditor.mount(document, root, {
      fetch: window.fetch.bind(window),
      csrf: function () { return window.CSRF_TOKEN || ""; },
      parts: {
        body: document.getElementById("macros-body"),
        count: document.getElementById("macros-count"),
        device: document.getElementById("macro-device"),
        consent: document.getElementById("macro-consent"),
        stop: document.getElementById("macro-stop"),
        tools: document.getElementById("macro-tools"),
        status: document.getElementById("macro-status"),
      },
      socket: ensureSocket(),
      onGated: refreshSafetyState,
      notify: notifyDesktop,
    });
    window.__macroSyncDevices = editor.setDevices;
    // The list is read when the Macros tab is first opened. Listing an encrypted macro costs
    // a key derivation, and a page that never shows the tab should not pay for it.
    whenFirstShown(document.getElementById("subpanel-operate-macros"), editor.load);
  }
  initMacros();
};
