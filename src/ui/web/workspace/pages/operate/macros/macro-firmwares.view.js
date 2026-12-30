"use strict";

CCPanel.view("macro-firmwares", host => ({
  update(firmwares) {
    const doc = host.ownerDocument;
    doc.dispatchEvent(new doc.defaultView.CustomEvent("macroFirmwares", {detail: firmwares}));
  }
}));
