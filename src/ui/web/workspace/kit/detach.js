(function (root) {
  "use strict";

  function mount(container, context) {
    const doc = container.ownerDocument;
    const win = doc.defaultView;
    const life = new AbortController();
    const {signal} = life;
    const windows = new Map();
    const emergency = doc.getElementById("stop-all");
    const receipts = doc.getElementById("stop-status");
    const safety = doc.getElementById("field-safety-root");
    const words = safety.querySelector("span");
    let current = context;
    let menuOpener;

    function button(label, action, icon) {
      const node = doc.createElement("button");
      node.type = "button";
      node.textContent = label;
      if (icon) node.prepend(win.CCWorkspaceTokens.symbol(icon));
      node.onclick = action;
      return node;
    }

    const trigger = button("", () => run("detach"));
    doc.getElementById("tools").append(trigger);
    const status = doc.createElement("div");
    status.className = "ws-detach-status ws-status";
    status.setAttribute("role", "status");
    doc.getElementById("announcements").append(status);
    const menu = doc.createElement("div");
    menu.className = "ws-detach-menu";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", "Document");
    menu.popover = "auto";
    const pop = button("Pop out", () => {
      if (pop.getAttribute("aria-disabled") === "true") return;
      menu.hidePopover();
      run("detach");
    }, "detach");
    pop.setAttribute("role", "menuitem");
    menu.append(pop);
    doc.body.append(menu);

    function active() {
      return current.active || current.documentId;
    }

    function tab(id) {
      const index = current.documentIds?.indexOf(id) ?? 0;
      return doc.querySelectorAll('.ws-documents [role="tab"]')[index];
    }

    function panel(id) {
      if (!current.documentIds) return container;
      return Array.from(container.children).find(node => node.dataset.documentId === id);
    }

    function announce(type, documentId, text) {
      status.textContent = text;
      current.emit?.(Object.freeze({type, documentId, revision: current.revision}));
    }

    function appearance(body) {
      const state = current.state || doc.body.dataset;
      body.dataset.theme = state.theme === "light" ? "light" : "dark";
      body.dataset.density = ["touch", "compact"].includes(state.density) ? state.density : "default";
    }

    function unavailable() {
      const reason = current.registry.reason("detach", current) ||
        current.registry.reason("redock", current);
      if (reason) return reason;
      if (!emergency || emergency.disabled || !win.open) return "Detach requires a second window with STOP ALL.";
      if (!windows.has(active()) && !panel(active())) return "No document to detach.";
      return "";
    }

    function render() {
      const reason = unavailable();
      const command = current.registry.commands.find(item => item.id === "detach");
      trigger.hidden = !command;
      trigger.replaceChildren(win.CCWorkspaceTokens.symbol("detach"), command?.label || "");
      trigger.title = reason || "Pop out the current tab into its own window";
      trigger.disabled = !!reason;
      trigger.setAttribute("aria-description", trigger.title);
      pop.setAttribute("aria-disabled", String(!!reason));
      pop.setAttribute("aria-description", reason);
      pop.title = reason;
      for (const id of current.documentIds || []) {
        const node = panel(id);
        if (node) node.hidden = id !== active();
      }
      for (const [id, entry] of windows) {
        entry.home.hidden = id !== active();
        appearance(entry.body);
      }
    }

    function redock(id, focus, closing = false) {
      const entry = windows.get(id);
      if (!entry) return false;
      windows.delete(id);
      const {child, home, page, label} = entry;
      page.hidden = id !== active();
      home.replaceWith(page);
      if (!closing && !child.closed) child.close();
      if (signal.aborted) return true;
      announce("redocked", id, label + " returned to the main window.");
      if (focus) {
        win.focus();
        const target = tab(id);
        if (target && id !== active()) target.click();
        (tab(id) || trigger).focus();
      }
      return true;
    }

    function open(id) {
      const previous = windows.get(id);
      if (previous && !previous.child.closed) {
        previous.child.focus();
        return true;
      }
      if (previous) redock(id, false, true);
      const page = panel(id);
      const label = tab(id)?.title || current.page || "Document";
      let child, dest;
      try {
        child = win.open("", "_blank", "popup");
        if (child && !child.closed && child !== win) dest = child.document;
      } catch {
        // Embedded hosts can refuse window access instead of returning null.
      }
      if (!dest?.body) {
        announce("blocked", id, "Popup blocked. Allow a second window or keep working here.");
        trigger.focus();
        return false;
      }

      dest.title = "Cyber Controller – " + label;
      dest.documentElement.lang = doc.documentElement.lang;
      for (const sheet of doc.head.querySelectorAll('style, link[rel="stylesheet"]')) {
        // A blank popup can leave linked stylesheets unloaded, including the safety warning.
        if (sheet.sheet && sheet.href && new URL(sheet.href).origin === win.location.origin) {
          const style = dest.createElement("style");
          style.textContent = Array.from(sheet.sheet.cssRules, rule => rule.cssText).join("\n");
          dest.head.append(style);
        } else {
          dest.head.append(sheet.cloneNode(true));
        }
      }
      const body = dest.body;
      body.className = "ws-detached";
      body.dataset.workspace = "";
      body.setAttribute("role", "dialog");
      body.setAttribute("aria-labelledby", "detached-title");
      appearance(body);
      const bar = dest.createElement("div");
      bar.className = "ws-detach-bar";
      bar.setAttribute("role", "toolbar");
      bar.setAttribute("aria-label", "Detached document");
      const stop = button(emergency.textContent, () => emergency.click(), "stop-all");
      stop.className = "ws-danger";
      stop.setAttribute("aria-keyshortcuts", "Control+Shift+F12");
      const heading = dest.createElement("h1");
      heading.id = "detached-title";
      heading.textContent = label;
      heading.title = label;
      const command = current.registry.commands.find(item => item.id === "redock");
      const back = () => run("redock", id);
      bar.append(stop, heading, button(command.label, back));
      const main = dest.createElement("main");
      const receipt = dest.createElement("div");
      receipt.className = "ws-detach-receipt ws-status";
      receipt.setAttribute("role", "status");
      receipt.textContent = receipts.textContent;
      const line = safety.cloneNode(true);
      line.querySelector("button").onclick = () => {
        win.focus();
        if (!doc.querySelector("dialog[open]")) safety.querySelector("button").click();
      };
      body.append(bar, line, main, receipt);
      const home = doc.createElement("div");
      home.className = "ws-detach-home";
      home.append(label + " · Second window", button(command.label, back));
      page.replaceWith(home);
      main.append(page);
      windows.set(id, {child, body, page, home, label, receipt, line});
      child.addEventListener("pagehide", () => {
        if (windows.get(id)?.child === child) redock(id, true, true);
      }, {once: true});
      child.addEventListener("keydown", event => {
        if (event.ctrlKey && event.shiftKey && event.key === "F12" && !event.metaKey && !event.altKey) {
          event.preventDefault();
          event.stopImmediatePropagation();
          if (!event.repeat) emergency.click();
        }
      }, true);
      announce("detached", id, label + " opened in a second window.");
      stop.focus();
      return true;
    }

    function invoke(event, id = active()) {
      if (signal.aborted || event.revision !== current.revision ||
          event.registryRevision !== current.registry.revision) return false;
      try {
        current.registry.resolve(event, current);
      } catch {
        return false;
      }
      if (event.id === "redock") return redock(id, true);
      if (event.id !== "detach" || id !== active() || unavailable()) return false;
      return open(id);
    }

    function run(command, id) {
      return invoke({id: command, request: {}, registryRevision: current.registry.revision,
        documentId: current.documentId, revision: current.revision}, id);
    }

    function tabAction(event) {
      const target = event.target.closest('.ws-documents [role="tab"]');
      if (!target || event.defaultPrevented) return;
      if (event.type === "keydown" && !(event.key === "ContextMenu" ||
          (event.shiftKey && event.key === "F10"))) return;
      if (target.getAttribute("aria-selected") !== "true") target.click();
      if (event.type === "dblclick") {
        run("detach");
        return;
      }
      event.preventDefault();
      menuOpener = tab(active());
      const rect = menuOpener.getBoundingClientRect();
      menu.showPopover();
      menu.style.left = Math.max(0, Math.min(rect.left, win.innerWidth - menu.offsetWidth)) + "px";
      menu.style.top = Math.max(0, Math.min(rect.bottom, win.innerHeight - menu.offsetHeight)) + "px";
      pop.focus();
    }

    pop.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        menu.hidePopover();
        menuOpener.focus();
      }
    });
    for (const type of ["dblclick", "contextmenu", "keydown"]) {
      doc.addEventListener(type, tabAction, {signal});
    }
    const observer = new MutationObserver(() => {
      for (const {receipt, line} of windows.values()) {
        if (receipt.textContent !== receipts.textContent) receipt.textContent = receipts.textContent;
        const message = line.querySelector("span");
        if (message.textContent !== words.textContent) {
          message.textContent = words.textContent;
          line.querySelector("button").hidden = !words.textContent;
        }
      }
    });
    observer.observe(receipts, {childList: true});
    observer.observe(words, {childList: true});
    win.addEventListener("focus", () => {
      for (const [id, entry] of windows) {
        if (entry.child.closed) redock(id, false, true);
      }
    }, {signal});
    win.addEventListener("pagehide", destroy, {signal});
    render();

    function destroy() {
      life.abort();
      observer.disconnect();
      for (const id of windows.keys()) redock(id, false);
      trigger.remove();
      menu.remove();
      status.remove();
    }

    function update(next) {
      if (signal.aborted || next.documentId !== current.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return false;
      current = next;
      menu.hidePopover();
      for (const id of windows.keys()) {
        if ((next.documentIds && !next.documentIds.includes(id)) ||
            next.registry.reason("detach", next) || next.registry.reason("redock", next)) redock(id, false);
      }
      render();
      return true;
    }

    return Object.freeze({invoke, update, destroy});
  }

  const api = Object.freeze({version: 1, mount});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCDetach = api;
})(globalThis);
