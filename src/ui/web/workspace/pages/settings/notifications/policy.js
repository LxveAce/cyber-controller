(function (global) {
  "use strict";

  // The Preferences form reviews a JSON body, but the shell only accepts writes
  // through its command dispatcher. Adapt that one request at the page boundary.
  function preferencesContext(context) {
    if (!context.attempt) return context;
    return {...context, async fetch(url, init) {
      if (url !== "/api/alerts/prefs" || init?.method !== "POST") {
        return context.fetch(url, init);
      }
      init.signal.throwIfAborted();
      const request = JSON.parse(init.body);
      for (const key of ["categories", "mute", "sounds"]) request[key] = JSON.stringify(request[key]);
      const reply = await context.attempt("notifications.save", request);
      if (reply.state === "refused") {
        return Response.json({error: "Preferences were not saved. Check the review and try again."}, {status: 409});
      }
      if (reply.state !== "done") throw Error("Save status unknown.");
      if (!reply.result.written) {
        return Response.json({error: "Preferences apply only until the app closes."}, {status: 409});
      }
      return Response.json({ok: true});
    }};
  }

  function mount(root, initial) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    let context = initial;
    const groups = {drive: new Map(), recon: new Map()};
    let ready = false;
    let dirty = false;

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
    node(panel, "p", "Compare four saved examples without scanning. Drive shows category matches before other alert filters. Recon notices must also meet the display minimum.", "ws-secondary");
    const lists = node(panel, "fieldset");
    const grades = node(panel, "div", "", "notice-line");
    const actions = node(panel, "div", "", "notice-line");
    const preview = node(actions, "button", "Preview sample");
    const save = node(actions, "button", "Save category policy");
    preview.type = save.type = "button";
    preview.disabled = save.disabled = true;
    const output = node(panel, "div");
    output.setAttribute("aria-live", "polite");

    function request() {
      const selected = group => JSON.stringify([...group.keys()].filter(key => group.get(key).checked));
      return {
        drive: selected(groups.drive),
        recon: selected(groups.recon),
        display: grades.querySelector("[data-grade=display]").value,
        notice: grades.querySelector("[data-grade=notice]").value
      };
    }

    function refresh() {
      if (!ready) return;
      const values = request();
      context.requests["policy.preview"] = values;
      context.requests["policy.save"] = values;
      for (const [control, id] of [[preview, "policy.preview"], [save, "policy.save"]]) {
        const reason = context.registry.reason(id, context) ||
          (values.drive === "[]" && "Choose at least one Drive category.");
        control.disabled = !!reason;
        control.title = reason || "";
      }
    }

    function render(result) {
      output.replaceChildren();
      const entries = [
        ["Drive matches", result.drive],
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
      const label = node(grades, "label", name === "display" ? "Display minimum" : "Notice minimum");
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
      for (const [key, mode] of [["drive", "Drive notices"], ["recon", "Recon monitoring"]]) {
        const controls = groups[key];
        controls.clear();
        const section = node(lists, "section");
        section.setAttribute("aria-label", mode);
        node(section, "h3", mode);
        const all = node(section, "button", "Select all");
        const none = key === "recon" ? node(section, "button", "Select none") : null;
        all.type = "button";
        if (none) none.type = "button";
        for (const item of data.categories) {
          if (key === "recon" && !item.recon) continue;
          const label = node(section, "label", item.label);
          const input = node(label, "input");
          input.type = "checkbox";
          label.prepend(input);
          input.checked = data.settings[key].includes(item.key);
          controls.set(item.key, input);
        }
        function selectAll(checked) {
          for (const input of controls.values()) input.checked = checked;
          changed();
        }
        all.onclick = () => selectAll(true);
        if (none) none.onclick = () => selectAll(false);
      }
      chooseGrade("display", data.settings.display);
      chooseGrade("notice", data.settings.notice);
      ready = true;
      dirty = false;
      refresh();
      render(data.preview);
    }

    function changed() {
      dirty = true;
      output.replaceChildren();
      refresh();
      status.textContent = preview.title || "Unsaved selections. Preview the sample, then save.";
    }
    panel.addEventListener("change", changed, {signal: life.signal});
    async function run(id) {
      const current = context;
      const draft = current.requests[id];
      const reply = await current.attempt(id, draft);
      if (life.signal.aborted || current !== context || reply.state === "done") return;
      if (reply.state === "unknown") {
        status.textContent = "Save state unknown. Reopen Notifications to verify.";
      } else if (draft === current.requests[id]) {
        status.textContent = id === "policy.save" ? "Save refused or cancelled. Changes are still pending." :
          "Policy unavailable. Check your selections and reopen Notifications.";
      }
    }
    preview.addEventListener("click", () => run("policy.preview"), {signal: life.signal});
    save.addEventListener("click", () => run("policy.save"), {signal: life.signal});

    const host = doc.getElementById("document");
    host.addEventListener("result", ({detail}) => {
      if (detail?.kind === "preferencesSaved") {
        if (dirty) status.textContent = "Preferences changed. Review your unsaved selections before saving.";
        else run("policy.load");
      }
      if (detail?.kind === "policyLoaded") {
        draw(detail);
        status.textContent = "Saved selections loaded.";
      }
      if (detail?.kind === "policyPreview") {
        render(detail.preview);
        status.textContent = "Sample preview updated. No scan ran.";
      }
      if (detail?.kind === "policySaved") {
        render(detail.preview);
        dirty = !detail.written;
        status.textContent = dirty ? "Selections apply only until the app closes." : "Selections saved for future sessions.";
        host.querySelector('[data-command="notifications.load"]:enabled')?.click();
      }
    }, {signal: life.signal});
    context.requests["policy.load"] = {};
    function loadAfterHours(current) {
      // All panels mount in one turn. Starting policy earlier cancels the hours read.
      queueMicrotask(async () => {
        await global.CCNotifications?.hoursReady?.(current);
        if (context === current && !life.signal.aborted) run("policy.load");
      });
    }
    loadAfterHours(initial);

    return {
      update(next) {
        context = next;
        if (next.registry.reason("policy.load", next)) {
          ready = false;
          lists.replaceChildren();
          grades.replaceChildren();
          output.replaceChildren();
          save.disabled = preview.disabled = true;
          status.textContent = "Policy unavailable for this session.";
        } else if (ready) refresh();
        else loadAfterHours(next);
      },
      unmount() {
        life.abort();
        for (const id of ["policy.load", "policy.preview", "policy.save"]) delete context.requests[id];
        panel.remove();
      }
    };
  }

  if (typeof module === "object" && module.exports) module.exports = {mount};
  else {
    global.WorkspaceRoutes.registerExtension("notifications", "policy", mount);
    const preferences = global.CCNotifications;
    if (preferences) {
      global.CCNotifications = Object.freeze({...preferences, mount(host, context) {
        return preferences.mount(host, preferencesContext(context));
      }});
    }
  }
})(globalThis);
