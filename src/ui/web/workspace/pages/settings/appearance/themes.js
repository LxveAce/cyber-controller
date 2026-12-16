(function (root) {
  "use strict";

  const key = "cc.appearance.theme";
  const choices = { workspace: "Follow workspace", dark: "Dark", light: "Light" };
  const tips = {
    "browser-theme": "Use the arrow keys to preview a theme. Press Esc to cancel.",
    "appearance-theme": "Theme sets the workspace default. Choose Follow workspace to use it here.",
    "appearance-density": "Compact fits more rows. Touch gives controls more space.",
    "appearance-workspace-on-next-open": "This choice takes effect the next time you open the workspace.",
    "appearance-color-palette": "This palette changes the dark theme in the previous workspace only.",
    "appearance-firmware-vault-path": "Enter a folder on the computer running Cyber Controller."
  };

  function readChoice(storage) {
    try {
      const value = (storage ?? root.localStorage).getItem(key);
      return Object.hasOwn(choices, value) ? value : "workspace";
    } catch {
      return null;
    }
  }

  function mount(host, context) {
    const doc = host.ownerDocument;
    const forced = doc.defaultView.matchMedia("(forced-colors: active)");
    let page;
    let workspace = "dark";
    let saved = readChoice(context.storage);

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.className = className;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const container = add(host, "div", "", "appearance");
    const section = add(container, "section");
    section.setAttribute("aria-label", "Browser theme");
    add(section, "h2", "Theme preview");
    const fields = add(section, "div", "", "appearance-fields");
    const row = add(fields, "div", "", "appearance-field");
    const label = add(row, "label", "Browser theme");
    const picker = add(row, "select");
    picker.id = label.htmlFor = "browser-theme";
    for (const [value, name] of Object.entries(choices)) add(picker, "option", name).value = value;
    const actions = add(fields, "div", "", "appearance-actions");
    const save = add(actions, "button", "Save in this browser");
    const cancel = add(actions, "button", "Cancel preview");
    save.type = cancel.type = "button";
    const status = add(fields, "p", "", "ws-status");
    status.setAttribute("role", "status");
    const help = add(container, "section");
    add(help, "h2", "Tips");
    const notes = add(help, "div", "", "appearance-fields");
    const tip = add(notes, "p", tips[picker.id], "ws-secondary");
    tip.id = "theme-tip";
    tip.setAttribute("aria-live", "polite");
    picker.setAttribute("aria-describedby", tip.id);
    const credits = add(notes, "details");
    const summary = add(credits, "summary", "Workspace credits");
    add(credits, "p", "Cyber Controller by LxveAce. Flask by Pallets serves the workspace. " +
      "The Socket.IO contributors provide the live updates client. " +
      "See CREDITS.md for licences and acknowledgments.");

    const observer = new MutationObserver(() => {
      workspace = page.dataset.theme || "dark";
      paint();
    });

    function update(snapshot) {
      observer.disconnect();
      page?.removeEventListener("focusin", showTip);
      page = doc.getElementById("appearance-theme")?.closest(".appearance");
      if (page) {
        page.addEventListener("focusin", showTip);
        observer.observe(page, { attributes: true, attributeFilter: ["data-theme"] });
      }
      if (snapshot.theme === "light" || snapshot.theme === "dark") workspace = snapshot.theme;
      if (page?.dataset.theme) workspace = page.dataset.theme;
      restore();
    }

    function paint(message) {
      const theme = picker.value === "workspace" ? workspace : picker.value;
      for (const surface of [doc.getElementById("workspace"), host.closest("[data-workspace]"),
          page?.parentElement?.closest("[data-workspace]"), page]) {
        if (surface && surface.dataset.theme !== theme) surface.dataset.theme = theme;
      }
      // Appearance writes the server theme on reload. Ignore our own preview writes.
      observer.takeRecords();
      const preview = picker.value !== (saved ?? "workspace");
      save.disabled = cancel.disabled = !preview;
      let state = "Using " + choices[theme] + ". Choose another option to preview it.";
      if (preview) state = "Previewing " + choices[theme] + ".";
      else if (saved === null) state = "Browser storage unavailable. Using the workspace theme.";
      status.textContent = (message || state) +
        (forced.matches ? " System forced colours take priority." : "");
    }

    function restore() {
      picker.value = saved ?? "workspace";
      paint();
    }

    function cancelPreview() {
      restore();
      picker.focus();
    }

    function showTip(event) {
      const control = event.target;
      if (control === save) tip.textContent = "Save this theme here without changing the workspace default.";
      else if (control === cancel) tip.textContent = "Return to the previous theme without saving.";
      else if (control === summary) tip.textContent = "Press Enter to show or hide the offline credits.";
      else if (Object.hasOwn(tips, control.id)) tip.textContent = tips[control.id];
    }

    function refresh() { paint(); }

    picker.onchange = refresh;
    cancel.onclick = cancelPreview;
    section.onkeydown = event => {
      if (event.key === "Escape" && !event.isComposing && !cancel.disabled) {
        event.preventDefault();
        event.stopPropagation();
        cancelPreview();
      }
    };
    save.onclick = () => {
      try {
        (context.storage ?? root.localStorage).setItem(key, picker.value);
      } catch {
        picker.value = saved ?? "workspace";
        paint("Could not save the theme. Check browser storage and try again.");
        picker.focus();
        return;
      }
      saved = picker.value;
      paint("Saved in this browser. Workspace settings stay unchanged.");
      picker.focus();
    };
    container.addEventListener("focusin", showTip);
    forced.addEventListener("change", refresh);
    update(context);

    return {
      update,
      unmount() {
        observer.disconnect();
        page?.removeEventListener("focusin", showTip);
        container.removeEventListener("focusin", showTip);
        forced.removeEventListener("change", refresh);
        picker.onchange = cancel.onclick = section.onkeydown = save.onclick = null;
        restore();
        container.remove();
      }
    };
  }

  if (typeof module === "object" && module.exports) module.exports = { readChoice };
  else root.WorkspaceRoutes.registerExtension("appearance", "themes", mount);
})(globalThis);
