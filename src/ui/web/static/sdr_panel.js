(function () {
  "use strict";

  ["sdr-receivers-root", "sdr-decoders-root", "sdr-spectrum-root"].forEach(function (id) {
    var root = document.getElementById(id);
    if (!root) return;
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  });
  window.CCSdr = { syncVisibility: function () {} };
})();
