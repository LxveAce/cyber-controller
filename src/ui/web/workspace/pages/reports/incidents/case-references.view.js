CCPanel.view("case-references", (host, api) => {
  "use strict";

  const {el} = api;
  const downloads = new Map();
  function revoke(url) {
    clearTimeout(downloads.get(url));
    downloads.delete(url);
    URL.revokeObjectURL(url);
  }

  function reset() {
    for (const url of downloads.keys()) revoke(url);
    host.replaceChildren();
  }

  const picker = host.closest("section").querySelector(".ws-file");
  function replacing(event) {
    if (event.target.files?.length || event.dataTransfer?.files.length) reset();
  }
  picker.addEventListener("change", replacing, true);
  picker.addEventListener("drop", replacing, true);

  function show({sha256, sources, findings}) {
    const about = el("div", {className: "inc-coverage"});
    about.append("Paired by you. The case file reports these statuses. No files were checked again.",
      el("code", {textContent: "Case SHA-256 " + sha256}),
      "Only sources reported verified contribute findings. Changed and missing sources keep their recorded hashes.");
    const list = el("div", {className: "inc-scroll"});
    const boxes = [];
    for (const source of sources) {
      const label = el("label", {className: "inc-artifact"});
      const box = el("input", {type: "checkbox", value: source.citation, autocomplete: "off",
        "aria-label": "Select " + source.citation});
      boxes.push(box);
      label.append(box, el("strong", {textContent: source.kind + " · " + source.status}),
        el("code", {textContent: "Citation " + source.citation}),
        el("code", {textContent: "Recorded SHA-256 " + source.sha256}));
      list.append(label);
    }
    if (!sources.length) list.append("This case lists no sources.");
    const actions = el("div", {className: "inc-line"});
    const count = el("span", {role: "status"});
    const save = el("button", {type: "button", textContent: "Save selected references"});
    const clear = el("button", {type: "button", textContent: "Clear case"});
    const message = el("span", {role: "status"});
    actions.append(count, save, clear, message);
    host.replaceChildren(about, list, actions);

    function selection() {
      const selected = boxes.filter(box => box.checked).map(box => box.value);
      const ids = new Set(selected);
      const chosen = sources.filter(source => ids.has(source.citation))
        .map(({citation, kind, sha256, status}) => ({citation, kind, sha256, status}));
      const verified = new Set(chosen.filter(s => s.status === "verified").map(s => s.citation));
      const eligible = findings.filter(finding => verified.has(finding.source))
        .map(({record, source, kind, severity}) => ({record, source, kind, severity}));
      const valid = selected.length === ids.size && ids.size === chosen.length;
      count.textContent = valid ? chosen.length + " selected · " + eligible.length +
        " eligible finding" + (eligible.length === 1 ? "" : "s") : "Select each known citation only once.";
      message.textContent = "";
      save.disabled = !valid || !chosen.length;
      if (!save.disabled) return {sha256, sources: chosen, findings: eligible};
    }

    list.onchange = selection;
    save.onclick = () => {
      const chosen = selection();
      if (!chosen) return;
      const link = el("a", {download: "cc-incident-artifacts.json"});
      try {
        const data = JSON.stringify(chosen, null, 2) + "\n";
        link.href = URL.createObjectURL(new Blob([data], {type: "application/json"}));
        link.click();
        message.textContent = "Download requested.";
      } catch {
        message.textContent = "Download failed. Try again.";
      } finally {
        if (link.href) downloads.set(link.href, setTimeout(revoke, 30000, link.href));
      }
    };
    clear.onclick = () => {
      reset();
      picker.querySelector("button").focus();
    };
    selection();
  }

  host.classList.add("incidents");
  return {
    update: show,
    destroy() {
      picker.removeEventListener("change", replacing, true);
      picker.removeEventListener("drop", replacing, true);
      reset();
    }
  };
});
