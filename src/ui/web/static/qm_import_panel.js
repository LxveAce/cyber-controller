(function () {
  "use strict";

  var root = document.getElementById("qm-import-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCQmImport = { syncVisibility: function () {} };
})();
