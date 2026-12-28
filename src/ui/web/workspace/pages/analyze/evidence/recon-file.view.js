"use strict";

CCPanel.view("recon-file", (host, api) => {
  const win = host.ownerDocument.defaultView;
  const link = api.el("a");
  let address, saved;
  host.append(link);

  function revoke() {
    if (address) win.URL.revokeObjectURL(address);
    address = null;
  }

  return {
    update(file) {
      // The panel draws the same reply again when something beside it changes.
      if (file === saved) return;
      revoke();
      saved = file;
      address = win.URL.createObjectURL(new win.Blob([file.text], {type: file.type}));
      link.href = address;
      link.download = link.textContent = file.name;
      link.click();
    },
    destroy() {
      revoke();
      link.remove();
    }
  };
});
