(function () {
  "use strict";

  var root = document.getElementById("finder-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCFinder = { syncVisibility: function () {} };
})();
