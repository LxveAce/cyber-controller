(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("./registry.js"));
  else root.CCMenus = factory(root.CCCommandRegistry);
})(globalThis, function (commands) {
  "use strict";

  const names = Object.freeze(["File", "Edit", "View", "Go", "Run", "Statistics", "Tools", "Help"]);

  async function load(fetch, catalog) {
    const response = await fetch("/api/work/commands", { credentials: "same-origin", cache: "no-store" });
    if (response.status !== 200) throw new Error("Command list unavailable.");
    return commands.createRegistry(await response.json(), catalog, {serverChecks: true});
  }

  function access({ role, host, context, documentId, revision, prerequisites, selection }) {
    const capabilities = { ...prerequisites };
    if (selection != null) capabilities.selected = selection.actionable === true && !selection.hidden;
    return { role, host, context, documentId, revision, capabilities };
  }

  function compose(snapshot) {
    const { registry } = snapshot;
    const current = access(snapshot);
    const menus = new Map(names.map(label => [label, { label, children: new Map() }]));
    if (!registry) return menus;
    for (const command of registry.commands) {
      if (!command.roles.includes(current.role) || !command.hosts.includes(current.host)) continue;
      const [name, ...path] = command.menuPath;
      let group = menus.get(name);
      for (const [index, label] of path.entries()) {
        const key = label.toLowerCase().replace(/\s+/g, " ");
        const entry = group.children.get(key);
        if (index === path.length - 1) {
          if (entry) throw new Error("Conflicting menuPath");
          group.children.set(key, { label, command, reason: registry.reason(command.id, current) });
        } else {
          if (entry?.command) throw new Error("Conflicting menuPath");
          if (!entry) group.children.set(key, { label, children: new Map() });
          group = group.children.get(key);
        }
      }
    }
    return menus;
  }

  function mount(bar, context) {
    const { request = () => ({}), emit } = context;
    let snapshot = context;
    let menus = compose(snapshot);
    const doc = bar.ownerDocument;
    const win = doc.defaultView;
    const panel = doc.createElement("div");
    panel.className = "ws-menu-panel";
    panel.setAttribute("role", "menu");
    panel.hidden = true;
    bar.after(panel);
    bar.classList.add("ws-menus");
    bar.setAttribute("role", "menubar");
    bar.setAttribute("aria-label", "Application");
    bar.setAttribute("aria-keyshortcuts", "F10");
    bar.replaceChildren();
    let opener;
    let active;
    let levels = [];

    function button(parent, label, click) {
      const item = doc.createElement("button");
      item.type = "button";
      item.setAttribute("role", "menuitem");
      item.tabIndex = -1;
      item.textContent = label;
      item.onclick = click;
      parent.append(item);
      return item;
    }

    function detail(item, text, className) {
      const span = doc.createElement("span");
      span.className = className;
      span.textContent = text;
      item.append(span);
    }

    function chevron(item) {
      const ns = "http://www.w3.org/2000/svg";
      const icon = doc.createElementNS(ns, "svg");
      icon.setAttribute("viewBox", "0 0 20 20");
      icon.setAttribute("class", "ws-symbol ws-menu-key");
      icon.setAttribute("aria-hidden", "true");
      const path = doc.createElementNS(ns, "path");
      path.setAttribute("d", "M7 4l6 6-6 6");
      icon.append(path);
      item.append(icon);
    }

    function disable(item, reason) {
      item.setAttribute("aria-disabled", "true");
      item.setAttribute("aria-description", reason);
      detail(item, reason, "ws-menu-reason");
      item.onclick = null;
    }

    function close(restore = false, dismissed = true) {
      if (!active && !opener) return;
      const { documentId, revision } = snapshot;
      active?.setAttribute("aria-expanded", "false");
      const target = opener?.isConnected ? opener : active;
      active = opener = null;
      levels = [];
      panel.hidden = true;
      panel.replaceChildren();
      if (restore) target?.focus();
      if (dismissed) emit?.("dismiss", { documentId, revision });
    }

    function choose(item, command) {
      if (!panel.contains(item)) return;
      const { documentId, revision, registry } = snapshot;
      let event;
      try {
        event = Object.freeze({
          id: command.id, registryRevision: registry.revision, documentId, revision,
          request: Object.freeze(structuredClone(request(command, snapshot))),
        });
        registry.resolve(event, access(snapshot));
      } catch {
        disable(item, snapshot.inputHint?.(command.id) || "Check the command inputs and reopen the menu.");
        return;
      }
      close(true, false);
      if (snapshot.revision === revision) emit("invoke", event);
    }

    function position() {
      if (!active) return;
      const anchor = active.getBoundingClientRect();
      const stop = doc.getElementById("stop-all")?.getBoundingClientRect();
      const top = Math.max(anchor.bottom, stop?.bottom || 0);
      panel.style.top = top + "px";
      panel.style.left = Math.max(0, Math.min(anchor.left,
        doc.documentElement.clientWidth - panel.offsetWidth)) + "px";
      panel.style.maxHeight = Math.max(0, doc.documentElement.clientHeight - top) + "px";
    }

    function back() {
      const previous = levels.pop();
      draw(previous);
    }

    function draw(previous, last = false) {
      panel.replaceChildren();
      panel.setAttribute("aria-label", levels.map(group => group.label).join(" / "));
      if (levels.length > 1) {
        const up = button(panel, "Back to " + levels.at(-2).label, back);
        up.className = "ws-menu-back";
      }
      let focus;
      for (const entry of levels.at(-1).children.values()) {
        const { command, label, reason } = entry;
        let item;
        if (command) {
          const risks = [...command.dangerClass, ...command.qualifiers].filter(risk => risk !== "READ");
          const suffix = " · " + risks.join(" · ");
          const title = risks.length && label.endsWith(suffix) ? label.slice(0, -suffix.length) : label;
          item = button(panel, title, () => choose(item, command));
          if (risks.length) detail(item, risks.join(" · "), "ws-danger");
          if (command.shortcut) detail(item, command.shortcut, "ws-menu-key");
          const blocked = reason || snapshot.inputHint?.(command.id);
          if (blocked) disable(item, blocked);
          else if (!emit) disable(item, "Command handler unavailable.");
        } else {
          item = button(panel, label, () => {
            levels.push(entry);
            draw();
          });
          item.setAttribute("aria-haspopup", "menu");
          chevron(item);
        }
        if (!focus || entry === previous) focus = item;
      }
      if (!focus) {
        focus = button(panel, "No commands", null);
        disable(focus, snapshot.registry ? "No commands available here." : "Command list unavailable. Reconnect.");
      }
      panel.hidden = false;
      position();
      (last ? panel.lastElementChild : focus).focus();
    }

    function open(tab, last = false) {
      active?.setAttribute("aria-expanded", "false");
      active = tab;
      tab.focus();
      tab.setAttribute("aria-expanded", "true");
      levels = [menus.get(tab.textContent)];
      draw(null, last);
    }

    for (const name of names) {
      const tab = button(bar, name, () => active === tab ? close() : open(tab));
      tab.setAttribute("aria-haspopup", "menu");
      tab.setAttribute("aria-expanded", "false");
      tab.onfocus = () => {
        for (const other of bar.children) other.tabIndex = other === tab ? 0 : -1;
      };
    }
    bar.firstElementChild.tabIndex = 0;

    function inside(target) {
      return bar.contains(target) || panel.contains(target);
    }

    function dismiss(event) {
      if (!inside(event.target)) close();
    }

    function keydown(event) {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey ||
          event.metaKey || (event.shiftKey && event.key !== "Tab")) return;
      const { key } = event;
      const target = doc.activeElement;
      const inPanel = panel.contains(target);
      if (key === "F10") {
        if (doc.querySelector("dialog[open]")) return;
        if (!inside(target)) opener = target;
        if (active || (inside(target) && opener)) close(true);
        else bar.firstElementChild.focus();
      } else if (!inside(target)) return;
      else if (key === "Tab" && active) {
        active.focus();
        close();
        return;
      } else if (key === "Escape") {
        if (levels.length > 1) back();
        else close(true);
      } else if (key === "Enter" || key === " ") {
        if (!event.repeat) target.click();
      } else if (key === "ArrowRight" && inPanel && target.hasAttribute("aria-haspopup")) {
        target.click();
      } else if (key === "ArrowLeft" && levels.length > 1) {
        back();
      } else if (key === "ArrowLeft" || key === "ArrowRight") {
        const tab = active || target;
        const next = key === "ArrowRight" ? tab.nextElementSibling || bar.firstElementChild
          : tab.previousElementSibling || bar.lastElementChild;
        if (active) open(next);
        else next.focus();
      } else if (key === "ArrowUp" || key === "ArrowDown") {
        if (!inPanel) open(target, key === "ArrowUp");
        else if (key === "ArrowUp") (target.previousElementSibling || panel.lastElementChild).focus();
        else (target.nextElementSibling || panel.firstElementChild).focus();
      } else if (key === "Home" || key === "End") {
        const parent = inPanel ? panel : bar;
        (key === "Home" ? parent.firstElementChild : parent.lastElementChild).focus();
      } else return;
      event.preventDefault();
      event.stopPropagation();
    }

    win.addEventListener("keydown", keydown, true);
    win.addEventListener("resize", position);
    doc.addEventListener("pointerdown", dismiss);
    doc.addEventListener("focusin", dismiss);
    return {
      update(next) {
        if (next.documentId !== snapshot.documentId || !Number.isSafeInteger(next.revision)
            || next.revision <= snapshot.revision) return false;
        close(true);
        try {
          menus = compose(next);
          snapshot = next;
        } catch (error) {
          snapshot = { ...next, registry: null };
          menus = compose(snapshot);
          throw error;
        }
        return true;
      },
      destroy() {
        win.removeEventListener("keydown", keydown, true);
        win.removeEventListener("resize", position);
        doc.removeEventListener("pointerdown", dismiss);
        doc.removeEventListener("focusin", dismiss);
        close(true, false);
        panel.remove();
        bar.replaceChildren();
        bar.classList.remove("ws-menus");
        bar.removeAttribute("aria-keyshortcuts");
      },
    };
  }

  return Object.freeze({ version: 1, load, compose, mount });
});
