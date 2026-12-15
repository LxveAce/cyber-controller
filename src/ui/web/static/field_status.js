(function () {
  "use strict";

  function mount(win) {
    const doc = win.document;
    const root = doc.getElementById("field-status-root");
    if (!root) return;

    const button = doc.createElement("button");
    button.type = "button";
    button.className = "drive-status";
    button.title = "Open drive session";
    button.addEventListener("click", () => {
      doc.getElementById("railtab-drive").click();
      const tab = doc.getElementById("subtab-drive-session");
      tab.click();
      tab.focus();
    });
    root.replaceChildren(button);

    let drive = "Checking drive", queue = "";
    let timer, current, unsaved = false;

    function render() {
      button.textContent = queue ? drive + " · " + queue : drive;
    }

    async function read(url, signal) {
      try {
        const response = await win.fetch(url, { signal });
        if (response.ok) return await response.json();
      } catch {
        return null;
      }
    }

    function refresh() {
      win.clearTimeout(timer);
      current?.abort();
      if (doc.hidden) return;
      current = new AbortController();
      const { signal } = current;
      timer = win.setTimeout(refresh, 5000);
      return Promise.all([
        read("/api/drive/state", signal).then(data => {
          if (signal.aborted) return;
          drive = "Drive unavailable";
          const warning = data?.warnings?.some(item => item.code === "storage" && !item.acknowledged);
          button.classList.toggle("field-warn", !!warning);
          if (typeof data?.active === "boolean") {
            drive = win.CCDrive.statusText(data);
            const pending = data.counts?.pending;
            unsaved = data.active || pending > 0;
            if (warning) drive += " · Storage warning";
            if (pending > 0) drive += " · " + pending + " pending";
          }
          render();
        }),
        read("/api/uploads/state", signal).then(data => {
          if (signal.aborted) return;
          queue = Number.isInteger(data?.waiting) ? data.waiting + " queued" : "Queue unavailable";
          render();
        })
      ]);
    }

    win.addEventListener("beforeunload", event => {
      if (!unsaved) return;
      event.preventDefault();
      event.returnValue = true;
    });
    doc.addEventListener("visibilitychange", refresh);
    render();
    refresh();
    return { refresh };
  }

  if (typeof module === "object" && module.exports) module.exports = { mount };
  else window.CCFieldStatus = mount(window);
})();
