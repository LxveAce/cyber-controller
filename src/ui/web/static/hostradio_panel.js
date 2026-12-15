(function () {
  "use strict";

  var root = document.getElementById("hostradio-root");
  if (root) {
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  }
  window.CCHostRadio = { syncVisibility: function () {} };
})();
