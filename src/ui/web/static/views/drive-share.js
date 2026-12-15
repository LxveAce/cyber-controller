window.CCViews = window.CCViews || {};
window.CCViews["drive-share"] = function (ctx) {
  "use strict";
  const { wireBtn, postJSON, notifyDesktop, nativePick, revealNativeControls } = ctx;

  function initWardrive() {
    var msg = document.getElementById("wd-msg");
    var upRow = document.getElementById("wd-upload-row");
    var upPath = document.getElementById("wd-upload-path");
    var provider = document.getElementById("wd-upload-provider");
    var donate = document.getElementById("wd-upload-donate");
    var go = document.getElementById("wd-upload-go");
    function selectedLabel() { return provider && provider.value === "wdgwars" ? "WDG Wars" : "WiGLE"; }
    function updateService() {
      if (go) go.textContent = selectedLabel() === "WDG Wars" ? "Queue for WDG Wars" : "Upload to WiGLE";
      if (donate && donate.parentElement) donate.parentElement.hidden = selectedLabel() !== "WiGLE";
    }
    if (provider) provider.addEventListener("change", updateService);
    updateService();
    wireBtn("wd-upload", function () { if (upRow) upRow.hidden = !upRow.hidden; });
    function doUpload() {
      var p = (upPath && upPath.value || "").trim();
      if (!p) { if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "Pick a CSV first."; } return; }
      if (go) { go.disabled = true; go.textContent = selectedLabel() === "WDG Wars" ? "Queueing…" : "Uploading…"; }
      if (msg) { msg.style.color = "var(--dim)"; msg.textContent = selectedLabel() === "WDG Wars" ? "Queueing for WDG Wars…" : "Uploading to WiGLE…"; }
      var service = selectedLabel();
      var request = service === "WDG Wars"
        ? postJSON("/api/uploads/queue", { files: [p], services: ["wdgwars"], confirm: true })
        : postJSON("/api/wardrive/upload", { path: p, donate: !!(donate && donate.checked) });
      request.then(function (r) {
        if (msg) {
          var tid = r && r.transid ? " (transid " + r.transid + ")" : "";
          msg.style.color = service === "WDG Wars" ? "var(--dim)" : "var(--green)";
          if (service === "WDG Wars") {
            if (r && r.queued > 0) {
              msg.textContent = "Queued for WDG Wars. Check the upload ledger for its answer.";
            } else {
              msg.style.color = "var(--amber)";
              msg.textContent = "WDG Wars did not queue the file. Check its key and file in Share.";
            }
          } else {
            msg.textContent = "✓ " + ((r && r.message) || "uploaded") + tid;
            if (!tid && r && r.message === "uploaded") {
              msg.textContent = "WiGLE answered success without confirmation text or an ID.";
            }
          }
        }
        notifyDesktop(service + " upload", msg ? msg.textContent : "Request sent");
        if (upRow) upRow.hidden = true;
      }).catch(function (err) {
        if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "✗ " + (typeof err === "string" ? err : "upload failed"); }
      }).then(function () { if (go) go.disabled = false; updateService(); });
    }
    wireBtn("wd-upload-go", doUpload);
    if (upPath) upPath.addEventListener("keydown", function (e) { if (e.key === "Enter") doUpload(); });
    // Only the desktop bridge can supply an absolute path from a file dialog.
    wireBtn("wd-upload-browse", function () { nativePick("wardrive", function (path) { if (upPath) upPath.value = path; }); });
    revealNativeControls();
  }
  initWardrive();
};
