window.CCViews = window.CCViews || {};
window.CCViews["drive-share"] = function (ctx) {
  "use strict";
  const { wireBtn, postJSON, notifyDesktop, nativePick, revealNativeControls } = ctx;

  // The shared desktop/browser view currently supports uploading existing CSVs to WiGLE.
  function initWardrive() {
    var msg = document.getElementById("wd-msg");
    var upRow = document.getElementById("wd-upload-row");
    var upPath = document.getElementById("wd-upload-path");
    wireBtn("wd-upload", function () { if (upRow) upRow.hidden = !upRow.hidden; });
    function doUpload() {
      var p = (upPath && upPath.value || "").trim();
      if (!p) { if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "Pick a WiGLE CSV first."; } return; }
      var donate = document.getElementById("wd-upload-donate");
      var go = document.getElementById("wd-upload-go");
      if (go) { go.disabled = true; go.textContent = "Uploading…"; }
      if (msg) { msg.style.color = "var(--dim)"; msg.textContent = "Uploading to WiGLE…"; }
      postJSON("/api/wardrive/upload", { path: p, donate: !!(donate && donate.checked) }).then(function (r) {
        if (msg) {
          msg.style.color = "var(--green)";
          var tid = r && r.transid ? " (transid " + r.transid + ")" : "";
          msg.textContent = "✓ " + ((r && r.message) || "uploaded") + tid;
        }
        notifyDesktop("WiGLE upload", (r && r.message) || "uploaded");
        if (upRow) upRow.hidden = true;
      }).catch(function (err) {
        if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "✗ " + (typeof err === "string" ? err : "upload failed"); }
      }).then(function () { if (go) { go.disabled = false; go.textContent = "Upload to WiGLE"; } });
    }
    wireBtn("wd-upload-go", doUpload);
    if (upPath) upPath.addEventListener("keydown", function (e) { if (e.key === "Enter") doUpload(); });
    // Only the desktop bridge can supply an absolute path from a file dialog.
    wireBtn("wd-upload-browse", function () { nativePick("wardrive", function (path) { if (upPath) upPath.value = path; }); });
    revealNativeControls();
  }
  initWardrive();
};
