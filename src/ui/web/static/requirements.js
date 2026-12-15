(function () {
  "use strict";

  const dialog = document.getElementById("tool-requirements");
  if (!dialog || location.username || location.password) return;

  const title = document.getElementById("tool-title");
  const scope = document.getElementById("tool-scope");
  const results = document.getElementById("tool-results");
  const check = document.getElementById("tool-check");
  let selection;

  function showTool(tool) {
    const table = document.createElement("table");
    table.className = "field-table";
    function detail(label, value) {
      if (!value) return;
      const row = table.insertRow();
      const heading = document.createElement("th");
      heading.scope = "row";
      heading.textContent = label;
      row.appendChild(heading);
      row.insertCell().textContent = value;
    }

    detail("Tool", tool.id);
    detail("Purpose", tool.purpose || tool.no_external_tool);
    detail("Status", tool.state.replaceAll("_", " "));
    detail("Path", tool.path);
    detail("Source", tool.source);
    detail("GUI path", tool.gui_path);
    detail("Missing configured path", tool.configured_path_missing);
    if (typeof tool.windows_dll_present === "boolean") {
      detail("Windows · cygwin1.dll", tool.windows_dll_present ? "Present" : "Missing");
    }
    detail("Version", tool.version);
    detail("Version check", tool.version_reason);
    detail("Compatibility", tool.compatibility?.replaceAll("_", " "));
    detail("Compatibility details", tool.compatibility_reason);
    if (tool.state !== "installed" || tool.compatibility === "incompatible" || tool.configured_path_missing) {
      detail("Next step", tool.next_step);
    }
    results.appendChild(table);
  }

  async function inspect(subject, probe) {
    check.disabled = true;
    results.textContent = probe ? "Checking versions…" : "Looking up requirements…";
    try {
      const url = subject.recon ? "/api/recon/requirements" :
        "/api/firmware-requirements?" + new URLSearchParams({
          profile_id: subject.profile, build: subject.build, check_versions: probe ? "1" : "0"
        });
      const response = await fetch(url, { credentials: "same-origin", cache: "no-store" });
      if (!response.ok) throw new Error();
      const data = await response.json();
      if (selection !== subject || !dialog.open) return;
      const tools = subject.recon ? [data.nmap, data.builtin] : data.requirements;
      const note = data.no_external_tool || data.unknown_tool;
      results.textContent = note ? data.backend + " · " + note : "";
      tools.forEach(showTool);
      check.hidden = !subject.recon && !tools.some(tool => tool.path);
    } catch {
      if (selection !== subject || !dialog.open) return;
      results.textContent = "Could not read tool requirements. Close this window and try again.";
    }
    check.disabled = false;
  }

  document.querySelectorAll("[data-tool-profile]").forEach(button => {
    button.addEventListener("click", () => {
      const row = button.closest(".fwrow");
      const build = row.querySelector(".fw-variant")?.value || "";
      selection = { profile: button.dataset.toolProfile, build };
      title.textContent = row.querySelector(".fwrow-name").textContent + " tools";
      scope.textContent = build ? "Build · " + build : "Profile defaults. No build selected.";
      check.hidden = true;
      check.textContent = "Run local version check";
      dialog.showModal();
      inspect(selection, false);
    });
  });

  document.getElementById("recon-tools").addEventListener("click", () => {
    selection = { recon: true };
    title.textContent = "Recon tools";
    scope.textContent = "Checking local availability may run Nmap to read its version.";
    results.textContent = "";
    check.textContent = "Check Recon tools";
    check.hidden = false;
    check.disabled = false;
    dialog.showModal();
  });
  check.addEventListener("click", () => inspect(selection, true));
})();
