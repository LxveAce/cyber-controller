(function () {
  "use strict";

  var root = document.getElementById("listen-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCListen = { syncVisibility: function () {} };
})();
