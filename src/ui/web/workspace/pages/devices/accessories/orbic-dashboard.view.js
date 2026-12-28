CCPanel.view("orbic-dashboard", (host, api) => {
  "use strict";
  const link = api.el("a", {target: "_blank", rel: "noopener noreferrer", textContent: "Open dashboard"});
  const address = api.el("span");
  host.style.overflowWrap = "anywhere";
  host.append(link, " ", address);
  return {
    update(value) {
      link.href = value;
      address.textContent = value;
    }
  };
});
