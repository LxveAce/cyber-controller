(function () {
  "use strict";

  ["alerts-feed-root", "alerts-recon-root", "alerts-prefs-root"].forEach(function (id) {
    var root = document.getElementById(id);
    if (!root) return;
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  });
  window.CCAlerts = { syncVisibility: function () {} };
})();
