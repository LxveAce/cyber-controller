CCPanel.view("evidence-age", (host, api) => {
  "use strict";
  const result = host.closest("[data-result]");
  const stamp = api.el("span");
  const warning = api.el("div", {role: "status", className: "ws-warning", "aria-live": "polite"});
  host.append(stamp, warning);

  function sync() {
    const words = result.dataset.stale === "true" ? "Old report. Read again before relying on it." : "";
    if (warning.textContent !== words) warning.textContent = words;
  }

  const observer = new MutationObserver(sync);
  observer.observe(result, {attributeFilter: ["data-stale"]});
  return {
    update(value) {
      stamp.textContent = "Report UTC " + value;
      sync();
    },
    destroy() { observer.disconnect(); }
  };
});
