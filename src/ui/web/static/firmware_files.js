(function () {
  "use strict";

  var limit = 64 * 1024 * 1024;
  var root = document.getElementById("fw-files");
  if (!root) return;

  var input = document.getElementById("fw-file-input");
  var upload = document.getElementById("fw-file-upload");
  var refresh = document.getElementById("fw-file-refresh");
  var message = document.getElementById("fw-file-message");
  var list = document.getElementById("fw-file-list");

  function say(value) { message.textContent = String(value); }

  function detail(row) {
    return "Type: " + (row.kind || "unknown") + " · Chip: " + (row.chip || "unknown") +
      " · Version: " + (row.version || "unknown") + " · Size: " +
      (Number.isFinite(row.size) ? row.size.toLocaleString() : "unknown") + " bytes";
  }

  async function answer(response) {
    var data;
    try { data = await response.json(); }
    catch (_) { throw new Error("The server did not return a readable answer."); }
    if (!response.ok) throw new Error(data.error || "The request was refused.");
    return data;
  }

  function render(rows) {
    list.replaceChildren();
    if (!rows.length) {
      var empty = document.createElement("p");
      empty.className = "footnote off";
      empty.textContent = "No local firmware files have been kept.";
      list.appendChild(empty);
      return;
    }
    rows.forEach(function (row) {
      var item = document.createElement("div");
      item.className = "row";
      var info = document.createElement("div");
      var name = document.createElement("strong");
      name.textContent = row.name;
      var facts = document.createElement("div");
      facts.className = "footnote";
      facts.textContent = detail(row);
      info.append(name, facts);
      var remove = document.createElement("button");
      remove.className = "btn sm";
      remove.type = "button";
      remove.textContent = "Remove";
      remove.addEventListener("click", async function () {
        if (!window.confirm("Remove the stored firmware file " + row.name + "?")) return;
        remove.disabled = true;
        try {
          var data = await answer(await fetch("/api/firmware-files/" + encodeURIComponent(row.name), {
            method: "DELETE", credentials: "same-origin",
            headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }
          }));
          say("Removed " + data.deleted + ".");
          await load(false);
        } catch (error) {
          say(error.message);
          remove.disabled = false;
        }
      });
      item.append(info, remove);
      list.appendChild(item);
    });
  }

  async function load(report) {
    try {
      var data = await answer(await fetch("/api/firmware-files", { credentials: "same-origin" }));
      render(data.files);
      if (report) say("File list refreshed.");
    } catch (error) { say(error.message); }
  }

  upload.addEventListener("click", async function () {
    var file = input.files && input.files[0];
    if (!file) { say("Choose a file first."); return; }
    if (file.size > limit) { say("The file is larger than 64 MB, the largest that is taken."); return; }
    upload.disabled = true;
    say("Bringing in " + file.name + "…");
    try {
      var data = await answer(await fetch("/api/firmware-files?name=" + encodeURIComponent(file.name), {
        method: "POST", credentials: "same-origin", body: file,
        headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": window.CSRF_TOKEN || "" }
      }));
      say("Kept as " + data.name + ". " + detail(data));
      input.value = "";
      await load(false);
    } catch (error) { say(error.message); }
    finally { upload.disabled = false; }
  });

  refresh.addEventListener("click", function () { load(true); });
  load(false);
}());
