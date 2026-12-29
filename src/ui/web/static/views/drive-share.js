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
        var queued = service === "WDG Wars";
        var accepted = r && (queued ? r.queued > 0 : r.ok === true);
        var text;
        if (queued) {
          var skip = r && r.skipped && r.skipped[0];
          text = accepted ? "Queued for WDG Wars. Check the upload ledger for its answer." :
            (skip && skip.reason) || "WDG Wars did not queue the file. Check its key and file in Share.";
        } else if (accepted) {
          var tid = r.transid ? " (transid " + r.transid + ")" : "";
          text = "✓ " + (r.message || "WiGLE took the file") + tid;
        } else {
          text = (r && r.error) ||
            "WiGLE answered without confirming. Check your uploads there before sending again.";
        }
        if (msg) {
          msg.style.color = !accepted ? "var(--amber)" : queued ? "var(--dim)" : "var(--green)";
          msg.textContent = text;
        }
        notifyDesktop(service + " upload", text);
        if (upRow) upRow.hidden = !!accepted;
      }).catch(function (err) {
        if (upRow) upRow.hidden = false;
        if (msg) {
          msg.style.color = "var(--amber)";
          msg.textContent = typeof err === "string" ? err :
            "Upload status unknown. Check your uploads there before sending again.";
        }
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
