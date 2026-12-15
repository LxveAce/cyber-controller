(() => {
  "use strict";

  function showParity(reader, text) {
    const section = text.split(/^## Recon beside Nmap\s*$/m)[1]?.split(/^## /m)[0];
    if (!section) throw new Error("Missing comparison");
    const lines = section.trim().split("\n");
    const start = lines.findIndex(line => line.startsWith("|"));
    const table = document.createElement("table");
    table.className = "field-table";
    let index = start;
    while (lines[index]?.startsWith("|")) {
      const line = lines[index++];
      if (index === start + 2) continue; // Markdown separates the headings with a rule.
      const row = table.insertRow();
      const heading = index === start + 1;
      line.slice(1, -1).split("|").forEach((value, column) => {
        const cell = document.createElement(heading || !column ? "th" : "td");
        if (heading || !column) cell.scope = heading ? "col" : "row";
        cell.textContent = value.trim();
        row.append(cell);
      });
    }
    if (table.rows.length < 2) throw new Error("Missing comparison table");
    reader.append(lines.slice(0, start).join("\n"), table, lines.slice(index).join("\n"));
  }

  function bindDocument(id, path, render) {
    const topic = document.getElementById(id);
    const content = document.getElementById("help-reader").content.cloneNode(true);
    const status = content.querySelector("p");
    const reader = content.querySelector("div");
    reader.setAttribute("aria-label", topic.querySelector("summary").textContent);
    topic.append(content);
    let loading = false;
    topic.addEventListener("toggle", async () => {
      if (!topic.open || loading || !reader.hidden) return;
      loading = true;
      status.textContent = "Loading…";
      try {
        const response = await fetch(path, { mode: "same-origin", redirect: "error" });
        if (!response.ok || !response.headers.get("Content-Type")?.startsWith("text/plain")) {
          throw new Error("Unavailable document");
        }
        const text = await response.text();
        if (render) render(reader, text);
        else reader.textContent = text;
        reader.hidden = false;
        status.hidden = true;
      } catch {
        status.textContent = "This document is unavailable. Close and reopen it to try again.";
      } finally {
        loading = false;
      }
    });
  }

  bindDocument("help-guide", "/api/help/guide");
  bindDocument("help-howto", "/api/help/howto");
  bindDocument("help-recon", "/api/help/recon");
  bindDocument("help-parity", "/api/help/recon", showParity);
  bindDocument("help-terms", "/api/help/terms");

  const ruview = globalThis.CCRuViewPanel.walkthrough(document);
  ruview.setAttribute("name", "help-topic");
  document.getElementById("help-parity").after(ruview);
})();
