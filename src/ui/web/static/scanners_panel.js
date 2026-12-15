(function () {
  "use strict";

  ["scanners-boards-root", "scanners-plan-root", "scanners-hub-root", "scanners-firmware-root"].forEach(function (id) {
    var root = document.getElementById(id);
    if (!root) return;
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  });
  window.CCScanners = { syncVisibility: function () {} };
})();
