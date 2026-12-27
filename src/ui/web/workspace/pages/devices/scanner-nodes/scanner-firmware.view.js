CCPanel.view("scanner-firmware", (host, api) => {
  "use strict";
  const link = api.el("a", {textContent: "Open Firmware jobs"});
  return {
    update(value) {
      if (value) {
        link.href = value;
        if (!link.parentNode) host.append(link);
      } else link.remove();
    },
    destroy() { link.remove(); }
  };
});
