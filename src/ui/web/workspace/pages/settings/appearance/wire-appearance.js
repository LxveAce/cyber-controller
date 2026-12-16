(function () {
  "use strict";

  const reload = "appearance.reload";
  const save = "appearance.save";
  const layout = "appearance.layout";

  WorkspaceRoutes.registerExtension("appearance", "wire-appearance", (host, initial) => {
    const doc = host.ownerDocument;
    const surface = doc.getElementById("workspace");
    const main = doc.getElementById("document");
    const browser = doc.getElementById("browser-theme");
    const preview = browser?.closest("section").querySelector('[role="status"]');
    const life = new AbortController();
    const { signal } = life;
    const ownsTokens = !surface.hasAttribute("data-workspace");
    if (ownsTokens) surface.dataset.workspace = "";
    let context = initial;
    let saved;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const panel = add(host, "div", "", "appearance");
    function group(title) {
      const section = add(panel, "section");
      add(section, "h2", title);
      return add(section, "div", "", "appearance-fields");
    }

    function field(parent, name, label, choices) {
      const row = add(parent, "div", "", "appearance-field");
      const caption = add(row, "label", label);
      const control = add(row, choices ? "select" : "input");
      caption.htmlFor = control.id = "appearance-" + name;
      for (const [id, text] of Object.entries(choices || {})) {
        add(control, "option", text).value = id;
      }
      return control;
    }

    function action(parent, id) {
      const command = context.registry.commands.find(item => item.id === id);
      const button = add(parent, "button", command.menuPath.at(-1));
      button.type = "button";
      button.addEventListener("click", async () => {
        const request = context.requests[id];
        if (request) await context.invoke(id, request);
      }, {signal});
      return button;
    }

    const display = group("Display");
    const theme = field(display, "theme", "Theme", {dark: "Dark", light: "Light"});
    const density = field(display, "density", "Density",
      {default: "Default", compact: "Compact", touch: "Touch"});
    const actions = add(display, "div", "", "appearance-actions");
    const saveButton = action(actions, save);
    const reloadButton = action(actions, reload);
    const status = add(display, "p", "", "ws-status ws-secondary");
    status.setAttribute("role", "status");

    const pages = {};
    for (const link of doc.querySelectorAll('#navigation a[href^="/work/"]')) {
      const slug = context.router.resolve(link.getAttribute("href")).slug;
      if (slug && slug !== "remote") {
        const stage = link.pathname.split("/")[2];
        pages[slug] = stage[0].toUpperCase() + stage.slice(1) + " / " + link.textContent;
      }
    }
    const section = group("Page layout");
    const page = field(section, "page", "Page", pages);
    const setting = field(section, "setting", "Setting", {
      dockHeight: "Dock height (pixels)", details: "Details width (%)", fields: "Field tree width (%)"
    });
    const size = field(section, "size", "Size");
    size.type = "number";
    const layoutButton = action(add(section, "div", "", "appearance-actions"), layout);
    const hint = add(section, "p", "", "ws-status ws-secondary");
    hint.setAttribute("role", "status");

    function drafts() {
      const requests = context.requests;
      const dock = setting.value === "dockHeight";
      const valid = saved && size.value && size.validity.valid;
      requests[reload] = {};
      requests[save] = saved && {
        theme: theme.value, density: density.value + " (revision " + saved.revision + ")"
      };
      requests[layout] = valid ? {
        page: page.value, setting: setting.value,
        value: dock ? size.valueAsNumber : size.valueAsNumber / 100, revision: saved.revision
      } : null;
      for (const [id, button] of [[save, saveButton], [layout, layoutButton], [reload, reloadButton]]) {
        const reason = context.registry.reason(id, context);
        button.disabled = !!reason || !requests[id];
        button.title = reason || "";
      }
      theme.disabled = density.disabled = saveButton.disabled;
      page.disabled = setting.disabled = size.disabled = !saved || !!context.registry.reason(layout, context);
      hint.textContent = valid ? "Only this setting changes on the selected page." :
        dock ? "Enter a whole number of pixels." : "Enter a percentage between 0 and 100.";
    }

    function showLayout() {
      const current = saved?.layouts[page.value];
      const dock = setting.value === "dockHeight";
      const token = {dockHeight: "dock-open", details: "inventory-details", fields: "packet-tree"};
      const style = getComputedStyle(panel);
      const fallback = parseFloat(style.getPropertyValue("--ws-" + token[setting.value]));
      size.min = dock ? fallback : "0.01";
      size.max = dock ? Math.max(fallback, innerHeight -
        parseFloat(style.getPropertyValue("--ws-pane-min"))) : "99.99";
      size.step = dock ? "1" : "0.01";
      const value = dock ? current?.dockHeight : current?.ratios?.[setting.value];
      size.value = value == null ? fallback : dock ? value : Number((value * 100).toFixed(2));
      drafts();
    }

    function paint() {
      if (!saved) return;
      const choice = browser?.value;
      surface.dataset.theme = choice === "light" || choice === "dark" ? choice : saved.theme;
      surface.dataset.density = saved.density;
      // The browser preview mounts before the server theme arrives.
      if (preview && choice === "workspace") {
        const label = saved.theme === "light" ? "Light" : "Dark";
        const message = preview.textContent.replace(/^Using (Light|Dark)\./, "Using " + label + ".");
        if (message !== preview.textContent) preview.textContent = message;
      }
    }

    function restore({detail}) {
      if (!detail?.layouts || !Number.isSafeInteger(detail.revision) ||
          (saved && detail.revision < saved.revision)) return;
      saved = detail;
      theme.value = saved.theme;
      density.value = saved.density;
      paint();
      showLayout();
      status.textContent = "Workspace revision " + saved.revision + ". Reload to discard unsaved changes.";
    }

    main.addEventListener("result", restore, {signal});
    const previewChanges = new MutationObserver(paint);
    if (preview) previewChanges.observe(preview, {childList: true});

    function checkReview() {
      const title = doc.querySelector("body > dialog[open] > h2");
      if (!title) return;
      const command = context.registry.commands.find(item =>
        [save, layout].includes(item.id) && item.label === title.textContent);
      if (!command) return;
      const dialog = title.parentElement;
      const reviewed = dialog.querySelector("pre:last-of-type")?.textContent;
      if (reviewed !== JSON.stringify(context.requests[command.id], null, 2)) dialog.close();
    }

    // A draft may change while the shell is waiting for the review challenge.
    const reviews = new MutationObserver(checkReview);
    reviews.observe(doc.body, {childList: true});
    panel.addEventListener("input", event => {
      if (event.target === page || event.target === setting) showLayout();
      else drafts();
      checkReview();
    }, {signal});

    async function update(next) {
      context = next;
      saved = null;
      drafts();
      status.textContent = "Loading workspace settings…";
      await Promise.resolve();
      if (signal.aborted || context !== next) return;
      await context.invoke(reload, context.requests[reload]);
      if (!signal.aborted && context === next && !saved) {
        status.textContent = "Settings unavailable. Reload appearance to try again.";
      }
    }
    update(initial);
    return {
      update,
      unmount() {
        life.abort();
        previewChanges.disconnect();
        reviews.disconnect();
        if (ownsTokens) surface.removeAttribute("data-workspace");
        for (const id of [reload, save, layout]) delete context.requests[id];
        panel.remove();
      }
    };
  });
})();
