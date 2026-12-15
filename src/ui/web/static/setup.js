(function () {
  "use strict";
  var dialog = document.getElementById("fw-setup-choice");
  if (!dialog) return;
  var target = document.getElementById("fw-setup-target");
  var result = document.getElementById("fw-setup-result");
  var ordinary = document.getElementById("fw-setup-ordinary");
  var selected = null;
  var continuing = false;

  document.addEventListener("click", function (event) {
    var button = event.target.closest(".fw-flash");
    if (!button || button.dataset.profile !== "ESP32 Marauder" || continuing) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    selected = button;
    ordinary.disabled = false;
    target.textContent = "Selected firmware: " + (button.dataset.profile || "unknown");
    result.textContent = "Choose ordinary flash, setup preparation, or cancel.";
    dialog.showModal();
  }, true);

  ordinary.addEventListener("click", function () {
    dialog.close();
    if (!selected) return;
    continuing = true;
    try { selected.click(); } finally { continuing = false; selected = null; }
  });
  document.getElementById("fw-setup-provision").addEventListener("click", function () {
    result.textContent = "No flash started. Run --prepare-flash at this computer to review and create a setup bundle. A bundle needs a separate reviewed board flash.";
    selected = null;
    ordinary.disabled = true;
  });
  document.getElementById("fw-setup-cancel").addEventListener("click", function () {
    selected = null;
    result.textContent = "Cancelled. Nothing was written.";
    dialog.close();
  });
  dialog.addEventListener("close", function () { selected = null; });
})();
