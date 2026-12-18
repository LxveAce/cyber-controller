(function (global) {
  "use strict";

  function mount(root, initial) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    let context = initial;
    let categories = [];
    let ready = false;

    function node(parent, tag, label = "", className = "") {
      const element = doc.createElement(tag);
      element.textContent = label;
      element.className = className;
      parent.append(element);
      return element;
    }

    const panel = node(root, "section", "", "notifications");
    const status = node(panel, "p", "Loading saved selections…", "ws-status");
    status.setAttribute("role", "status");
    node(panel, "p", "Choose Drive notices and Recon monitoring independently. The sample below is saved, synthetic evidence; preview does not scan.", "ws-secondary");
    const lists = node(panel, "div", "", "notice-fields");
    const grades = node(panel, "div", "", "notice-line");
    const actions = node(panel, "div", "", "notice-line");
    const preview = node(actions, "button", "Preview sample");
    const save = node(actions, "button", "Save category policy");
    preview.type = save.type = "button";
    const output = node(panel, "div");
    output.setAttribute("aria-live", "polite");

    function request() {
      return {
        drive: JSON.stringify(categories.filter(row => row.drive.checked).map(row => row.key)),
        recon: JSON.stringify(categories.filter(row => row.recon?.checked).map(row => row.key)),
        display: grades.querySelector("[data-grade=display]").value,
        notice: grades.querySelector("[data-grade=notice]").value
      };
    }

    function refresh() {
      if (!ready) return;
      const values = request();
      context.requests["policy.preview"] = values;
      context.requests["policy.save"] = values;
      preview.disabled = !!context.registry.reason("policy.preview", context);
      save.disabled = !!context.registry.reason("policy.save", context);
    }

    function render(result) {
      output.replaceChildren();
      const entries = [
        ["Drive notices", result.drive],
        ["Recon displayed", result.recon_display],
        ["Recon notices", result.recon_notice]
      ];
      for (const [title, rows] of entries) {
        const section = node(output, "section");
        node(section, "h3", title + " · " + rows.length);
        node(section, "p", rows.length ? rows.map(row => row.label + " (" + row.confidence + ")").join(", ") : "No matching rows.");
      }
    }

    function chooseGrade(name, value) {
      const label = node(grades, "label", name + " minimum");
      const input = node(label, "select");
      input.dataset.grade = name;
      for (const grade of ["low", "medium", "high"]) {
        node(input, "option", grade[0].toUpperCase() + grade.slice(1)).value = grade;
      }
      input.value = value;
    }

    function draw(data) {
      lists.replaceChildren();
      grades.replaceChildren();
      categories = [];
      for (const mode of ["Drive notices", "Recon monitoring"]) {
        const section = node(lists, "section");
        node(section, "h3", mode);
        const all = node(section, "button", "Select all");
        const none = mode === "Recon monitoring" ? node(section, "button", "Select none") : null;
        all.type = "button";
        if (none) none.type = "button";
        const controls = [];
        for (const item of data.categories) {
          if (mode === "Recon monitoring" && !item.recon) continue;
          const label = node(section, "label", item.label);
          const input = node(label, "input");
          input.type = "checkbox";
          input.checked = data.settings[mode === "Drive notices" ? "drive" : "recon"].includes(item.key);
          controls.push(input);
          let row = categories.find(row => row.key === item.key);
          if (!row) { row = {key: item.key}; categories.push(row); }
          row[mode === "Drive notices" ? "drive" : "recon"] = input;
        }
        all.addEventListener("click", () => { controls.forEach(input => { input.checked = true; }); refresh(); }, {signal: life.signal});
        none?.addEventListener("click", () => { controls.forEach(input => { input.checked = false; }); refresh(); }, {signal: life.signal});
      }
      chooseGrade("display", data.settings.display);
      chooseGrade("notice", data.settings.notice);
      ready = true;
      refresh();
      render(data.preview);
    }

    panel.addEventListener("change", () => { status.textContent = "Unsaved selections. Preview the sample, then save."; refresh(); }, {signal: life.signal});
    preview.addEventListener("click", async () => {
      if (preview.disabled) return;
      try {
        const reply = await context.invoke("policy.preview", request());
        if (!life.signal.aborted) { render(reply.preview); status.textContent = "Sample preview updated. No scan ran."; }
      } catch { if (!life.signal.aborted) status.textContent = "Preview refused. Check the selections and reopen Notifications."; }
    }, {signal: life.signal});
    save.addEventListener("click", async () => {
      if (save.disabled) return;
      const reply = await context.attempt("policy.save", request());
      if (life.signal.aborted) return;
      if (reply.state === "done") { render(reply.result.preview); status.textContent = "Selections saved for future sessions."; }
      else status.textContent = reply.state === "unknown" ? "Save state unknown. Reopen Notifications to verify." : "Save refused. Reopen Notifications and review the current settings.";
    }, {signal: life.signal});

    context.requests["policy.load"] = {};
    context.invoke("policy.load", {}).then(data => {
      if (!life.signal.aborted) { draw(data); status.textContent = "Saved selections loaded."; }
    }).catch(() => { if (!life.signal.aborted) status.textContent = "Policy unavailable. Reopen Notifications to retry."; });

    return {
      update(next) { context = next; refresh(); },
      unmount() {
        life.abort();
        for (const id of ["policy.load", "policy.preview", "policy.save"]) delete context.requests[id];
        panel.remove();
      }
    };
  }

  if (typeof module === "object" && module.exports) module.exports = {mount};
  else global.WorkspaceRoutes.registerExtension("notifications", "policy", mount);
})(globalThis);
