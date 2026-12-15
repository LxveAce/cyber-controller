(function () {
  "use strict";

  ["drive-session-root", "drive-sources-root", "drive-files-root"].forEach(function (id) {
    var root = document.getElementById(id);
    if (!root) return;
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  });
  window.CCDrive = { syncVisibility: function () {} };
})();
