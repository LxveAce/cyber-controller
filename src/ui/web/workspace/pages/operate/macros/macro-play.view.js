"use strict";

// The macros Play can choose from. The play panel can open after this list was read, so it asks.
CCPanel.view("macro-play", host => {
  const doc = host.ownerDocument;
  let macros = null;
  host.hidden = true;
  function tell() {
    if (macros) doc.dispatchEvent(new doc.defaultView.CustomEvent("macroPlayable", {detail: macros}));
  }
  doc.addEventListener("macroPlayableAsk", tell);
  return {
    update(next) {
      macros = next;
      tell();
    },
    destroy() {
      doc.removeEventListener("macroPlayableAsk", tell);
    }
  };
});
