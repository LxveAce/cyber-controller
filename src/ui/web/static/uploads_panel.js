(function () {
  "use strict";

  var root = document.getElementById("uploads-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCUploads = { syncVisibility: function () {} };
})();
