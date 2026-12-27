CCPanel.view("release-link", (host, api) => {
  "use strict";
  const link = api.el("a", {target: "_blank", rel: "noopener noreferrer", textContent: "Open on GitHub"});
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
