window.CCPalette = (function () {
  "use strict";
  const groups = [];
  const children = new Map();
  let layout, storage, pages, navigate, waitingForDialog;

  function addTabs(bar, buttons, visible) {
    const parent = bar.closest(".sub");
    groups.push({
      view: bar.closest(".view").dataset.view, name: bar.dataset.tabs,
      parent: parent && parent.dataset.sub, buttons, visible
    });
  }

  function saveLayout() {
    if (!storage) return;
    try {
      storage.setItem("cc.layout", JSON.stringify(layout));
    } catch { /* Navigation still works without browser storage. */ }
  }

  function selectTab(name, sub) {
    if (!layout) return;
    const status = document.getElementById("subtab-status");
    if (!status.hidden && layout.tabs[name] !== sub) {
      status.hidden = true;
      history.replaceState(history.state, "", "#" + layout.view);
    }
    layout.tabs[name] = sub;
    saveLayout();
  }

  function findTab(group, sub) {
    return group.buttons.find(b => b.dataset.sub === sub && group.visible(b));
  }

  function tabsFor(group, button) {
    const tabs = { [group.name]: button.dataset.sub };
    if (group.parent) tabs[group.view] = group.parent;
    return tabs;
  }

  function selectView(view) {
    if (!layout) return;
    document.getElementById("subtab-status").hidden = true;
    layout.view = view;
    // Activate only the page being shown. Some tabs load their content on click.
    for (const group of groups) {
      if (group.view !== view) continue;
      const button = findTab(group, layout.tabs[group.name]);
      if (button && !button.classList.contains("on")) button.click();
    }
    saveLayout();
  }

  function modalOpen() {
    return document.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)');
  }

  function showPage(view, tabs, focus = true) {
    const page = pages.find(item => item.dataset.view === view);
    if (!layout || !page || modalOpen()) return false;
    const changes = groups.filter(group => group.view === view && tabs[group.name]);
    if (changes.some(group => !findTab(group, tabs[group.name]))) return false;
    for (const group of changes) layout.tabs[group.name] = tabs[group.name];
    navigate(page);
    if (focus) document.getElementById("heading-" + view).focus();
    return true;
  }

  function openAddress() {
    waitingForDialog?.disconnect();
    const hash = location.hash;
    const status = document.getElementById("subtab-status");
    status.hidden = true;
    const dialog = hash && modalOpen();
    if (dialog) {
      waitingForDialog = new MutationObserver(() => {
        waitingForDialog.disconnect();
        if (location.hash === hash) openAddress();
      });
      waitingForDialog.observe(dialog, {attributes: true, attributeFilter: ["open", "hidden", "aria-modal"]});
      return false;
    }
    const id = hash.slice(1);
    if (!id.startsWith("subtab-")) {
      return id !== layout.view && showPage(id, {}, false);
    }
    for (const group of groups) {
      const button = group.buttons.find(item => item.id === id);
      if (!button) continue;
      if (showPage(group.view, tabsFor(group, button), false)) return true;
      const parent = group.parent ? {[group.view]: group.parent} : {};
      if (!showPage(group.view, parent, false)) return false;
      // Navigation writes the view hash. Keep the requested tab until Pro can open it.
      history.replaceState(history.state, "", hash);
      status.textContent = button.textContent.trim() + " is a Pro tab. Switch to Pro to open it.";
      status.hidden = false;
      return true;
    }
    return false;
  }

  function connectPopup(child) {
    if (!layout || child.opener !== window || !pages.some(item => child.name === "cc_" + item.dataset.view)) return;
    children.set(child.name, child);
    return layout;
  }

  function rememberPlacement() {
    const key = "cc.placement." + window.name;
    window.addEventListener("pagehide", function () {
      const bounds = { x: window.screenX, y: window.screenY, width: window.outerWidth, height: window.outerHeight };
      try { localStorage.setItem(key, JSON.stringify(bounds)); } catch { /* Storage can be disabled. */ }
    });
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      if (!saved) return;
      const { x, y, width, height } = saved;
      if (![x, y, width, height].every(Number.isSafeInteger) || width < 320 || height < 240) return;
      const left = screen.availLeft || 0, top = screen.availTop || 0;
      if (x < left || y < top || x + width > left + screen.availWidth || y + height > top + screen.availHeight) return;
      window.resizeTo(width, height);
      window.moveTo(x, y);
    } catch { /* Browsers can restrict popup placement. */ }
  }

  function mountWorkspace(panels, names, activateNav, closeDrawer) {
    pages = panels;
    navigate = function (page) {
      closeDrawer();
      activateNav(page, false);
    };
    const pop = document.getElementById("pop-out");
    const dock = document.getElementById("redock");
    const detached = pages.some(item => window.name === "cc_" + item.dataset.view);
    dock.hidden = !detached;
    pop.hidden = detached;
    pop.addEventListener("click", function () {
      if (!layout) return;
      // The existing Pop out action reuses a named window, even for the same hash.
      const child = children.get("cc_" + layout.view);
      try {
        if (child && !child.closed) child.CCPalette.showPage(layout.view, layout.tabs);
      } catch { /* The previous window has navigated away. */ }
    });
    dock.addEventListener("click", function () {
      try {
        const main = window.opener;
        if (layout && main && !main.closed && main.CCPalette.showPage(layout.view, layout.tabs)) {
          main.focus();
          window.close();
          return;
        }
      } catch { /* No longer a workspace on this origin. */ }
      document.getElementById("redock-status").showModal();
    });

    document.addEventListener("DOMContentLoaded", function () {
      let saved, original;
      try {
        storage = detached ? window.sessionStorage : window.localStorage;
        saved = JSON.parse(storage.getItem("cc.layout"));
      } catch { /* Keep the page defaults. */ }
      if (detached) {
        try {
          original = window.opener?.CCPalette?.connectPopup(window);
        } catch { /* The opener might have closed. */ }
        if (original) rememberPlacement();
      }
      const current = pages.find(item => item.classList.contains("on")).dataset.view;
      layout = { view: current, tabs: {} };
      const stored = saved || original;
      for (const group of groups) {
        const button = findTab(group, stored?.tabs?.[group.name]) || group.buttons.find(b => b.classList.contains("on"));
        layout.tabs[group.name] = button.dataset.sub;
      }
      window.addEventListener("hashchange", openAddress);
      document.getElementById("depth").addEventListener("click", event => {
        if (event.target.closest("button")?.dataset.depth === "pro") openAddress();
      });
      if (openAddress()) return;
      if (!location.hash && stored && stored.view !== current) {
        const visible = pages.some(item => item.dataset.view === stored.view && !item.hidden);
        if (visible && showPage(stored.view, {}, false)) return;
      }
      selectView(current);
    });

    function paletteCommands() {
      const items = [];
      for (const item of pages) {
        const view = item.dataset.view;
        items.push({ label: names[view], run: () => showPage(view, {}) });
        for (const group of groups) {
          if (group.view !== view) continue;
          for (const button of group.buttons.filter(group.visible)) {
            const tabs = tabsFor(group, button);
            const prefix = group.name === "xcomm" ? "Cross-Comm / " : "";
            items.push({
              label: names[view] + " / " + prefix + button.textContent.trim(),
              run() { if (showPage(view, tabs)) button.focus(); }
            });
          }
        }
      }
      document.querySelectorAll("#help-card details > summary").forEach(function (summary) {
        items.push({
          label: "Help / " + summary.textContent.trim(),
          run() {
            if (!showPage("settings", {})) return;
            summary.parentElement.open = true;
            summary.focus();
          }
        });
      });
      const depth = document.querySelector("#depth button:not(.on)");
      items.push({ label: "Switch to " + depth.textContent + " mode (Ctrl+M)", run: () => depth.click() });
      items.push(detached
        ? { label: "Redock in main window", run: () => dock.click() }
        : { label: "Pop out (detach) current view", run: () => pop.click() });
      return items;
    }
    bindSearch(paletteCommands, closeDrawer);
  }

  function bindSearch(paletteCommands, closeDrawer) {
    const dialog = document.getElementById("command-palette");
    const input = document.getElementById("command-search");
    const results = document.getElementById("command-results");
    const status = document.getElementById("command-status");
    const go = document.getElementById("command-go");
    let items, matches, previous;

    function announceSelection() {
      const item = matches[results.selectedIndex];
      go.disabled = !item;
      status.textContent = item
        ? item.label + " · " + (results.selectedIndex + 1) + " of " + matches.length
        : "No matching pages or commands.";
    }

    function filterCommands() {
      const words = input.value.trim().toLowerCase().replace(/-/g, "").split(/\s+/);
      matches = items.filter(item => {
        const label = item.label.toLowerCase().replace(/-/g, "");
        return words.every(word => label.includes(word));
      });
      results.textContent = "";
      for (const item of matches) {
        const option = document.createElement("option");
        option.textContent = item.label;
        results.appendChild(option);
      }
      results.selectedIndex = matches.length ? 0 : -1;
      announceSelection();
    }

    function openSearch() {
      if (modalOpen()) return;
      closeDrawer();
      previous = document.activeElement;
      items = paletteCommands();
      input.value = "";
      filterCommands();
      dialog.showModal();
      input.focus();
    }

    function closeSearch() {
      dialog.close();
      previous.focus();
    }

    function chooseCommand() {
      const item = matches[results.selectedIndex];
      if (!item) return;
      closeSearch();
      item.run();
    }

    document.getElementById("command-open").addEventListener("click", openSearch);
    document.getElementById("command-close").addEventListener("click", closeSearch);
    go.addEventListener("click", chooseCommand);
    input.addEventListener("input", filterCommands);
    results.addEventListener("change", announceSelection);
    results.addEventListener("click", function (e) {
      if (e.target.tagName === "OPTION") chooseCommand();
    });
    dialog.addEventListener("cancel", function (e) {
      e.preventDefault();
      closeSearch();
    });
    dialog.addEventListener("keydown", function (e) {
      e.stopPropagation();
      if (e.isComposing || e.keyCode === 229) return;
      if (e.key === "Escape") {
        e.preventDefault();
        closeSearch();
      } else if (e.key === "Enter" && (e.target === input || e.target === results)) {
        e.preventDefault();
        if (!e.repeat) chooseCommand();
      } else if (e.target === input && (e.key === "ArrowDown" || e.key === "ArrowUp")) {
        e.preventDefault();
        const n = matches.length;
        if (!n) return;
        results.selectedIndex = (results.selectedIndex + (e.key === "ArrowDown" ? 1 : -1) + n) % n;
        announceSelection();
      }
    });
    document.addEventListener("keydown", function (e) {
      if (e.defaultPrevented || e.isComposing || e.keyCode === 229 || e.altKey || e.shiftKey ||
          !(e.ctrlKey || e.metaKey) || e.key.toLowerCase() !== "k") return;
      e.preventDefault();
      if (!e.repeat) openSearch();
    });
  }

  return { addTabs, mountWorkspace, selectView, selectTab, connectPopup, showPage };
})();
