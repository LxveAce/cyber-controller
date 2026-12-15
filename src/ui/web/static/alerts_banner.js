(function () {
  "use strict";

  var root = document.getElementById("field-banner-root");
  if (root) {
    root.classList.add("field-state");
    root.textContent = "not ready yet";
  }
})();
