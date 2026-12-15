(function () {
  "use strict";

  const card = document.getElementById("survey-import");
  if (!card) return;
  const path = document.getElementById("survey-path");
  const status = document.getElementById("survey-result");
  const formats = {
    wigle: "WiGLE CSV",
    div_native: "ESP32-DIV CSV",
    netxml: "Kismet NetXML",
    kismet: "Kismet database"
  };

  function describe(result) {
    const lines = [];
    if (result.format) lines.push(formats[result.format] + ".");
    if (result.ok) {
      lines.push(result.count + (result.count === 1 ? " unique point." : " unique points."));
    } else {
      lines.push(result.message || "Could not open the log.");
    }
    if (result.ok || result.rejected) {
      const count = result.rejected || 0;
      lines.push(count + (count === 1 ? " rejected row." : " rejected rows."));
    }
    if (result.skipped_oversize) {
      lines.push("Of those, " + result.skipped_oversize + " exceeded 64 KiB.");
    }
    if (result.rejected_rows?.length) {
      const rows = result.rejected_rows;
      const label = result.rejected > rows.length ? "First " + rows.length + " rejected" : "Rejected";
      const unit = result.format === "kismet" ? "Wi-Fi record" :
        result.format === "netxml" ? "network" : "data row";
      lines.push(label + " " + unit + (rows.length === 1 ? " " : "s ") + rows.join(", ") + ".");
    }
    return lines.join(" ");
  }

  async function openLog() {
    if (card.disabled) return;
    if (!path.value.trim()) {
      status.textContent = "Enter the full path of a log on this computer.";
      path.focus();
      return;
    }
    card.disabled = true;
    status.textContent = "Reading log…";
    try {
      const response = await fetch("/api/maps/import-file", {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN },
        body: JSON.stringify({ path: path.value })
      });
      status.textContent = describe(await response.json());
    } catch {
      status.textContent = "Could not read the import result. Refresh the workspace and try again.";
    } finally {
      card.disabled = false;
    }
  }

  document.getElementById("survey-browse").addEventListener("click", () => {
    window.ccbridge.pick("wardrive", selected => {
      if (!selected) return;
      path.value = selected;
      status.textContent = "";
    });
  });
  path.addEventListener("input", () => { status.textContent = ""; });
  path.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) openLog();
  });
  document.getElementById("survey-open").addEventListener("click", openLog);
})();
