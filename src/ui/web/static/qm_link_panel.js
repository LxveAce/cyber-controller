(function () {
  "use strict";

  var root = document.getElementById("qm-link-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCQmLink = { syncVisibility: function () {} };
})();
