(function () {
  "use strict";

  const dialog = document.getElementById("tool-requirements");
  if (!dialog || location.username || location.password) return;

  const title = document.getElementById("tool-title");
  const scope = document.getElementById("tool-scope");
  const results = document.getElementById("tool-results");
  const proof = document.getElementById("tool-hardware-proof");
  const check = document.getElementById("tool-check");
  const matrix = document.getElementById("fw-capability-matrix");
  let selection;

  const serial = { channel: "Serial commands", view: "Console commands. No screen mirror." };
  const menu = { channel: "Serial commands", view: "Device View reconstructs part of the menu." };
  const flipper = { channel: "Flipper serial commands", view: "Flipper controls and storage. Features vary by firmware." };
  const monitor = { channel: "Read-only serial output", view: "Report parser only. Controls stay on the device." };
  const controlMap = { channel: "Control map only. No serial commands.", view: "No remote screen." };
  const coverage = new Map([
    ["bruce", menu],
    ["ghost_esp", menu],
    ["marauder", menu],
    ["esp32_div", {
      channel: "Stock firmware prints status and debug text. No serial commands.",
      view: "Device View shows a note. Controls stay on the touchscreen."
    }],
    ["halehound", {
      channel: "Serial monitor only. Event formats are unverified.",
      view: "On-device controls only. No remote menu."
    }],
    ["flipper_momentum", flipper],
    ["flipper_roguemaster", flipper],
    ["flipper_unleashed", flipper],
    ["meshtastic", { channel: "Binary stream. No text commands.", view: "Mesh status and messages." }],
    ["rayhunter", { channel: "Orbic connection", view: "Orbic status and reports." }],
    ["drone_mesh_mapper", monitor],
    ["flock_you", monitor],
    ["esp_at", serial],
    ["lxveos", serial],
    ["quartermaster_node", serial],
    ["rtl8720", serial],
    ["bluestress", serial],
    ["bluejammer_bw16", controlMap],
    ["bluejammer_esp32", controlMap],
    ["nrf_bluenullifier2", controlMap],
  ]);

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
    proof.textContent = "";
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
      proof.textContent = typeof data.hardware_proven === "boolean" ?
        (data.hardware_proven ? "Proven on real hardware." : "Not proven on real hardware yet.") : "";
      check.hidden = !subject.recon && !tools.some(tool => tool.path);
    } catch {
      if (selection !== subject || !dialog.open) return;
      results.textContent = "Could not read tool requirements. Close this window and try again.";
    }
    check.disabled = false;
  }

  document.querySelectorAll("[data-tool-profile]").forEach(button => {
    const row = button.closest(".fwrow");
    row.querySelector(".fw-capabilities").addEventListener("click", () => {
      const support = coverage.get(button.dataset.toolProfile);
      selection = null;
      title.textContent = row.querySelector(".fwrow-name").textContent + " capabilities";
      scope.textContent = "Coverage applies to the firmware family. Individual builds and hardware are unverified.";
      document.getElementById("fw-safety").textContent = row.querySelector("[data-fw-danger]")?.textContent || "";
      document.getElementById("fw-coverage").textContent = support ? "Partial" : "Profile only";
      document.getElementById("fw-interface").textContent = support?.channel || "No dedicated driver listed.";
      document.getElementById("fw-view").textContent = support?.view || "No dedicated device view.";
      results.textContent = "";
      check.hidden = true;
      check.disabled = true;
      matrix.hidden = false;
      dialog.showModal();
    });

    button.addEventListener("click", () => {
      matrix.hidden = true;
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
    matrix.hidden = true;
    selection = { recon: true };
    title.textContent = "Recon tools";
    scope.textContent = "Checking local availability may run Nmap to read its version.";
    results.textContent = "";
    proof.textContent = "";
    check.textContent = "Check Recon tools";
    check.hidden = false;
    check.disabled = false;
    dialog.showModal();
  });
  check.addEventListener("click", () => inspect(selection, true));
})();
