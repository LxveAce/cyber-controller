CCPanel.view("orbic-export", (host, api) => {
  "use strict";
  const about = api.el("p");
  const digest = api.el("p");
  const save = api.el("button", {type: "button", textContent: "Download HTML"});
  const status = api.el("p", {role: "status"});
  digest.style.overflowWrap = about.style.overflowWrap = "anywhere";
  host.append(about, digest, save, status);
  let file;
  save.onclick = () => {
    if (!file || host.closest('[data-stale="true"]')) return;
    let url;
    try {
      const doc = host.ownerDocument;
      url = URL.createObjectURL(new Blob([file.html], {type: "text/html;charset=utf-8"}));
      const link = doc.createElement("a");
      link.href = url;
      link.download = file.name;
      link.click();
      status.textContent = "Download requested.";
    } catch {
      status.textContent = "Download failed. Nothing was saved. Try again.";
    } finally {
      if (url) setTimeout(() => URL.revokeObjectURL(url), 30000);
    }
  };
  return {
    update(value) {
      file = value;
      status.textContent = "";
      about.textContent = value.name + " · " + value.size + " bytes";
      digest.textContent = "Report SHA-256 " + value.digest;
    },
    destroy() { file = null; }
  };
});
