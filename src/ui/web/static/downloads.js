(function () {
  "use strict";

  var root = document.getElementById("fw-downloads");
  if (!root) return;
  var list = document.getElementById("fw-downloads-list");
  var status = document.getElementById("fw-downloads-status");
  var warning = document.getElementById("fw-downloads-warning");
  var refresh = document.getElementById("fw-downloads-refresh");
  var busy = false;

  function sizeOf(bytes) {
    if (!Number.isFinite(bytes) || bytes < 0) return "Size unavailable";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KiB";
    return (bytes / (1024 * 1024)).toFixed(1) + " MiB";
  }

  function field(parent, tag, value, className) {
    var el = document.createElement(tag);
    el.textContent = value == null ? "" : String(value);
    if (className) el.className = className;
    parent.appendChild(el);
    return el;
  }

  async function responseJson(response) {
    var data = await response.json().catch(function () { return {}; });
    if (!response.ok) throw new Error(data.error || "The request failed (" + response.status + ").");
    return data;
  }

  async function load(message) {
    if (busy) return;
    busy = true;
    refresh.disabled = true;
    status.textContent = "Loading kept downloads…";
    try {
      var data = await fetch("/api/downloads", { credentials: "same-origin" }).then(responseJson);
      list.replaceChildren();
      warning.textContent = data.storage_warning || "";
      warning.hidden = !data.storage_warning;
      var rows = Array.isArray(data.downloads) ? data.downloads : [];
      rows.forEach(function (row) {
        var item = document.createElement("div");
        item.className = "row";
        var details = document.createElement("div");
        field(details, "strong", row.name || "Unnamed download");
        var meta = [row.label || row.firmware, row.release, row.build, row.chip,
                    sizeOf(row.size), row.when || "Date unavailable"].filter(Boolean);
        field(details, "div", meta.join(" · "), "footnote");
        item.appendChild(details);
        var remove = field(item, "button", "Remove", "btn sm");
        remove.type = "button";
        remove.setAttribute("aria-label", "Remove " + row.name);
        remove.addEventListener("click", function () { removeOne(row.name, remove); });
        list.appendChild(item);
      });
      var count = rows.length ? rows.length + " kept download" + (rows.length === 1 ? "" : "s") + "." : "No downloads are kept.";
      status.textContent = (message || "") + count;
    } catch (error) {
      status.textContent = "Could not list kept downloads. " + error.message;
    } finally {
      busy = false;
      refresh.disabled = false;
    }
  }

  async function removeOne(name, button) {
    if (busy || !name) return;
    if (!window.confirm("Remove the kept download “" + name + "”? You may need to download it again before a later flash.")) return;
    busy = true;
    button.disabled = true;
    refresh.disabled = true;
    status.textContent = "Removing “" + name + "”…";
    try {
      await fetch("/api/downloads/" + encodeURIComponent(name), {
        method: "DELETE", credentials: "same-origin",
        headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }
      }).then(responseJson);
      busy = false;
      await load("Removed “" + name + "”. ");
    } catch (error) {
      status.textContent = "“" + name + "” stayed. " + error.message;
    } finally {
      busy = false;
      button.disabled = false;
      refresh.disabled = false;
    }
  }

  refresh.addEventListener("click", function () { load(); });
  load();
})();
