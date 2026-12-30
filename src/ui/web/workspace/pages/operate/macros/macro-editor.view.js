"use strict";

// What the editor needs of this panel: the firmwares to choose from, and a way to read a macro
// back. A read the page sends itself is printed in Raw, and a step can hold a password.
CCPanel.view("macro-editor", (host, api) => {
  const doc = host.ownerDocument;
  host.hidden = true;
  function reopen(event) {
    const button = api.control(event.detail);
    host.append(button);
    (button.closest("button") || button.querySelector("button")).click();
  }
  doc.addEventListener("macroReopen", reopen);
  return {
    update(firmwares) {
      doc.dispatchEvent(new doc.defaultView.CustomEvent("macroFirmwares", {detail: firmwares}));
    },
    destroy() {
      doc.removeEventListener("macroReopen", reopen);
    }
  };
});
