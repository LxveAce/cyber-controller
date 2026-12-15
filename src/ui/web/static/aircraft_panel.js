(function () {
  "use strict";

  var root = document.getElementById("aircraft-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCAircraft = { syncVisibility: function () {} };
})();
