(function () {
  "use strict";

  ["lora-radio-root", "lora-nodes-root", "lora-chat-root", "lora-packets-root", "lora-operators-root"].forEach(function (id) {
    var root = document.getElementById(id);
    if (!root) return;
    root.classList.add("field-note");
    root.textContent = "not ready yet";
  });
  window.CCLora = { syncVisibility: function () {} };
})();
