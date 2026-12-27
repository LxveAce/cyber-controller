(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"));
  } else {
    root.CCAppearance = factory(root.CCCommandRegistry);
  }
})(globalThis, function (commands) {
  "use strict";

  const catalog = {
    pages: ["appearance"], contexts: ["appearance"], roles: ["operator", "viewer"],
    capabilities: [],
    handlers: ["reload", "save"]
      .map(name => "appearance." + name)
  };
  const workspaces = { new: "New workspace", legacy: "Previous workspace" };
  const palettes = { purple: "Ace Purple", ocean: "Ocean blue", contrast: "High contrast" };

  function createRegistry({ slug, ...manifest }) {
    if (slug !== "appearance") throw new Error("Invalid Appearance slug");
    return commands.createRegistry({ ...manifest, revision: "appearance-v1", disabled: {} }, catalog);
  }

  function read(storage, key, unavailable) {
    try {
      return (storage ?? globalThis.localStorage).getItem(key);
    } catch {
      unavailable?.();
      return null;
    }
  }

  function nextOpen(storage) {
    const choice = read(storage, "cc.workspace");
    if (choice === "legacy") return "/reform?workspace=legacy";
    if (choice === "new") return "/work/devices/inventory";
    return null;
  }

  function mount(host, context) {
    let current = context;
    let page = render(host, current);
    return {
      get ready() { return page.ready; },
      update(next) {
        if (!page || next.documentId !== current.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return false;
        page.destroy();
        current = { ...current, ...next };
        page = render(host, current);
        return true;
      },
      destroy() {
        page?.destroy();
        page = null;
      }
    };
  }

  function render(host, context) {
    const { documentId, revision, registry, role, storage } = context;
    const doc = host.ownerDocument;
    const access = { documentId, revision, role, host: context.host, context: "appearance",
      capabilities: {} };
    const reason = name => registry.reason("appearance." + name, access);
    let closed = false;

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "appearance");
    page.setAttribute("aria-label", "Appearance");
    if (reason("reload")) {
      add(page, "p", reason("reload"), "ws-warning").setAttribute("role", "alert");
      return { ready: Promise.resolve(), destroy: () => page.remove() };
    }

    function section(title) {
      const group = add(page, "section");
      add(group, "h2", title);
      return add(group, "div", "", "appearance-fields");
    }

    function field(group, label, options) {
      const row = add(group, "div", "", "appearance-field");
      const caption = add(row, "label", label);
      const input = add(row, options ? "select" : "input");
      input.id = "appearance-" + label.toLowerCase().replaceAll(" ", "-");
      caption.htmlFor = input.id;
      if (options) {
        for (const [value, name] of Object.entries(options)) add(input, "option", name).value = value;
      } else {
        input.autocomplete = "off";
        input.spellcheck = false;
      }
      return input;
    }

    function status(parent) {
      const line = add(parent, "p", "", "ws-status ws-secondary");
      line.setAttribute("role", "status");
      return line;
    }

    const browser = section("This browser");
    const workspace = field(browser, "Workspace on next open", { default: "App default", ...workspaces });
    const choiceStatus = status(browser);
    choiceStatus.textContent = "Changing this choice leaves the current session running.";
    const choice = read(storage, "cc.workspace", () => {
      choiceStatus.textContent = "Browser storage unavailable. The saved workspace choice is unknown.";
    });
    workspace.value = Object.hasOwn(workspaces, choice) ? choice : "default";
    workspace.onchange = () => {
      if (closed) return;
      try {
        (storage ?? globalThis.localStorage).setItem("cc.workspace", workspace.value);
        choiceStatus.textContent = "Saved for the next safe open. You can change it here at any time.";
      } catch {
        const previous = read(storage, "cc.workspace");
        workspace.value = Object.hasOwn(workspaces, previous) ? previous : "default";
        choiceStatus.textContent = "Could not save the workspace choice. Check browser storage.";
      }
    };

    const palette = field(browser, "Color palette", palettes);
    const paletteStatus = status(browser);
    const paletteNote = "Applies to the previous workspace’s dark theme in this browser.";
    paletteStatus.textContent = paletteNote;
    const selected = read(storage, "cc.palette", () => {
      paletteStatus.textContent = "Browser storage unavailable. Using Ace Purple. " + paletteNote;
    });
    palette.value = Object.hasOwn(palettes, selected) ? selected : "purple";
    palette.onchange = () => {
      if (closed) return;
      try {
        (storage ?? globalThis.localStorage).setItem("cc.palette", palette.value);
        paletteStatus.textContent = "Palette saved. " + paletteNote;
      } catch {
        paletteStatus.textContent = "Could not save the palette. This selection lasts only on this page.";
      }
    };

    const serial = section("Serial Defaults");
    add(serial, "p", "Choose the default port and speed in Preferences. Saving a port does not connect to it.");
    const preferences = add(serial, "button", "Preferences");
    preferences.onclick = () => context.navigate(context.router.resolve("/work/settings/preferences").href);
    if (!context.navigate) {
      preferences.disabled = true;
      add(serial, "p", "Navigation unavailable.", "ws-warning");
    }

    const tips = add(page, "details");
    add(tips, "summary", "Platform tips and credits");
    add(tips, "p", "Use Tab to move between fields, arrow keys to choose an option and Esc to close a dialog. " +
      "Press Ctrl+K to find a page.");
    add(tips, "p", "Thanks to the Socket.IO contributors for the live updates client.");

    return {
      ready: Promise.resolve(),
      destroy() {
        closed = true;
        page.remove();
      }
    };
  }

  return Object.freeze({ version: 1, createRegistry, mount, nextOpen });
});
