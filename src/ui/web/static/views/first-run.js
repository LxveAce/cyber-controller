window.CCViews = window.CCViews || {};
window.CCViews["first-run"] = function (ctx) {
  "use strict";
  const { settingsWriteFeedback, postJSON } = ctx;

  // The authorized-use notice requires acceptance once per profile.
  // The server renders it open with the full text, so a failed request
  // cannot leave the workspace accessible before acceptance. Keep Tab
  // inside the notice and ignore dismissal keys. The overlay blocks
  // pointer access to the page behind it, which also stays hidden
  // from assistive technology.
  (function firstRunNotice() {
    var overlay = document.getElementById("first-run");
    if (!overlay || overlay.hidden) return;
    var text = document.getElementById("first-run-text");
    var accept = document.getElementById("first-run-accept");
    var status = document.getElementById("first-run-status");
    var app = document.getElementById("app");

    function keepFocusInside(e) {
      if (e.key !== "Tab") return;
      e.preventDefault();
      var stops = [text, accept];
      var at = stops.indexOf(document.activeElement);
      stops[(at + (e.shiftKey ? stops.length - 1 : 1) + stops.length) % stops.length].focus();
    }
    function close() {
      overlay.hidden = true;
      if (app) app.removeAttribute("aria-hidden");
      document.removeEventListener("keydown", keepFocusInside, true);
      var target = document.getElementById("rail").hidden
        ? document.getElementById("rail-menu") : document.querySelector("#rail .navitem.on");
      if (target) target.focus();
    }
    accept.addEventListener("click", function () {
      accept.disabled = true;
      status.textContent = "";
      postJSON("/api/first-run", {}).then(function (r) {
        if (r.run_only || r.problem) settingsWriteFeedback(r, "Acceptance saved.");
        close();
      }).catch(function () {
        status.textContent = "Could not save your acceptance. Check that the app is still running, then press Accept again.";
      }).then(function () { accept.disabled = false; });
    });
    document.addEventListener("keydown", keepFocusInside, true);
    text.focus();
  })();   // firstRunNotice
};
