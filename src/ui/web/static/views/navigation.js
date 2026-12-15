window.CCViews = window.CCViews || {};
window.CCViews["navigation"] = function (ctx) {
  "use strict";
  const { settingsWriteFeedback, postJSON } = ctx;

  document.querySelectorAll(
    "#dash-dev-msg, #fw-port-msg, #rule-msg, #bc-status, #wd-msg, #flock-msg, #pw-status"
  ).forEach(function (message) {
    message.setAttribute("role", "status");
  });
  document.getElementById("ant-result").setAttribute("aria-live", "polite");

  // The node list replaces its controls on refresh. Only the action message is live.
  var nodes = document.getElementById("mesh-nodes-body");
  new MutationObserver(function () {
    var message = nodes.querySelector("#mesh-nodes-msg");
    if (message) message.setAttribute("role", "status");
  }).observe(nodes, { childList: true });

  // Each progress event rewrites the phase, even when only the percentage changed.
  var phase = document.getElementById("fw-status");
  var firmwareAnnouncement = document.getElementById("firmware-announcement");
  new MutationObserver(function () {
    if (phase.textContent !== firmwareAnnouncement.textContent) {
      firmwareAnnouncement.textContent = phase.textContent;
    }
  }).observe(phase, { childList: true });

  // Console feedback can contain the entire command. Announce only its outcome.
  var commandStatus = document.getElementById("op-status");
  var commandAnnouncement = document.getElementById("command-announcement");
  new MutationObserver(function () {
    var result = commandStatus.textContent;
    if (result.startsWith("» sent:")) commandAnnouncement.textContent = "Command sent.";
    else if (result.startsWith("cancelled:")) commandAnnouncement.textContent = "Command cancelled.";
    else if (result.startsWith("error:")) commandAnnouncement.textContent = "Command failed. Check the console.";
    else if (result) commandAnnouncement.textContent = "Check the command and selected device.";
  }).observe(commandStatus, { childList: true });

  // The rail and each subtab bar keep separate keyboard focus.
  var crumbNames = {
    device: "DEVICE", hunt: "HUNT", operate: "OPERATE", crack: "CRACK", recon: "RECON", ruview: "RUVIEW",
    drive: "DRIVE", scanners: "SCANNER NODES", radio: "RADIO", lora: "LORA", alerts: "ALERTS",
    map: "MAP", "offline-data": "OFFLINE DATA", terminal: "TERMINAL", settings: "SETTINGS"
  };
  var crumb = document.getElementById("crumb");

  // Keep the navigation landmark around a roving-tabindex tablist.
  var rail = document.getElementById("rail");
  var navitems = Array.prototype.slice.call(rail.querySelectorAll(".navitem"));
  var railTabs = document.getElementById("rail-tabs");
  railTabs.setAttribute("role", "tablist");
  railTabs.setAttribute("aria-orientation", "vertical");
  railTabs.setAttribute("aria-label", "Workspace");
  navitems.forEach(function (n) {
    var on = n.classList.contains("on");
    n.setAttribute("role", "tab");
    n.setAttribute("tabindex", on ? "0" : "-1");
    n.setAttribute("aria-selected", on ? "true" : "false");
    var g = n.querySelector(".g");
    if (g) g.setAttribute("aria-hidden", "true");   // the label already supplies the accessible name
  });

  // The firmware transcript needs the full height of the workspace
  // only while its tab is visible. The desktop shell ships Qt 5.15
  // with Chromium 87, which lacks :has(). Toggle a class here so the
  // layout works in that engine too.
  function updateFwMode() {
    var main = document.getElementById("main");
    if (!main) return;
    var view = main.querySelector(".view.on");
    var sub = view ? view.querySelector(":scope > .sub.on") : null;
    main.classList.toggle("fw-mode", !!(sub && sub.dataset.sub === "fw"));
  }

  function syncFieldPanels() {
    [window.CCDrive, window.CCScanners, window.CCSdr, window.CCListen, window.CCAircraft,
     window.CCLora, window.CCAlerts, window.CCFinder, window.CCGeoMap, window.CCUploads,
     window.CCHostRadio, window.CCQmImport, window.CCQmLink, window.CCDriveReport
    ].forEach(function (panel) {
      if (panel) panel.syncVisibility();
    });
  }

  function activateNav(it, focusIt) {
    if (!it) return;
    var v = it.dataset.view;
    navitems.forEach(function (n) {
      var on = n === it;
      n.classList.toggle("on", on);
      n.setAttribute("aria-selected", on ? "true" : "false");
      n.setAttribute("tabindex", on ? "0" : "-1");
    });
    document.querySelectorAll(".main .view").forEach(function (sec) { sec.classList.toggle("on", sec.dataset.view === v); });
    if (window.CCPalette) window.CCPalette.selectView(v);
    updateFwMode();   // the active subtab can change with the main view
    var view = document.querySelector('.view[data-view="' + v + '"]');
    var tabs = view.querySelector(".subtabs button.on");
    var subName = tabs ? tabs.textContent : "";
    crumb.innerHTML = "<b>" + crumbNames[v] + "</b>" + (subName ? " ▸ " + subName : "");
    document.getElementById("main").scrollTop = 0;
    // Reflect the active surface in the URL (no scroll jump) so "Pop out" can deep-link to it.
    if (window.history && history.replaceState) history.replaceState(null, "", "#" + v);
    if (window.__ccPollTick) { window.__ccPollTick(); }   // instant refresh for the surface just shown
    if (v === "crack" && window.__ccRefreshCaptures) { window.__ccRefreshCaptures(); }
    if (window.CCMeshStatus) window.CCMeshStatus.syncVisibility();   // main-nav enter/leave invalidates + refreshes the Mesh read
    if (window.CCIncidents) window.CCIncidents.syncVisibility();     // Incidents workspace: main-nav leave aborts an in-flight import
    if (window.CCOfflineData) window.CCOfflineData.syncVisibility();  // Offline Data: main-nav leave aborts an in-flight summarize
    if (window.CCRecon) window.CCRecon.syncVisibility();              // Recon: loads on enter, stops polling on leave
    if (window.CCRuView) window.CCRuView.syncVisibility();            // RuView: polls while it is seen, stops on leave
    syncFieldPanels();
    if (v === "settings" && window.CCActivity) window.CCActivity.refresh();   // the log as it is now, not as the page found it
    if (focusIt) it.focus();
  }

  var railMenu = document.getElementById("rail-menu");
  var railBackdrop = document.getElementById("rail-backdrop");
  var narrowRail = window.matchMedia("(max-width: 719px)");
  var drawerOpen = false;

  function setDrawer(open, focusTarget) {
    drawerOpen = narrowRail.matches && open;
    document.getElementById("app").classList.toggle("rail-open", drawerOpen);
    rail.hidden = narrowRail.matches && !drawerOpen;
    railBackdrop.hidden = !drawerOpen;
    railMenu.setAttribute("aria-expanded", drawerOpen ? "true" : "false");
    railMenu.setAttribute("aria-label", drawerOpen ? "Close navigation" : "Open navigation");
    if (focusTarget) focusTarget.focus();
  }

  function chooseNav(it) {
    activateNav(it, false);
    if (narrowRail.matches) {
      var heading = document.querySelector('.view[data-view="' + it.dataset.view + '"]').querySelector(".view-title");
      setDrawer(false, heading);
    }
  }

  railMenu.addEventListener("click", function () {
    setDrawer(!drawerOpen, drawerOpen ? railMenu : rail.querySelector(".navitem.on"));
  });
  railBackdrop.addEventListener("click", function () { setDrawer(false, railMenu); });
  document.addEventListener("click", function (e) {
    var target = /** @type {Node} */ (e.target);
    if (drawerOpen && !rail.contains(target) && !railMenu.contains(target)) setDrawer(false, railMenu);
  });
  document.addEventListener("keydown", function (e) {
    if (!drawerOpen) return;
    if (e.key === "Escape") {
      e.preventDefault();
      setDrawer(false, railMenu);
    } else if (e.key === "Tab") {
      e.preventDefault();
      var activeTab = /** @type {HTMLElement} */ (rail.querySelector(".navitem.on"));
      (document.activeElement === railMenu ? activeTab : railMenu).focus();
    }
  });
  narrowRail.addEventListener("change", function () {
    var target = narrowRail.matches && rail.contains(document.activeElement) ? railMenu : null;
    var focused = document.activeElement;
    if (!narrowRail.matches && (focused === railMenu || (focused && focused.classList.contains("view-title")))) {
      target = rail.querySelector(".navitem.on");
    }
    setDrawer(false, target);
  });
  setDrawer(false);

  rail.addEventListener("click", function (e) {
    var it = e.target.closest(".navitem");
    if (it) chooseNav(it);
  });
  rail.addEventListener("keydown", function (e) {
    var cur = document.activeElement && document.activeElement.closest ? document.activeElement.closest(".navitem") : null;
    var idx = navitems.indexOf(cur);
    if (idx < 0) return;
    var next = -1;
    if (e.key === "ArrowDown" || e.key === "ArrowRight") next = (idx + 1) % navitems.length;
    else if (e.key === "ArrowUp" || e.key === "ArrowLeft") next = (idx - 1 + navitems.length) % navitems.length;
    else if (e.key === "Home") next = 0;
    else if (e.key === "End") next = navitems.length - 1;
    else if (e.key === "Enter" || e.key === " ") { e.preventDefault(); chooseNav(navitems[idx]); return; }
    else return;
    e.preventDefault();
    activateNav(navitems[next], true);
  });

  document.querySelectorAll(".subtabs").forEach(function (bar) {
    bar.setAttribute("role", "tablist");
    var subButtons = Array.prototype.slice.call(bar.querySelectorAll("button"));
    subButtons.forEach(function (x) {
      var on = x.classList.contains("on");
      x.setAttribute("role", "tab");
      x.setAttribute("aria-selected", on ? "true" : "false");
      x.setAttribute("tabindex", on ? "0" : "-1");   // roving tabindex: only the active tab is a Tab stop
    });
    // Selection follows focus within this bar. Keyboard navigation and
    // clicks must update the same panels, breadcrumbs and polling state.
    function activateSub(b, focusIt) {
      var scope = bar.parentElement;
      subButtons.forEach(function (x) {
        var on = x === b;
        x.classList.toggle("on", on);
        x.setAttribute("aria-selected", on ? "true" : "false");
        x.setAttribute("tabindex", on ? "0" : "-1");
      });
      scope.querySelectorAll(":scope > .sub").forEach(function (s) { s.classList.toggle("on", s.dataset.sub === b.dataset.sub); });
      if (window.CCPalette) window.CCPalette.selectTab(bar.dataset.tabs, b.dataset.sub);
      if (window.CCMeshStatus) window.CCMeshStatus.syncVisibility();   // Mesh workspace: refresh on enter, drop in-flight on leave
      if (window.CCIncidents) window.CCIncidents.syncVisibility();     // Incidents workspace: drop in-flight import on subtab leave
      if (["drive", "scanners", "radio", "lora", "alerts", "map"].includes(bar.dataset.tabs)) {
        syncFieldPanels();
      }
      updateFwMode();   // entering/leaving the FW sub-tab toggles the full-height workspace layout
      if (bar.dataset.tabs && crumbNames[scope.dataset.view]) {
        crumb.innerHTML = "<b>" + crumbNames[scope.dataset.view] + "</b> ▸ " + b.textContent;
      }
      if (window.__ccPollTick) window.__ccPollTick();
      if (focusIt && b.focus) b.focus();
    }
    bar.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (b && subButtons.indexOf(b) >= 0) activateSub(b, false);
    });
    // Simple mode hides .pro-tab buttons through #app.pro-hidden.
    // Check on each key press because the user can change modes
    // after the tab handlers are installed.
    function subVisible(btn) {
      if (!btn.classList.contains("pro-tab")) return true;
      var app = document.getElementById("app");
      return !(app && app.classList && app.classList.contains("pro-hidden"));
    }
    if (window.CCPalette) window.CCPalette.addTabs(bar, subButtons, subVisible);
    function stepTo(fromIdx, dir) {   // next visible tab in a direction, wrapping; the current index if none other
      var n = subButtons.length;
      for (var i = 1; i <= n; i++) {
        var j = ((fromIdx + dir * i) % n + n) % n;
        if (subVisible(subButtons[j])) return j;
      }
      return fromIdx;
    }
    function edgeVisible(dir) {   // dir 1 -> first visible tab, dir -1 -> last visible tab
      var n = subButtons.length;
      for (var i = 0; i < n; i++) {
        var j = dir > 0 ? i : n - 1 - i;
        if (subVisible(subButtons[j])) return j;
      }
      return -1;
    }
    // Arrow keys, Home and End stay in this bar and skip hidden tabs.
    // Keep focus and selection together for keyboard and screen reader users.
    // Enter and Space already trigger a click, so handling them would fire twice.
    bar.addEventListener("keydown", function (e) {
      var cur = document.activeElement && document.activeElement.closest ? document.activeElement.closest("button") : null;
      var idx = subButtons.indexOf(cur);
      if (idx < 0) return;   // another tab bar can own focus
      var next;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") next = stepTo(idx, 1);
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = stepTo(idx, -1);
      else if (e.key === "Home") next = edgeVisible(1);
      else if (e.key === "End") next = edgeVisible(-1);
      else return;   // native buttons already handle Enter and Space
      e.preventDefault();
      if (next >= 0 && next !== idx) activateSub(subButtons[next], true);
    });
  });

  updateFwMode();   // reflect whatever sub-tab the page loaded with (e.g. a #view deep-link)

  function compactControls(scope) {
    return Array.from(scope.querySelectorAll("button,input,select,textarea,summary,a[href],[tabindex]"))
      .filter(function (el) {
        return el.tabIndex >= 0 && !el.matches(':disabled,[aria-disabled="true"]') &&
          el.getClientRects().length && getComputedStyle(el).visibility === "visible";
      });
  }

  function stepControl(scope, step) {
    var stops = compactControls(scope);
    var index = stops.indexOf(document.activeElement);
    stops[(index + step + stops.length) % stops.length].focus();
  }

  var padHint = document.querySelector("#pad-hint");
  if (padHint) {
    var main = document.getElementById("main");
    var fieldSelector = "input:not([type=checkbox]),select,textarea,[contenteditable=true]";
    function hidePadHint() { padHint.hidden = true; }
    main.addEventListener("focusout", hidePadHint);
    main.addEventListener("pointerdown", hidePadHint);
    narrowRail.addEventListener("change", hidePadHint);

    // Catch Enter before an editable command field can send anything.
    document.getElementById("app").addEventListener("keydown", function (e) {
      if (!narrowRail.matches || e.isComposing || e.target.closest("dialog")) return;
      if ((e.key === "ArrowDown" || e.key === "ArrowUp") && e.target.closest(".subtabs")) {
        moveCompact(e);
        if (e.defaultPrevented) e.stopPropagation();
        return;
      }
      if (e.key === "Enter" && e.repeat) {
        e.preventDefault();
        e.stopPropagation();
        return;
      }
      if (padHint.hidden || !e.target.matches(fieldSelector)) return;
      if (e.key === "Enter") {
        e.preventDefault();
        e.stopPropagation();
        hidePadHint();
      } else if (!["ArrowUp", "ArrowDown", "Escape"].includes(e.key)) {
        hidePadHint();
      }
    }, true);

    function moveCompact(e) {
      if (!narrowRail.matches || drawerOpen || e.defaultPrevented || e.isComposing ||
          e.ctrlKey || e.altKey || e.metaKey || e.shiftKey ||
          !["ArrowDown", "ArrowUp", "ArrowLeft", "ArrowRight", "Escape", "Enter"].includes(e.key)) return;
      if (document.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)')) return;
      var active = document.activeElement;
      var topbar = active.closest(".topbar");
      if (active !== document.body && !topbar && !main.contains(active)) return;
      if (active.closest('[role="menu"],[role="listbox"],[role="tree"],[role="grid"],[role="combobox"]')) return;
      if (e.key === "Enter") {
        if (active.matches('input[type="checkbox"]')) {
          e.preventDefault();
          active.click();
        }
        return;
      }
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        if (!topbar) return;
        e.preventDefault();
        stepControl(topbar, e.key === "ArrowRight" ? 1 : -1);
        return;
      }
      if (active.matches(fieldSelector) && padHint.hidden) {
        if (e.key === "Escape") {
          e.preventDefault();
          padHint.hidden = false;
        }
        return;
      }
      e.preventDefault();
      if (e.key === "Escape" || active === document.body) {
        railMenu.focus();
        return;
      }
      var controls = compactControls(main.querySelector(".view.on"));
      var index = controls.indexOf(active);
      var next = e.key === "ArrowDown" ? controls[index + 1] : controls[index < 0 ? controls.length - 1 : index - 1];
      (next || railMenu).focus();
      padHint.hidden = !next || !next.matches(fieldSelector);
    }
    document.addEventListener("keydown", moveCompact);
  }

  var options = document.querySelector("#display-options");
  var displayStatus = document.getElementById("display-status");
  if (options && displayStatus) {
    displayStatus.after(options);
    options.hidden = false;
    var palette = document.getElementById("display-palette");
    var paletteStatus = document.getElementById("palette-status");
    function applyPalette(value) {
      palette.value = value === "ocean" || value === "contrast" ? value : "purple";
      document.documentElement.classList.toggle("ocean", palette.value === "ocean");
      document.documentElement.classList.toggle("contrast", palette.value === "contrast");
    }
    try {
      applyPalette(window.localStorage.getItem("cc.palette"));
    } catch {
      paletteStatus.textContent = "Browser storage is unavailable. Using Ace Purple.";
    }
    palette.addEventListener("change", function () {
      applyPalette(palette.value);
      try {
        window.localStorage.setItem("cc.palette", palette.value);
        paletteStatus.textContent = "Palette saved in this browser.";
      } catch {
        paletteStatus.textContent = "Palette applied for this page only.";
      }
    });
  }

  var folderPicker = document.querySelector("#folder-picker");
  var browse = document.getElementById("folder-browse");
  var vault = document.getElementById("set-vault-dir");
  var vaultEdit = document.getElementById("vault-edit");
  function pickFolder(op, onChoose) {
    if (!folderPicker || folderPicker.open) return;
    var titles = { backup: "Back up to folder", restore: "Restore from folder", vault: "Edit firmware vault folder" };
    document.getElementById("folder-title").textContent = titles[op];
    var field = document.getElementById("folder-path");
    field.value = op === "vault" ? vault.value : "";
    var bridge = window.ccbridge;
    browse.hidden = !bridge || typeof bridge.pickFolder !== "function";
    browse.onclick = function chooseNative() {
      bridge.pickFolder(op === "vault" ? "firmware_vault" : op, field.value, function (path) {
        if (folderPicker.open && browse.onclick === chooseNative && typeof path === "string" && path) {
          field.value = path;
        }
      });
    };
    var previous = document.activeElement;
    folderPicker.returnValue = "";
    folderPicker.addEventListener("close", function () {
      var path = field.value;
      field.value = "";
      browse.onclick = null;
      previous.focus();
      if (folderPicker.returnValue === "choose" && path.trim()) onChoose(path);
    }, { once: true });
    folderPicker.showModal();
  }
  ctx.pickFolder = pickFolder;
  if (folderPicker && vault && vaultEdit) {
    folderPicker.addEventListener("keydown", function (e) {
      if (!narrowRail.matches || e.isComposing || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
      e.preventDefault();
      stepControl(folderPicker, e.key === "ArrowDown" ? 1 : -1);
    });
    vault.after(vaultEdit);
    vaultEdit.hidden = false;
    function syncVaultEdit() { vaultEdit.disabled = vault.disabled; }
    syncVaultEdit();
    new MutationObserver(syncVaultEdit).observe(vault, { attributes: true, attributeFilter: ["disabled"] });
    vaultEdit.addEventListener("click", function () {
      if (vault.disabled) return;
      pickFolder("vault", function (path) {
        if (vault.disabled) return;
        vault.value = path;
        vault.dispatchEvent(new Event("input", { bubbles: true }));
      });
    });
  }

  document.querySelectorAll("#depth button").forEach(function (x) {
    x.setAttribute("aria-pressed", x.classList.contains("on") ? "true" : "false");
  });
  document.getElementById("depth").addEventListener("click", function (e) {
    var b = e.target.closest("button");
    if (!b) return;
    document.querySelectorAll("#depth button").forEach(function (x) {
      var on = x === b;
      x.classList.toggle("on", on);
      x.setAttribute("aria-pressed", on ? "true" : "false");
    });
    var simple = b.dataset.depth === "simple";
    document.getElementById("app").classList.toggle("pro-hidden", simple);
    // Simple mode can hide the selected panel. Choose the first visible
    // tab in each affected bar so the workspace never opens on a blank pane.
    if (simple) {
      document.querySelectorAll(".subtabs").forEach(function (bar) {
        var active = bar.querySelector("button.on");
        if (active && active.classList.contains("pro-tab")) {
          var firstPlain = bar.querySelector("button:not(.pro-tab)");
          if (firstPlain) firstPlain.click();
        }
      });
    }
  });

  // Keyboard and pointer changes share the saved depth setting.
  // Compare against the server value so loading it or clicking the
  // active option doesn't cause a redundant save.
  var storedDepth = document.getElementById("app").classList.contains("pro-hidden") ? "simple" : "pro";
  function setDepth(mode) {
    storedDepth = mode === "simple" ? "simple" : "pro";
    var wanted = document.querySelector('#depth button[data-depth="' + storedDepth + '"]');
    if (!wanted.classList.contains("on")) wanted.click();
  }
  document.getElementById("depth").addEventListener("click", function (e) {
    var b = e.target.closest("button");
    if (!b || b.dataset.depth === storedDepth) return;
    storedDepth = b.dataset.depth;
    postJSON("/api/settings", { interface: { mode: storedDepth } }).then(function (r) {
      if (r.run_only || r.problem) settingsWriteFeedback(r, "saved ✓");
    }).catch(function () {
      /* the view still switched; the next change saves again */
    });
  });
  document.addEventListener("keydown", function (e) {
    if (!e.ctrlKey || e.altKey || e.shiftKey || e.metaKey || e.key.toLowerCase() !== "m") return;
    if (!document.getElementById("first-run").hidden) return;
    e.preventDefault();
    document.querySelector("#depth button:not(.on)").click();
  });   // Ctrl+M is unavailable while the first-run notice is open.

  // Use the rail handler so the gear also updates navigation state.
  var gearBtn = document.querySelector('.topbar .icon-btn[title="Settings"]');
  if (gearBtn) gearBtn.addEventListener("click", function () {
    var s = document.querySelector('.navitem[data-view="settings"]');
    if (s) s.click();
  });

  if (window.CCPalette) window.CCPalette.mountWorkspace(navitems, crumbNames, activateNav, function () {
    if (drawerOpen) setDrawer(false, railMenu);
  });
  Object.assign(ctx, { crumbNames, activateNav, setDepth });
};
