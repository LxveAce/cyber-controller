(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  const doc = root.document;
  if (!doc) return;
  function init() {
    const mountPoint = doc.getElementById("log-files-root");
    if (mountPoint) factory().mount(doc, mountPoint, root.fetch.bind(root), root.CSRF_TOKEN || "", root.confirm.bind(root));
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  function mount(doc, root, fetch, csrf, confirm) {
    const make = (tag, words) => {
      const node = doc.createElement(tag);
      node.textContent = words;
      return node;
    };
    const refresh = make("button", "Refresh files");
    refresh.type = "button";
    refresh.className = "btn sm";
    const status = make("div", "");
    status.setAttribute("role", "status");
    const list = make("div", "");
    root.appendChild(refresh);
    root.appendChild(status);
    root.appendChild(list);
    let busy = false;

    async function request(path, options) {
      const response = await fetch(path, options);
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.error === "string" ? data.error : "The request failed.");
      return data;
    }

    async function load(message) {
      if (busy) return;
      busy = true;
      refresh.disabled = true;
      status.textContent = "Reading application log files…";
      try {
        const data = await request("/api/logs");
        list.textContent = "";
        const rows = Array.isArray(data.files) ? data.files : [];
        rows.forEach(file => {
          if (!file || typeof file.name !== "string") return;
          const row = make("div", "");
          row.className = "row";
          const details = make("span", file.name + " · " +
            (Number.isFinite(file.size) ? file.size + " bytes" : "size unavailable") +
            (file.current === true ? " · current" : ""));
          row.appendChild(details);
          if (file.current !== true) {
            const remove = make("button", "Remove");
            remove.type = "button";
            remove.className = "btn sm";
            remove.addEventListener("click", () => removeFile(file.name));
            row.appendChild(remove);
          }
          list.appendChild(row);
        });
        status.textContent = (message || "") + (rows.length ? rows.length + " retained file(s)." : "No application log files are retained.") +
          (data.full ? " " + (data.message || "The log is full.") : "") +
          (data.elsewhere ? " The active log is written elsewhere." : "") +
          (data.not_written ? " Some log entries were not written." : "");
      } catch (error) {
        status.textContent = "Could not list application log files. " + error.message;
      } finally {
        busy = false;
        refresh.disabled = false;
      }
    }

    async function removeFile(name) {
      if (busy || !confirm("Remove the older application log file “" + name + "”? This cannot be undone.")) return;
      busy = true;
      refresh.disabled = true;
      try {
        await request("/api/logs/" + encodeURIComponent(name), {
          method: "DELETE", headers: { "X-CSRF-Token": csrf }
        });
        busy = false;
        await load("Removed “" + name + "”. ");
      } catch (error) {
        status.textContent = "The file stayed. " + error.message;
      } finally {
        busy = false;
        refresh.disabled = false;
      }
    }

    refresh.addEventListener("click", () => load());
    load();
    return { refresh: load };
  }

  return { mount };
});
