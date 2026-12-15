(function () {
  "use strict";

  var root = document.getElementById("drive-report-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCDriveReport = { syncVisibility: function () {} };
})();
