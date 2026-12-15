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

  function button(label) {
    var control = document.createElement("button");
    control.type = "button";
    control.className = "btn sm";
    control.textContent = label;
    return control;
  }

  function statusLine() {
    var line = document.createElement("div");
    line.className = "footnote";
    line.setAttribute("role", "status");
    return line;
  }

  var inspect = button("Inspect without saving");
  var inspection = statusLine();
  upload.before(inspect);
  message.before(inspection);

  var check = button("Check offline firmware coverage");
  var summary = statusLine();
  var coverage = document.createElement("details");
  var heading = document.createElement("summary");
  heading.textContent = "Shipped firmware definitions";
  var profiles = document.createElement("ul");
  coverage.append(heading, profiles);
  coverage.hidden = true;
  root.append(check, summary, coverage);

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
      if (row.kind !== "intel hex") {
        var automatic = ["whole image", "app", "esp8266 image"].includes(row.kind);
        var choices = document.createElement("div");
        choices.className = "row";
        var place = document.createElement("input");
        place.className = "field";
        place.type = "text";
        place.placeholder = automatic ? "Automatic placement" : "Address required, for example 0x1000";
        place.setAttribute("aria-label", "Flash address for " + row.name +
          (automatic ? " (optional, local only)" : " (required, local only)"));
        var flash = document.createElement("button");
        flash.className = "btn sm";
        flash.type = "button";
        flash.textContent = "Flash to selected port";
        flash.dataset.firmwareName = row.name;
        flash.dataset.automatic = String(automatic);
        choices.append(place, flash);
        var note = document.createElement("span");
        note.className = "footnote";
        note.textContent = automatic ?
          "An address writes this file as it is and is available only on this computer. Leave it blank for automatic placement." :
          "This type has no automatic placement. A named address writes its bytes as they are, only on this computer.";
        info.append(choices, note);
      } else {
        var ineligible = document.createElement("span");
        ineligible.className = "footnote";
        ineligible.textContent = "This file carries its own addresses and cannot be flashed from this page.";
        info.appendChild(ineligible);
      }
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

  async function sendFile(keep) {
    var file = input.files && input.files[0];
    var result = keep ? message : inspection;
    if (!file) { result.textContent = "Choose a file first."; return; }
    if (file.size > limit) {
      result.textContent = "Choose a file no larger than 64 MB.";
      return;
    }
    var query = keep ? "name=" + encodeURIComponent(file.name) : "inspect=1";
    inspect.disabled = true;
    upload.disabled = true;
    result.textContent = (keep ? "Bringing in " : "Inspecting ") + file.name + "…";
    try {
      var data = await answer(await fetch("/api/firmware-files?" + query, {
        method: "POST", credentials: "same-origin", body: file,
        headers: { "Content-Type": "application/octet-stream", "X-CSRF-Token": window.CSRF_TOKEN || "" }
      }));
      if (!keep) {
        if (input.files[0] !== file) return;
        inspection.textContent = file.name + " · " + detail(data) + (data.found ? " · " + data.found : "") +
          " · SHA-256: " + data.sha256 + ". Nothing was saved or written to a board. " +
          "The header and checksum alone cannot confirm authenticity or board compatibility.";
        return;
      }
      say("Kept as " + data.name + ". " + detail(data));
      if (input.files[0] === file) {
        input.value = "";
        inspection.textContent = "";
      }
      await load(false);
    } catch (error) {
      if (keep || input.files[0] === file) result.textContent = error.message;
    } finally {
      inspect.disabled = false;
      upload.disabled = false;
    }
  }

  check.addEventListener("click", async function () {
    check.disabled = true;
    coverage.hidden = true;
    profiles.replaceChildren();
    summary.textContent = "Checking local firmware files…";
    try {
      var data = await answer(await fetch("/api/firmware-files?coverage=1", {
        credentials: "same-origin", cache: "no-store"
      }));
      var verified = 0;
      data.coverage.forEach(function (row) {
        if (row.status === "Verified offline") verified++;
        var item = document.createElement("li");
        var name = document.createElement("strong");
        name.textContent = row.name && row.name !== row.id ? row.name + " (" + row.id + ")" : row.id;
        var status = document.createElement("span");
        status.textContent = " · " + row.status + (row.reason ? ". " + row.reason : "");
        item.append(name, status);
        profiles.appendChild(item);
      });
      summary.textContent = verified + " of " + data.coverage.length +
        " definitions have complete, verified files offline. No remote files were checked.";
      coverage.hidden = !data.coverage.length;
      coverage.open = true;
    } catch (error) { summary.textContent = error.message; }
    finally { check.disabled = false; }
  });

  input.addEventListener("change", function () { inspection.textContent = ""; });
  inspect.addEventListener("click", function () { sendFile(false); });
  upload.addEventListener("click", function () { sendFile(true); });
  refresh.addEventListener("click", function () { load(true); });
  load(false);
}());
