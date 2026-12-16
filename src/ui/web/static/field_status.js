(function () {
  "use strict";

  function uploadSnapshot(state) {
    const queue = state?.waiting === undefined ? state?.queue : state;
    if (state?.available === false || !Number.isSafeInteger(queue?.waiting) || queue.waiting < 0) {
      return { text: "Queue unavailable", requeue: [], waiting: [] };
    }
    const requeue = [], waiting = [];
    for (const file of Array.isArray(queue.waiting_files) ? queue.waiting_files : []) {
      if (file?.ready === false) requeue.push(file);
      else if (file) waiting.push(file);
    }
    const text = requeue.length
      ? queue.waiting + " waiting · " + requeue.length + " to requeue"
      : queue.waiting + " queued";
    return { state, text, requeue, waiting };
  }

  function createUploadQueue() {
    const listeners = [];
    let latest = 0, snapshot;
    return {
      subscribe(render) {
        listeners.push(render);
        if (snapshot) render(snapshot);
      },
      async update(request, signal) {
        const id = ++latest;
        const state = await request.catch(() => null);
        if (signal?.aborted || id !== latest) return;
        snapshot = uploadSnapshot(state);
        for (const render of listeners) render(snapshot);
      }
    };
  }

  function mount(win) {
    const doc = win.document;
    const uploads = createUploadQueue();
    const root = doc.getElementById("field-status-root");
    if (!root) return { uploads, refresh() {} };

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
    const queue = doc.createElement("button");
    queue.type = "button";
    queue.className = "drive-status";
    queue.textContent = "Checking uploads";
    queue.title = "Open upload queue in Share";
    queue.setAttribute("aria-controls", "subpanel-drive-share");
    queue.addEventListener("click", () => {
      doc.getElementById("railtab-drive").click();
      const tab = doc.getElementById("subtab-drive-share");
      tab.click();
      if (win.CCUploads?.focusQueue) win.CCUploads.focusQueue();
      else tab.focus();
    });
    root.replaceChildren(button, queue);
    uploads.subscribe(({ text }) => {
      queue.textContent = text;
      queue.setAttribute("aria-label", queue.title + " · " + text);
    });

    button.textContent = "Checking drive";
    let timer, current, unsaved = false;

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
          let drive = "Drive unavailable";
          const warning = data?.warnings?.some(item => item.code === "storage" && !item.acknowledged);
          button.classList.toggle("field-warn", !!warning);
          if (typeof data?.active === "boolean") {
            drive = win.CCDrive.statusText(data);
            const pending = data.counts?.pending;
            unsaved = data.active || pending > 0;
            if (warning) drive += " · Storage warning";
            if (pending > 0) drive += " · " + pending + " pending";
          }
          button.textContent = drive;
        }),
        uploads.update(read("/api/uploads/state", signal), signal)
      ]);
    }

    win.addEventListener("beforeunload", event => {
      if (!unsaved) return;
      event.preventDefault();
      event.returnValue = true;
    });
    doc.addEventListener("visibilitychange", refresh);
    refresh();
    return { refresh, uploads };
  }

  if (typeof module === "object" && module.exports) module.exports = { mount };
  else window.CCFieldStatus = mount(window);
})();
