(function () {
  "use strict";

  // The desktop shell and Basic-auth links can put credentials in the URL.
  // Relative fetch requests inherit them, and browsers reject such URLs.
  // The initial page request has already set the session cookie, so it's
  // safe to strip the credentials from the address before the first fetch.
  // Subsequent requests use the cookie.
  if (location.username || location.password) {
    location.replace(location.origin + location.pathname + location.search + location.hash);
    return;
  }

  var views = window.CCViews;
  delete window.CCViews;
  var ctx = {
    esc, ageOf, gaugeColor, getJSON, postJSON, wireBtn, whenFirstShown,
    nativePick, revealNativeControls, notifyDesktop, recoverSocketAfterAuthChange,
    ensureSocket, appendLine, bindTerminal, unbindTerminalEl,
    invalidateSubscription, resubscribeSubscription,
    get socket() { return socket; },
    dashBoundPort: null,
    activateNav, setDepth, refreshArmed, refreshSafetyState, renderGatePanel,
    renderIdentifyPanel, connectionText, connectMessage
  };

  ctx.remoteAccess = function () {
    // Report listening scope separately from a suggested network address. A local desktop listener
    // cannot be reached from another device, and a network bind alone does not prove connectivity.
    var remote = document.getElementById("set-remote");
    var remoteScope = document.getElementById("set-remote-scope");
    var remoteNote = document.getElementById("set-remote-source");
    function loadRemote() {
      if (!remote) return;
      getJSON("/api/remote-access").then(function (r) {
        var url, addressLabel;
        if (r.local_only === true) {
          url = location.origin + "/reform";
          addressLabel = "Local URL";
          if (remoteScope) remoteScope.textContent = "this computer only";
          if (remoteNote) remoteNote.textContent = "This desktop server is available on this computer only. A network server must be started separately to use another device.";
        } else if (r.local_only === false) {
          url = (r.lan_ip && r.port) ? (location.protocol + "//" + r.lan_ip + ":" + r.port + "/reform") : "unavailable";
          addressLabel = "Suggested address";
          if (remoteScope) remoteScope.textContent = "network listening enabled";
          if (remoteNote) remoteNote.textContent = "Availability from another device depends on the server interface and firewall. This address has not been tested for connectivity.";
        } else {
          url = "server listening mode unavailable";
          addressLabel = "Address";
          if (remoteScope) remoteScope.textContent = "mode unavailable";
          if (remoteNote) remoteNote.textContent = "The server did not report its listening mode. Network access has not been verified.";
        }
        var pw;
        if (r.source === "saved") pw = "(the password you set below)";
        else if (r.source === "env") pw = "(set via the CC_WEB_PASS environment variable)";
        else if (r.revealed) pw = r.password;
        else if (typeof r.message === "string" && r.message) pw = r.message;
        else pw = "(one-time — shown only on the host PC's console; set your own below)";
        remote.innerHTML =
          esc(addressLabel) + "&nbsp;<b>" + esc(url) + "</b><br>" +
          "user&nbsp;&nbsp;&nbsp;&nbsp;" + esc(r.username || "admin") + "<br>" +
          "password&nbsp;" + esc(pw);
        var chip = document.getElementById("pw-source-chip");
        if (chip) {
          var label = { saved: "saved on this PC", env: "from CC_WEB_PASS", generated: "one-time" }[r.source] || r.source;
          chip.textContent = label;
          chip.className = "chip" + (r.source === "saved" ? " on" : "");
        }
        var uf = document.getElementById("pw-user");
        if (uf && !uf.value) uf.value = r.username || "admin";
      }).catch(function () {
        remote.textContent = "remote-access info unavailable";
        if (remoteScope) remoteScope.textContent = "mode unavailable";
        if (remoteNote) remoteNote.textContent = "Could not read the current server mode.";
      });
    }
    return loadRemote;
  };

  var initSettings = views["settings"](ctx);
  var settingsWriteFeedback = ctx.settingsWriteFeedback;

  // ── first-run notice ──────────────────────────────────────────────
  // The authorized-use notice is due once per profile and must be accepted before the workspace
  // is used. The server renders it open, with its text, so there is no request here that could
  // fail and leave the workspace usable without it. While it is open, Tab stays inside it, no key
  // dismisses it, and the page behind it is hidden from assistive technology. The overlay itself
  // blocks the pointer.
  (function firstRunNotice() {
    var overlay = document.getElementById("first-run");
    if (!overlay || overlay.hidden) return;
    var text = document.getElementById("first-run-text");
    var accept = document.getElementById("first-run-accept");
    var status = document.getElementById("first-run-status");
    var app = document.getElementById("app");

    function keepFocusInside(e) {
      if (e.key !== "Tab") return;
      e.preventDefault();
      var stops = [text, accept];
      var at = stops.indexOf(document.activeElement);
      stops[(at + (e.shiftKey ? stops.length - 1 : 1) + stops.length) % stops.length].focus();
    }
    function close() {
      overlay.hidden = true;
      if (app) app.removeAttribute("aria-hidden");
      document.removeEventListener("keydown", keepFocusInside, true);
      var target = document.getElementById("rail").hidden
        ? document.getElementById("rail-menu") : document.querySelector("#rail .navitem.on");
      if (target) target.focus();
    }
    accept.addEventListener("click", function () {
      accept.disabled = true;
      status.textContent = "";
      postJSON("/api/first-run", {}).then(function (r) {
        if (r.run_only || r.problem) settingsWriteFeedback(r, "Acceptance saved.");
        close();
      }).catch(function () {
        status.textContent = "Could not save your acceptance. Check that the app is still running, then press Accept again.";
      }).then(function () { accept.disabled = false; });
    });
    document.addEventListener("keydown", keepFocusInside, true);
    text.focus();
  })();   // firstRunNotice

  // ── mockup navigation ─────────────────────────────────────────────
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
    if (g) g.setAttribute("aria-hidden", "true");   // decorative glyph — the label carries the name
  });

  // The Firmware workspace uses a full-height flex/grid layout that must activate only while the FW
  // sub-tab is showing. The desktop app renders in QtWebEngine (Qt 5.15 → Chromium 87), which has no
  // :has() support, so we drive it from a class toggled here instead of a CSS :has() selector — that
  // keeps "flash transcript stays visible" working on the shipped GUI, not just a modern browser.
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
    updateFwMode();   // the newly-shown view may (or may not) have the FW sub-tab active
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
    // Activate button b within THIS bar: move selection + roving tabindex, switch its panel, and fire the same
    // visibility/crumb/poll notifications the click path always has. Selection follows focus, like the rail.
    function activateSub(b, focusIt) {
      var scope = bar.parentElement;
      subButtons.forEach(function (x) {
        var on = x === b;
        x.classList.toggle("on", on);
        x.setAttribute("aria-selected", on ? "true" : "false");
        x.setAttribute("tabindex", on ? "0" : "-1");
      });
      scope.querySelectorAll(":scope > .sub").forEach(function (s) { s.classList.toggle("on", s.dataset.sub === b.dataset.sub); });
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
    // A tab hidden by Simple mode is not a keyboard target. Simple mode is #app.pro-hidden (set by the depth
    // toggle), which CSS uses to hide .pro-tab buttons — checked at EVENT time so a Simple/Pro switch after
    // setup is honored without re-wiring.
    function subVisible(btn) {
      if (!btn.classList.contains("pro-tab")) return true;
      var app = document.getElementById("app");
      return !(app && app.classList && app.classList.contains("pro-hidden"));
    }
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
    // Arrow/Home/End move selection + focus within THIS bar only, skipping tabs hidden by Simple mode (a roving
    // tablist, matching the primary rail: WCAG 2.1.1 keyboard + 4.1.2 name/role/value). Enter/Space are left to
    // the native button click, so a keyboard activation never fires twice.
    bar.addEventListener("keydown", function (e) {
      var cur = document.activeElement && document.activeElement.closest ? document.activeElement.closest("button") : null;
      var idx = subButtons.indexOf(cur);
      if (idx < 0) return;   // focus is not on one of this bar's tabs (e.g. a different bar) — ignore
      var next;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") next = stepTo(idx, 1);
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") next = stepTo(idx, -1);
      else if (e.key === "Home") next = edgeVisible(1);
      else if (e.key === "End") next = edgeVisible(-1);
      else return;   // Enter/Space and everything else: the native button behavior stands
      e.preventDefault();
      if (next >= 0 && next !== idx) activateSub(subButtons[next], true);
    });
  });

  updateFwMode();   // reflect whatever sub-tab the page loaded with (e.g. a #view deep-link)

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
    // Simple mode hides .pro-tab buttons (CSS); if a pro-tab was the active one its pane is now hidden
    // with nothing shown, so fall back to the first non-pro tab in each affected subtab bar.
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

  // The depth is stored with the other settings, so the workspace opens the way it was left, and
  // Ctrl+M switches it from the keyboard. storedDepth is what the server holds: a click on the
  // active button, or showing a stored value, saves nothing.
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
  });   // Ctrl+M

  // topbar gear ⚙ → open SETTINGS (reuse the rail handler by clicking its navitem).
  var gearBtn = document.querySelector('.topbar .icon-btn[title="Settings"]');
  if (gearBtn) gearBtn.addEventListener("click", function () {
    var s = document.querySelector('.navitem[data-view="settings"]');
    if (s) s.click();
  });

  // F2 armed-state: the SAFE lamps show the server's whole answer (/api/safety-state) and the
  // transmit-consents of this page (Broadcast or Macro "authorized use"). They read ARMED for a
  // consent ticked, a routing rule that can send a dangerous command on its own, a board that said
  // it is armed or an attack the app saw start and not stop. They read SAFE only when the server
  // answered that nothing is armed and that it is sure, and NOT SURE otherwise: before its first
  // answer too, and after a read that failed. The lamp mirrors state. It is not a control.
  var safetyState = { gates: [] };   // no answer yet
  var NOT_ANSWERED = "The app has not answered whether anything is armed.";
  var LAMP_TEXT = { safe: "SAFE", armed: "ARMED", unsure: "NOT SURE" };
  function setArmed(reading, why) {
    ["lamp-top", "armlamp-sel", "armlamp-op"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.classList.toggle("armed", reading === "armed");
      el.classList.toggle("unsure", reading === "unsure");
      el.title = why;
      var t = el.querySelector(".lt");
      if (t) t.textContent = LAMP_TEXT[reading];
    });
  }
  function refreshArmed() {
    var bc = document.getElementById("bc-consent");
    var mc = document.getElementById("macro-consent");
    var rules = safetyState.armed_rules || [];
    var armed = [];
    if (rules.length) armed.push("A routing rule can send a dangerous command on its own: " + rules.join(", "));
    if ((bc && bc.checked) || (mc && mc.checked)) armed.push("Authorized use is ticked for broadcasts or macros.");
    (safetyState.armed_boards || []).forEach(function (b) {
      if (b.state === "armed") armed.push(b.port + " said it is armed.");
    });
    (safetyState.still_running || []).forEach(function (r) {
      armed.push("The app saw " + r.what.join(" and ") + " start on " + r.port + " and has not seen " +
        (r.what.length === 1 ? "it" : "them") + " stop.");
    });
    var unsure = (safetyState.not_known || []).map(function (n) { return n.words; });
    if (armed.length) setArmed("armed", armed.concat(unsure).join(" "));
    else if (safetyState.armed === false && safetyState.sure === true) setArmed("safe", "");
    else setArmed("unsure", (unsure.length ? unsure : [NOT_ANSWERED]).join(" "));
  }
  ["bc-consent", "macro-consent"].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.addEventListener("change", refreshArmed);
  });

  // `safetyState.gates` lists the boards waiting at a Dead Man's Switch prompt. A line typed at
  // that prompt can count as a wrong password and the firmware wipes the board after too many,
  // so the server refuses every write to such a port except the unlock below. A board that asks
  // for its password to confirm an erase (`erase_asked`) gets nothing at all: the password would
  // erase it. The panel then shows no password field, only how to get the prompt back.
  var safetyRequest = 0;
  var gatePanel = document.getElementById("gate-panel");
  var gateShown = "";   // the board and the state the panel last showed
  function gateFor(port) {
    return safetyState.gates.filter(function (g) { return g.port === port; })[0] || null;
  }
  function renderGatePanel() {
    if (!gatePanel) return;
    var gate = ctx.selectedPort ? gateFor(ctx.selectedPort) : null;
    gatePanel.hidden = !gate;
    var asked = !!gate && gate.erase_asked === true;
    // What an earlier unlock came to is said about one board in one state.
    var showing = gate ? ctx.selectedPort + (asked ? " asking" : " waiting") : "";
    if (showing !== gateShown) document.getElementById("gate-status").textContent = "";
    gateShown = showing;
    if (!gate) return;
    document.getElementById("gate-title-text").textContent = gate.relay ?
      "This node's port printed a Dead Man's Switch gate line." : asked ?
      "This board is asking for its password to confirm an erase." :
      "This board is waiting at its Dead Man's Switch prompt.";
    document.getElementById("gate-lead").textContent = gate.relay ?
      gate.why + " The port printed:" : asked ?
      "The password would erase it now, so nothing is sent to it. The board printed:" :
      "Nothing is sent to it until it is unlocked. The board printed:";
    document.getElementById("gate-entry").hidden = asked;
    document.getElementById("gate-erase").hidden = !asked;
    if (asked) document.getElementById("gate-password").value = "";
    document.getElementById("gate-prompt").textContent =
      [gate.prompt, gate.notice].filter(Boolean).join("\n") || "(the board printed no prompt text)";
    document.getElementById("gate-attempts").textContent = Number.isSafeInteger(gate.attempts_left) ?
      (gate.relay ? "The port printed " : "The firmware reports ") + gate.attempts_left +
      (gate.attempts_left === 1 ? " attempt" : " attempts") + " left." : "";
  }
  // An unlock whose write broke may have reached the gate and counted. The server says so for the
  // port until the board answers an unlock of it, and the gate panel goes with the connection, so
  // the words are shown here, whichever board is selected, with the port's connection as the
  // device list last read it.
  var unlockNotKnown = document.getElementById("unlock-not-known");
  function unlocksNotKnown() {
    return safetyState.unlocks_not_known || [];
  }
  // Whether *list* is of the server's shape: a list of entries each with a text port and words.
  function isUnlocksNotKnown(list) {
    return Array.isArray(list) && list.every(function (n) {
      return !!n && typeof n.port === "string" && typeof n.words === "string";
    });
  }
  function renderUnlocksNotKnown() {
    if (!unlockNotKnown) return;
    var said = unlocksNotKnown();
    unlockNotKnown.hidden = !said.length;
    unlockNotKnown.textContent = said.map(function (n) {
      var dev = ctx.lastDevices.filter(function (d) { return d.port === n.port; })[0];
      return n.port + " · " + (dev ? connectionText(dev) : "Not in the device list at last read") +
        "\n" + n.words;
    }).join("\n\n");
  }
  function refreshSafetyState() {
    var request = ++safetyRequest;
    return getJSON("/api/safety-state").catch(function () { return null; }).then(function (state) {
      if (request !== safetyRequest) return;
      // No answer, or one not of the server's shape, keeps the boards at their prompt and what an
      // unlock may have come to, and leaves the lamp NOT SURE. The next device poll asks again.
      // What an unlock may have come to is kept on its own: no board answered an unlock here.
      var kept = safetyState.unlocks_not_known;
      safetyState = state && Array.isArray(state.gates) ? state : { gates: safetyState.gates };
      safetyState.unlocks_not_known = state && isUnlocksNotKnown(state.unlocks_not_known) ?
        state.unlocks_not_known : kept;
      renderGatePanel();
      renderUnlocksNotKnown();
      refreshArmed();
    });
  }
  if (gatePanel) gatePanel.addEventListener("submit", function (e) {
    e.preventDefault();
    var field = document.getElementById("gate-password");
    var status = document.getElementById("gate-status");
    var port = ctx.selectedPort, password = field.value;
    field.value = "";
    if (!port || !password) { status.textContent = "Type the board's password first."; return; }
    status.textContent = "Sending the unlock to " + port + "…";
    ctx.postForAnswer("/api/device/gate-unlock", { port: port, password: password }).then(function (res) {
      var answer = res.data || {};
      var unlocked = res.ok && answer.unlocked === true;
      var outcome = !res.ok ? answer.error || "The unlock could not be sent." :
        unlocked ? "" :
        answer.status === "refused" ? "The board refused that password." :
        answer.status === "erase-asked" ? "The board took that line for a request to erase. Nothing more is sent to it." :
        answer.status === "not-sure" && answer.gate && answer.gate.erase_asked ?
          "The port printed an erase question. The password could erase the board behind the node. The app keeps the guard and sends no more unlocks. Check the board itself; disconnect and connect the node only after the board is safe. A returned guard is kept only while this app runs and the node returns on the same port name. After an app restart or on another port, check the board itself before sending." :
        answer.status === "not-sure" ?
          "The port printed an answer, but a nearby device could have written it. The app keeps the guard. Check the board itself; if it shows it is unlocked, disconnect the node and connect it again. A returned guard is kept only while this app runs and the node returns on the same port name. After an app restart or on another port, check the board itself before sending." :
        "The board did not answer. It may still be waiting at its prompt.";
      if (unlocked) ctx.setDevMsg("unlocked " + port + ". Press Identify to find out what it runs.");
      // The outcome is written now, and again once the panel took the board's new state, which
      // clears it. After an unlock the device list is read again at once, for the connection
      // line and the Identify button. Identify stays hidden while a gate is listed, so the gate
      // goes first.
      status.textContent = outcome;
      return refreshSafetyState().then(function () {
        // Words that the unlock may have counted are shown outside the panel once the server's
        // state holds them. They stay here only while it could not be read.
        var shown = unlocksNotKnown().some(function (n) { return n.port === port; });
        status.textContent = answer.status === "unknown" && shown ? "" : outcome;
        if (unlocked) ctx.refreshDevices();
      });
    }).catch(function () { status.textContent = "The unlock request failed. Nothing is known about what the board received."; });
  });

  // An open port is unknown until a probe proves what is on it. The app sends nothing to an
  // unknown board on its own (routing rules wait), and it does not probe on connect unless the
  // person turned that on in Settings: the probe types into the board, and a board that printed
  // its Dead Man's Switch prompt before the port opened looks exactly like an idle one.
  function connectionText(dev) {
    if (!dev.connected) return "Disconnected at last read";
    var text = dev.port_state === "gated" ? "Connected. Waiting at its Dead Man's Switch prompt." :
      dev.port_state === "unknown" ? "Connected. Not identified yet." : "Connected at last read";
    var probe = dev.health === "alive" ? "responded" : dev.health === "no-reply" ? "no reply" :
      dev.health === "no-cli" ? "no CLI" : "";
    return probe ? text + " · Last probe: " + probe : text;
  }
  // What a connect did. `reply.probe` is there only when the connect itself asked the board what
  // it runs (the Settings switch), with how many commands that wrote. A board that is still not
  // identified, or that turns out to be at its gate, may have been written to all the same, so
  // "nothing was sent" is said only when nothing was.
  function connectMessage(port, reply) {
    var probe = reply && reply.probe;
    var asked = !!(probe && probe.sent > 0);
    // A probe that failed part way leaves what it wrote unknown. Then nothing is claimed.
    var unknown = !!(probe && typeof probe.sent !== "number");
    var notKnown = " Whether connecting sent it a command is not known.";
    if (reply && reply.gate) {
      if (unknown) return "connected " + port + ". It is waiting at its Dead Man's Switch prompt." + notKnown;
      return "connected " + port + (asked ?
        ". It answered from its Dead Man's Switch prompt when it was asked what it runs. That command may have counted as a failed attempt." :
        ". It is waiting at its Dead Man's Switch prompt, so nothing was sent to it.");
    }
    if (reply && reply.identified) return "connected " + port + ". Identified as " + reply.firmware + ".";
    if (unknown) return "connected " + port + ". It is not identified." + notKnown;
    if (!asked) return "connected " + port + ". Not identified yet. Connecting sent it nothing.";
    if (probe.stale) {
      return "connected " + port + ". It was asked what it runs, and the answer was dropped because the connection or the firmware choice changed meanwhile. It is not identified.";
    }
    return "connected " + port + (probe.alive ?
      ". It was asked what it runs and its answer did not say. It is not identified." :
      ". It was asked what it runs and did not answer. It is not identified.");
  }
  var identifyPanel = document.getElementById("identify-panel");
  var identifyButton = /** @type {HTMLButtonElement} */ (document.getElementById("identify-run"));
  var identifyShown = "";
  function renderIdentifyPanel(dev) {
    if (!identifyPanel) return;
    var show = !!(dev && dev.connected && dev.port_state === "unknown" && !gateFor(dev.port));
    identifyPanel.hidden = !show;
    var port = show ? dev.port : "";
    if (port !== identifyShown) document.getElementById("identify-status").textContent = "";
    identifyShown = port;
  }
  if (identifyButton) identifyButton.addEventListener("click", function () {
    var port = ctx.selectedPort;
    var status = document.getElementById("identify-status");
    if (!port || identifyButton.disabled) return;
    identifyButton.disabled = true;
    status.textContent = "Asking " + port + " what it runs…";
    ctx.postForAnswer("/api/device/identify", { port: port }).then(function (res) {
      var answer = res.data || {};
      if (res.status === 409 && answer.gated) {
        // The board is at its prompt. The unlock panel takes over, with what the server said.
        status.textContent = "";
        ctx.setDevMsg(answer.error || port + " is waiting at its Dead Man's Switch prompt.", true);
        return refreshSafetyState().then(ctx.refreshDevices);
      }
      if (!res.ok) { status.textContent = answer.error || "The board could not be asked."; return; }
      if (answer.identified) ctx.setDevMsg("identified " + port + " as " + answer.firmware);
      else {
        status.textContent = answer.note || (answer.alive ?
          "The board answered, but not with anything that says what it runs. It is still not identified." :
          "The board did not answer. One command was sent and nothing more.");
      }
      return ctx.refreshDevices();
    }).catch(function () {
      status.textContent = "The request failed. Nothing is known about what the board received.";
    }).then(function () { identifyButton.disabled = false; });
  });

  // Only the desktop shell can return an absolute path from a file dialog.
  // Qt publishes the bridge asynchronously and signals ccbridge-ready.
  // Check at the time of use so an early call can still fall back to the
  // manual path field. In a browser that field is the only option.
  function hasNativeBridge() {
    return !!(window.ccbridge && typeof window.ccbridge.pick === "function");
  }
  function nativePick(kind, cb) {
    if (!hasNativeBridge()) return false;
    window.ccbridge.pick(kind, function (path) { if (path) cb(path); });
    return true;
  }
  // The bridge may arrive after the controls are built.
  function revealNativeControls() {
    if (!hasNativeBridge()) return;
    document.querySelectorAll("[data-native-only]").forEach(function (el) { el.hidden = false; });
  }
  window.addEventListener("ccbridge-ready", revealNativeControls);

  // Long operations can finish while the window is in the background.
  // The desktop shell has a tray. In a browser, permission determines
  // whether a notification can appear. A failure here must never change
  // the result of the operation.
  var _notifyAsked = false;
  function notifyDesktop(title, body) {
    try {
      if (window.ccbridge && typeof window.ccbridge.notify === "function") {
        window.ccbridge.notify(String(title || "Cyber Controller"), String(body || ""));
        return;
      }
      if (typeof Notification === "undefined") return;
      if (Notification.permission === "granted") {
        new Notification(title || "Cyber Controller", { body: body || "" });
      } else if (Notification.permission === "default" && !_notifyAsked) {
        _notifyAsked = true;   // ask once; if granted, later events notify
        Notification.requestPermission().then(function (p) {
          if (p === "granted") new Notification(title || "Cyber Controller", { body: body || "" });
        }).catch(function () {});
      }
    } catch (e) { /* A failed notice must not interrupt the caller. */ }
  }
  window.__ccNotify = notifyDesktop;   // shared by panels that finish work in the background

  // Pop out uses the hash to reopen the current view. The new window
  // shares this origin's session cookie, so it needs no second login.
  var popBtn = document.querySelector('.topbar .icon-btn[title="Pop out (detach)"]');
  if (popBtn) popBtn.addEventListener("click", function () {
    var on = document.querySelector('.rail .navitem.on');
    var v = on ? on.dataset.view : "device";
    window.open(location.pathname + "#" + v, "cc_" + v, "width=1200,height=820");
  });

  // Deep-link on load: if the URL carries #<view>, open that surface (used by Pop out).
  (function () {
    var h = (location.hash || "").replace(/^#/, "");
    if (h && crumbNames[h]) {
      var it = document.querySelector('.rail .navitem[data-view="' + h + '"]');
      if (it) it.click();
    }
  })();

  // Escape values only when building markup for innerHTML.
  // textContent already treats input as literal text and would
  // show the escape sequences to the reader.
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c];
    });
  }
  function ageOf(iso) {
    if (!iso) return "—";
    var t = Date.parse(iso);
    if (isNaN(t)) return "—";
    var s = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (s < 2) return "now";
    if (s < 60) return s + "s";
    if (s < 3600) return Math.round(s / 60) + "m";
    return Math.round(s / 3600) + "h";
  }
  function gaugeColor(v, invert) {
    if (v == null) return "var(--dim)";
    // A high reading means high load for CPU, RAM and disk.
    // For a battery, the warning belongs at the low end.
    var bad = invert ? 100 - v : v;
    if (bad < 60) return "var(--green)";
    if (bad < 85) return "var(--yellow)";
    return "var(--red)";
  }
  function getJSON(url) {
    return fetch(url, { headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }, credentials: "same-origin" })
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); });
  }
  function postJSON(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    }).then(function (r) {
      return r.json().then(function (data) { return r.ok ? data : Promise.reject(data.error || r.status); });
    });
  }

  // Run fn the first time el carries the "on" class, which is how a view or sub-tab becomes visible.
  // Reads that start a process or reach the network on the host wait for this instead of running
  // when the page loads.
  function whenFirstShown(el, fn) {
    var observer = new MutationObserver(check);
    function check() {
      if (!el.classList.contains("on")) return;
      observer.disconnect();
      fn();
    }
    observer.observe(el, { attributes: true, attributeFilter: ["class"] });
    check();
  }

  function wireBtn(id, fn) {
    var b = document.getElementById(id);
    if (b) b.addEventListener("click", fn);
  }

  views["device-dash"](ctx);

  views["hunt"](ctx);

  views["hunt-ble"](ctx);

  // ── live serial (Socket.IO), shared by every terminal sink ─────────
  // Dashboard and Operate can both display the same port. Share one
  // socket and deliver each serial_output event to every terminal
  // registered for that port, keeping other devices' output separate.
  var socket = null;
  var serialSinks = {};   // port -> [DOM elements]
  var subscribedPorts = {};
  // A password change revokes the old cookie and disconnects its socket.
  // Socket.IO won't retry a server disconnect. Only the tab that saved
  // or cleared the password has a response with the new cookie, so only
  // that tab may reconnect once. A tab with a revoked cookie must stay
  // disconnected.
  var reconnectAfterAuthChange = false;

  var FOLLOW_EPS = 4;   // allow fractional pixels at the bottom
  var NO_ECHO = NaN;   // no pending scroll event can match this coordinate

  // Hidden terminal panes still receive output and trim to 300 lines.
  // Keep the reader's place across that gap by tracking a line node.
  // Its pixel offset can change while the pane is hidden. Someone at
  // the bottom should keep following output when the pane reappears.
  // Check for user scrolling before each append, ignoring echoes of
  // our own writes. Panes survive disconnects in built{}, so install
  // the listeners and observer just once per pane.
  function ensurePaneController(el) {
    if (el._ccPane) return el._ccPane;
    var s = { follow: true, anchorNode: null, anchorTop: 0, anchorEvicted: false,
              expected: NO_ECHO, laidOut: el.clientHeight > 0 };
    el._ccPane = s;
    el.style.overflowAnchor = "none";   // avoid compensating twice for a trim
    // Only readers looking back can lose their place to the line limit.
    // Tell them once when their line drops out. Keep the notice above
    // the output and out of the tab order. Following the tail or starting
    // a new session clears it.
    s.notice = null; s.evictShown = false;
    if (el.parentNode) {
      s.notice = document.createElement("div");
      s.notice.className = "term-notice";
      s.notice.setAttribute("role", "status");
      s.notice.setAttribute("aria-live", "polite");
      // Screen readers need the live region to exist before its text changes.
      // Leave it mounted and empty until a line is lost. The :empty rule
      // gives it zero height, so it takes no space and needs no visibility
      // toggle that could trigger a second announcement.
      el.parentNode.insertBefore(s.notice, el);
    }
    s.showEvicted = function () {
      if (s.evictShown || !s.notice) return;
      s.evictShown = true;
      s.notice.textContent = "Older output was removed while you were scrolled up.";   // update the existing live region once
    };
    s.clearEvicted = function () {
      if (!s.evictShown || !s.notice) return;
      s.evictShown = false;
      s.notice.textContent = "";
    };
    // Read the position back because the browser may clamp it.
    // A later event at that same position is our own scroll echo.
    s.write = function (fn) { fn(); s.expected = el.scrollTop; };
    function paneTop() { return el.getBoundingClientRect().top; }
    function offsetOf(n) { return n.getBoundingClientRect().top - paneTop(); }
    s.snapTail = function () { el.scrollTop = el.scrollHeight; };
    s.repinAnchor = function () { el.scrollTop += offsetOf(s.anchorNode) - s.anchorTop; };
    // Pin the line itself after a trim or when the pane reappears.
    // Adding up the removed lines' heights can lose fractional pixels.
    s.apply = function (onShow) {
      if (s.follow) { s.snapTail(); }
      else if (s.anchorNode && s.anchorNode.isConnected) { s.repinAnchor(); }
      else if (onShow) { el.scrollTop = 0; s.anchorEvicted = true; s.showEvicted(); }
    };
    s.captureAnchor = function () {
      var kids = el.childNodes, top = paneTop();
      for (var i = 0; i < kids.length; i++) {
        if (kids[i].nodeType === 1 && kids[i].getBoundingClientRect().bottom - top > 0) {
          s.anchorNode = kids[i]; s.anchorTop = kids[i].getBoundingClientRect().top - top;
          s.anchorEvicted = false; return;
        }
      }
      s.anchorNode = null;
    };
    // The browser can repeat our last scroll position on show or send
    // a delayed event for a scroll we made. Any other position reflects
    // a reader move, regardless of the input device.
    s.reconcile = function () {
      if (el.clientHeight <= 0) return;
      // Reaching the bottom resumes following even when the stream is quiet.
      // There may be no further scroll event to signal the change.
      if (el.scrollHeight - el.clientHeight - el.scrollTop <= FOLLOW_EPS) { s.follow = true; s.anchorNode = null; s.expected = NO_ECHO; s.clearEvicted(); return; }   // retire the old coordinate so a later return here is not misread as an echo
      if (Math.abs(el.scrollTop - s.expected) < 1) return;   // our own scroll left the reader in history
      s.follow = false; s.captureAnchor(); s.expected = NO_ECHO;   // a move away and back counts as two reader moves
    };
    el.addEventListener("scroll", s.reconcile);
    var ro = null;
    if (window.ResizeObserver) {
      ro = new ResizeObserver(function () {
        var now = el.clientHeight > 0;
        if (now && !s.laidOut) {   // the browser may have restored a stale position
          s.write(function () { s.apply(true); });   // a missing anchor puts the reader at the top
        }
        s.laidOut = now;
      });
      ro.observe(el);
    }
    s.dispose = function () { el.removeEventListener("scroll", s.reconcile); if (ro) ro.disconnect(); if (s.notice && s.notice.parentNode) s.notice.parentNode.removeChild(s.notice); el._ccPane = null; };
    return s;
  }

  function appendLine(el, cls, text) {
    if (!el) return;
    var s = ensurePaneController(el);
    // Clearing the pane detaches the old anchor. Start the next session
    // at the tail even if the reader was browsing earlier output.
    if (el.childNodes.length === 0) { s.follow = true; s.anchorNode = null; s.anchorEvicted = false; s.expected = NO_ECHO; s.clearEvicted(); }
    var laidOut = el.clientHeight > 0;
    if (!laidOut) {
      s.laidOut = false;   // output arriving while hidden: track the hidden state here too, not only via the observer
    } else if (!s.laidOut) {
      // The first line after a pane reappears can beat ResizeObserver.
      // The browser's restored position may point at a different line.
      // Use the saved anchor or tail before accepting any new scroll.
      s.laidOut = true;
      s.write(function () { s.apply(true); });
    } else {
      // A scroll and a new line can land in the same frame. Read the current
      // position first so following the tail won't undo a reader's move.
      s.reconcile();
    }
    var div = document.createElement("div");
    div.className = cls;
    div.textContent = text;
    el.appendChild(div);
    while (el.childNodes.length > 300) {
      var first = el.firstChild;
      if (first === s.anchorNode) { s.anchorNode = null; s.anchorEvicted = true; s.showEvicted(); }   // history reader's own line aged out
      el.removeChild(first);
    }
    // Hidden panes have no useful layout. Wait until they reappear before
    // pinning the reader's line or following the tail.
    if (laidOut) s.write(function () { s.apply(false); });
  }
  function ensureSocket() {
    if (socket || !window.io) return socket;
    // Keep Socket.IO on long polling. Flask-SocketIO runs in threading mode
    // under Werkzeug, and the frozen build omits simple-websocket. An upgrade
    // can appear to succeed at the handshake and then drop the connection,
    // silencing flash_progress, crack_log and serial_output. Polling handles
    // the event rate without depending on WebSocket support.
    socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });
    socket.on("serial_output", function (msg) {
      if (!msg || !msg.port) return;
      (serialSinks[msg.port] || []).forEach(function (el) { appendLine(el, "rx", msg.line); });
    });
    socket.on("serial_notice", function (msg) {
      if (!msg || !msg.port) return;
      (serialSinks[msg.port] || []).forEach(function (el) { appendLine(el, "wa", msg.message); });
    });
    socket.on("connect", function () {
      // Serial subscriptions belong to a socket session. After a reconnect
      // the server needs a fresh subscribe_serial for every port still on
      // screen before it can forward output again.
      subscribedPorts = {};
      Object.keys(serialSinks).forEach(function (p) {
        if (serialSinks[p] && serialSinks[p].length) subscribePort(p);
      });
    });
    socket.on("disconnect", function (reason) {
      // The server can revoke this socket when the password changes even
      // though this tab already has a fresh HTTP cookie. Socket.IO leaves
      // a server disconnect closed until the client asks to reconnect.
      // Wait for our own save or clear response before making that request
      // so the polling handshake carries the new cookie. Consume the flag
      // once. Leave transport failures to Socket.IO's normal reconnection
      // handling.
      if (reason === "io server disconnect" && reconnectAfterAuthChange) {
        reconnectAfterAuthChange = false;
        if (socket) socket.connect();   // the "connect" handler above then re-subscribes every open sink
      }
    });
    return socket;
  }
  function recoverSocketAfterAuthChange() {
    // The password response and forced disconnect can arrive in either
    // order. The response supplies the new cookie. If the socket is still
    // up, wait for the disconnect. Otherwise use the new cookie now.
    // Either order allows just one reconnect attempt.
    if (!socket) return;                   // nothing was streaming; a later ensureSocket() connects fresh
    if (socket.connected) {
      reconnectAfterAuthChange = true;     // wait for the server disconnect
    } else {
      reconnectAfterAuthChange = false;
      socket.connect();                    // the new cookie is ready
    }
  }
  function subscribePort(port) {
    if (!port) return;
    ensureSocket();
    if (!subscribedPorts[port] && socket) {
      subscribedPorts[port] = true;
      socket.emit("subscribe_serial", { port: port, csrf: window.CSRF_TOKEN || "" });
    }
  }
  function bindTerminal(port, el, resetLine) {
    if (!port || !el) return;
    serialSinks[port] = serialSinks[port] || [];
    if (serialSinks[port].indexOf(el) === -1) {
      serialSinks[port].push(el);
      if (resetLine) { el.innerHTML = ""; appendLine(el, "p", resetLine); }
    }
    subscribePort(port);
  }
  function unbindTerminalEl(el) {
    // Dashboard and Operate reuse terminal elements. Remove the element
    // from every port before binding it again, or output from the last
    // device could appear under the new device's name.
    if (!el) return;
    Object.keys(serialSinks).forEach(function (p) {
      var i = serialSinks[p].indexOf(el);
      if (i !== -1) serialSinks[p].splice(i, 1);
    });
  }
  // A serial subscription belongs to one device connection. Reusing
  // the same port creates a new connection with no callback, even if
  // the socket stayed up. Forget the subscription and dashboard binding
  // on disconnect. When the device comes back, every terminal still
  // watching that port needs a fresh subscription.
  function invalidateSubscription(port) {
    delete subscribedPorts[port];
    if (ctx.dashBoundPort === port) ctx.dashBoundPort = null;
  }
  function resubscribeSubscription(port) {
    delete subscribedPorts[port];
    if (serialSinks[port] && serialSinks[port].length) subscribePort(port);
  }

  views["operate-console"](ctx);

  views["device-fw"](ctx);

  // Each browser remembers its own expanded cards across reloads.
  // Private windows can deny storage access. In that case keep the
  // template's collapsed default.
  (function persistCollapsibles() {
    document.querySelectorAll("details.collapsible[id]").forEach(function (d) {
      var key = "cc.collapse." + d.id;
      try {
        var saved = localStorage.getItem(key);
        if (saved === "1") d.open = true;
        else if (saved === "0") d.open = false;
      } catch (e) { /* storage unavailable */ }
      d.addEventListener("toggle", function () {
        try { localStorage.setItem(key, d.open ? "1" : "0"); } catch (e) { /* ignore */ }
      });
    });
  })();

  views["terminal"](ctx);

  initSettings();

  views["operate-macros"](ctx);

  // A rule armed, disarmed or removed in any tab moves the SAFE lamp here at once.
  (function () {
    var s = ensureSocket();
    if (s) s.on("safety_changed", refreshSafetyState);
  })();

  views["operate-broadcast"](ctx);

  views["xcomm-stream"](ctx);

  views["xcomm-rules"](ctx);

  views["device-sw"](ctx);

  views["hunt-tail"](ctx);

  var bindCaptures = views["crack"](ctx);

  views["device-flipper"](ctx);

  views["operate-antenna"](ctx);

  views["device-orbic"](ctx);

  bindCaptures();

  views["device-mesh"](ctx);

  // ── MAP ▸ Flock/ALPR: OSINT camera import (user-initiated, awareness-only) ─
  function initFlock() {
    var input = document.getElementById("flock-bbox");
    var btn = document.getElementById("flock-load");
    var msg = document.getElementById("flock-msg");
    var count = document.getElementById("flock-count");
    var attr = document.getElementById("flock-attr");
    var markers = document.getElementById("flock-markers");
    if (!btn || !markers) return;
    var SVGNS = "http://www.w3.org/2000/svg";

    function render(cams, bbox, you) {
      while (markers.firstChild) markers.removeChild(markers.firstChild);
      var s = bbox[0], w = bbox[1], n = bbox[2], e = bbox[3];
      var lonSpan = (e - w) || 1e-6, latSpan = (n - s) || 1e-6;
      var toXY = function (lat, lon) { return [((lon - w) / lonSpan) * 1000, (1 - (lat - s) / latSpan) * 380]; };
      cams.forEach(function (c) {
        var p = toXY(c.lat, c.lon);
        var halo = document.createElementNS(SVGNS, "circle");
        halo.setAttribute("cx", p[0]); halo.setAttribute("cy", p[1]); halo.setAttribute("r", 14);
        halo.setAttribute("fill", "#f85149"); halo.setAttribute("opacity", "0.12");
        var dot = document.createElementNS(SVGNS, "circle");
        dot.setAttribute("cx", p[0]); dot.setAttribute("cy", p[1]); dot.setAttribute("r", 4.5);
        dot.setAttribute("fill", "#f85149");
        if (c.label) { var t = document.createElementNS(SVGNS, "title"); t.textContent = c.label; dot.appendChild(t); }
        markers.appendChild(halo); markers.appendChild(dot);
      });
      if (you) {   // the operator's own position (centered), drawn last so it sits on top
        var yp = toXY(you.lat, you.lon);
        var yr = document.createElementNS(SVGNS, "circle");
        yr.setAttribute("cx", yp[0]); yr.setAttribute("cy", yp[1]); yr.setAttribute("r", 16);
        yr.setAttribute("fill", "var(--acc)"); yr.setAttribute("opacity", "0.18");
        var yd = document.createElementNS(SVGNS, "circle");
        yd.setAttribute("cx", yp[0]); yd.setAttribute("cy", yp[1]); yd.setAttribute("r", 5);
        yd.setAttribute("fill", "var(--acc)"); yd.setAttribute("stroke", "#fff"); yd.setAttribute("stroke-width", "1.5");
        var yt = document.createElementNS(SVGNS, "title"); yt.textContent = "you"; yd.appendChild(yt);
        markers.appendChild(yr); markers.appendChild(yd);
      }
    }
    btn.addEventListener("click", function () {
      var raw = (input.value || "").trim();
      if (raw.split(",").length !== 4) { msg.textContent = "enter S,W,N,E"; msg.style.color = "var(--red)"; return; }
      msg.style.color = "var(--dim)"; msg.textContent = "importing from OpenStreetMap…";
      btn.disabled = true;
      getJSON("/api/flock?bbox=" + encodeURIComponent(raw)).then(function (d) {
        var bbox = raw.split(",").map(Number);
        render(d.cameras || [], bbox);
        if (count) count.textContent = d.count + " ALPR cameras";
        msg.textContent = d.count ? "" : "no ALPR cameras in that area";
        if (attr) attr.textContent = d.attribution || "";
      }).catch(function (err) {
        msg.style.color = "var(--red)";
        msg.textContent = typeof err === "string" ? err : "import failed (offline or rate-limited)";
      }).then(function () { btn.disabled = false; });
    });

    // ── GPS follow ──────────────────────────────────────────────────
    // Center on a connected device's live GPS and load only a small window around the operator.
    // Optimized: fetch a ~4km box only after moving ~800m (hysteresis), keep a tiny cache of recent
    // windows, and EVICT (sleep) any that fall far behind as you move — so memory stays bounded.
    var followBtn = document.getElementById("flock-follow");
    var gpsLabel = document.getElementById("flock-gps");
    var FETCH_HALF = 0.02, VIEW_HALF = 0.009, REFETCH = 0.008, EVICT = 0.05, MAX_CACHE = 8;
    var following = false, pollTimer = null, cache = new Map(), lastFetch = null, curPos = null, fetching = false;
    var keyOf = function (lat, lon) { return lat.toFixed(3) + "," + lon.toFixed(3); };

    function evict(lat, lon) {   // sleep windows the operator has moved away from + cap the cache
      cache.forEach(function (v, k) {
        if (Math.abs(v.lat - lat) > EVICT || Math.abs(v.lon - lon) > EVICT) cache.delete(k);
      });
      while (cache.size > MAX_CACHE) {
        var fk = null, fd = -1;
        cache.forEach(function (v, k) {
          var d = Math.abs(v.lat - lat) + Math.abs(v.lon - lon);
          if (d > fd) { fd = d; fk = k; }
        });
        if (fk) cache.delete(fk); else break;
      }
    }

    function renderFollow() {
      if (!curPos) return;
      var lat = curPos.lat, lon = curPos.lon;
      var view = [lat - VIEW_HALF, lon - VIEW_HALF, lat + VIEW_HALF, lon + VIEW_HALF];
      var seen = {}, cams = [];
      cache.forEach(function (v) {
        v.cams.forEach(function (c) {
          if (c.lat >= view[0] && c.lat <= view[2] && c.lon >= view[1] && c.lon <= view[3]) {
            var k = c.lat.toFixed(6) + "," + c.lon.toFixed(6);
            if (!seen[k]) { seen[k] = 1; cams.push(c); }
          }
        });
      });
      render(cams, view, curPos);
      if (count) count.textContent = cams.length + " ALPR nearby";
      if (attr) attr.textContent = "";
    }

    function fetchAround(lat, lon) {
      if (fetching) return;
      fetching = true;
      var bbox = [lat - FETCH_HALF, lon - FETCH_HALF, lat + FETCH_HALF, lon + FETCH_HALF].join(",");
      getJSON("/api/flock?bbox=" + encodeURIComponent(bbox)).then(function (d) {
        cache.set(keyOf(lat, lon), { lat: lat, lon: lon, cams: d.cameras || [] });
        lastFetch = { lat: lat, lon: lon };
        evict(lat, lon);
        renderFollow();
      }).catch(function () { /* offline/rate-limited: keep showing the cache */ })
        .then(function () { fetching = false; });
    }

    function gpsTick() {
      getJSON("/api/gps").then(function (g) {
        if (!g.has_fix) {
          gpsLabel.textContent = g.stale ? "GPS: fix lost" : "GPS: waiting for a fix…";
          return;
        }
        curPos = { lat: g.lat, lon: g.lon };
        gpsLabel.textContent = "GPS: " + g.lat.toFixed(4) + ", " + g.lon.toFixed(4) + " · " + (g.sats || 0) + " sat";
        var moved = !lastFetch || Math.abs(g.lat - lastFetch.lat) > REFETCH || Math.abs(g.lon - lastFetch.lon) > REFETCH;
        if (moved) fetchAround(g.lat, g.lon); else renderFollow();
      }).catch(function () { gpsLabel.textContent = "GPS: unavailable"; });
    }

    if (followBtn) followBtn.addEventListener("click", function () {
      following = !following;
      followBtn.setAttribute("aria-pressed", String(following));
      followBtn.classList.toggle("acc", following);
      if (following) {
        if (input) input.disabled = true;
        if (btn) btn.disabled = true;
        msg.textContent = "";
        gpsTick();
        pollTimer = setInterval(gpsTick, 4000);
      } else {
        if (pollTimer) clearInterval(pollTimer);
        pollTimer = null; cache.clear(); lastFetch = null; curPos = null;
        if (input) input.disabled = false;
        if (btn) btn.disabled = false;
        gpsLabel.textContent = "GPS: no device";
      }
    });
  }
  initFlock();

  // ── Offline maps overview (lazy country/coastline outline) ────────────────────────────────────
  // A separate MAP sub-tab that draws the bundled Natural Earth country/coastline outline via one fixed
  // same-origin GET, loaded once on first open. It leaves the other MAP sub-tabs and their behaviour
  // untouched and issues no other request.
  (function initMapOutline() {
    var svg = document.getElementById("mapo-svg");
    if (!svg || !window.CCMapOutline) return;
    var retry = document.getElementById("mapo-retry");
    var bboxIn = document.getElementById("mapo-bbox");
    var controls = [document.getElementById("mapo-area"), document.getElementById("mapo-reset"), bboxIn];
    var MAX_OUTLINE = 8 * 1024 * 1024;   // the bundled outline is ~245 KB; cap the body well above it
    var ctl = window.CCMapOutline.create({
      group: document.getElementById("mapo-paths"),
      status: document.getElementById("mapo-msg"),
      width: 1000, height: 380,
      load: function (signal) {
        return window.CCMapOutline.boundedLoad(fetch, "/api/maps/world-outline",
          { "X-CSRF-Token": window.CSRF_TOKEN || "" }, MAX_OUTLINE, signal);
      },
      setBusy: function (on) { svg.setAttribute("aria-busy", on ? "true" : "false"); },
      onState: function (state) {
        if (retry) retry.hidden = !(state === "error" || state === "unavailable");
        controls.forEach(function (el) { if (el) el.disabled = state === "loading"; });
      }
    });
    // Lazy-open on first activation of the offline sub-tab (keeps the default sub-tab paint cheap).
    var bar = document.querySelector('.view[data-view="map"] .subtabs');
    if (bar) bar.addEventListener("click", function (e) {
      var b = e.target.closest("button");
      if (b && b.dataset.sub === "offline") ctl.open();
    });
    wireBtn("mapo-area", function () { ctl.area(window.CCMapOutline.parseBbox(bboxIn.value || "")); });
    wireBtn("mapo-reset", function () { bboxIn.value = ""; ctl.reset(); });
    wireBtn("mapo-retry", function () { ctl.retry(); });
  })();

  // ── MAP ▸ Offline maps ▸ Cached tiles mode ─────────────────────────────────
  // A second mode inside Offline maps that draws raster street tiles you ALREADY have cached, in the
  // accepted web-mercator renderer. It reads the local cache only, after Show — opening the tab or switching
  // mode issues no request, no download and no location read. Provider names come from the renderer's
  // code-defined list (no request on open). Each tile counts as cached only when the loader returns a
  // successfully decoded image; genuine misses are reported apart from HTTP/read/decode/timeout failures, so
  // an all-error view never claims an empty cache. Stop / mode-switch / a new Show cancels prior work, and a
  // stale result can't change the new status.
  (function initCachedTiles() {
    var view = document.getElementById("rt-view");
    if (!view) return;
    var R = window.CCMapRaster;
    var provSel = document.getElementById("rt-provider");
    var bboxIn = document.getElementById("rt-bbox");
    var msg = document.getElementById("rt-msg");
    var attr = document.getElementById("rt-attr");
    var coarseBtn = document.getElementById("mapo-mode-coarse");
    var rasterBtn = document.getElementById("mapo-mode-raster");
    var coarsePane = document.querySelector('.mapo-pane[data-mode="coarse"]');
    var rasterPane = document.querySelector('.mapo-pane[data-mode="raster"]');

    if (R && provSel && !provSel.options.length) {
      R.providerList().providers.forEach(function (p) {
        var o = document.createElement("option"); o.value = p.id; o.textContent = p.label; provSel.appendChild(o);
      });
      provSel.value = R.DEFAULT_PROVIDER;
    }

    var viewer = null, runToken = 0, tally = null, rasterLoader = null;
    var curLoad = function () { return Promise.resolve(null); };
    var lastShow = null, tileImgs = {}, refitting = false;   // stored plan + keyed images for resize refit

    // The loader is a factory: createLoader({}) binds the fixed same-origin fetch (no external host) and
    // returns { loadTile, viewerLoad }. Create it lazily on the first Show so nothing is set up on open.
    function loaderInstance() {
      if (rasterLoader) return rasterLoader;
      var L = window.CCMapRasterLoader;
      if (L && L.createLoader) rasterLoader = L.createLoader({});
      return rasterLoader;
    }

    function setMode(mode) {
      var raster = mode === "raster";
      if (rasterPane) rasterPane.hidden = !raster;
      if (coarsePane) coarsePane.hidden = raster;
      if (rasterBtn) { rasterBtn.classList.toggle("on", raster); rasterBtn.setAttribute("aria-pressed", raster ? "true" : "false"); }
      if (coarseBtn) { coarseBtn.classList.toggle("on", !raster); coarseBtn.setAttribute("aria-pressed", raster ? "false" : "true"); }
      if (!raster) stop();   // leaving the raster mode cancels any in-flight cache reads
    }
    wireBtn("mapo-mode-coarse", function () { setMode("coarse"); });
    wireBtn("mapo-mode-raster", function () { setMode("raster"); });   // switching mode issues NO request

    function clearView() { while (view.firstChild) view.removeChild(view.firstChild); tileImgs = {}; }

    // Cancel the current run (invalidate its token so stale results are dropped, and abort its loads). If a
    // load was still IN PROGRESS, settle a "Stopped." status so leaving an active load (mode switch or Stop)
    // never leaves a stale "Reading cache…"; a completed run keeps its honest status, and a late stale
    // completion can't change it. `silent` (used by a new Show) skips the message since the new run reports.
    // Pure: the status to settle when LEAVING a run — "Stopped." only while a load is still in progress
    // (settled < total); a completed/settled run returns null so its honest status is preserved.
    function leaveStatus(t) {
      return (t && (t.cached + t.miss + t.error) < t.total) ? "Stopped." : null;
    }
    function stop(silent) {
      var m = leaveStatus(tally);
      runToken++;
      if (viewer) viewer.cancel();
      if (m && !silent) msg.textContent = m;
    }

    // Re-fit the ALREADY-loaded tiles to the current viewport when it changes: re-plan the same area at the
    // same zoom (so nothing is fetched and the zoom doesn't change) and reposition the existing images.
    // Skipped when the pane is hidden (zero size), so hide/show doesn't distort. Repositioning absolutely-
    // positioned children can't resize the view, so the ResizeObserver can't feed back; a guard also blocks
    // re-entrancy.
    // Pure: refit only when there is a shown plan and the pane is visible (non-zero) — so a hidden pane
    // (mode switch) doesn't distort geometry and there's nothing to refit before the first Show.
    function refitGuard(show, w, h) { return !!(show && w > 0 && h > 0); }
    function refit() {
      var w = view.clientWidth, h = view.clientHeight;
      if (refitting || !R || !refitGuard(lastShow, w, h)) return;
      refitting = true;
      var plan = R.planView({ bbox: lastShow.bbox, viewport: { width: w, height: h }, provider: lastShow.provider, zoom: lastShow.zoom });
      if (plan && plan.ok) {
        for (var i = 0; i < plan.tiles.length; i++) {
          var t = plan.tiles[i], img = tileImgs[t.z + "/" + t.x + "/" + t.y];
          if (img) { img.style.left = t.px.left + "px"; img.style.top = t.px.top + "px"; img.style.width = t.px.size + "px"; img.style.height = t.px.size + "px"; }
        }
      }
      refitting = false;
    }
    if (typeof ResizeObserver !== "undefined") { try { new ResizeObserver(function () { refit(); }).observe(view); } catch (e) {} }

    function parseSWNE(text) {
      var parts = String(text || "").split(",");
      if (parts.length !== 4) return null;
      var nums = [];
      for (var i = 0; i < 4; i++) { var t = parts[i].trim(); if (!/^-?\d+(\.\d+)?$/.test(t)) return null; nums.push(Number(t)); }
      return nums;   // planView's validateBbox range/order-checks it
    }
    function planError(reason) {
      return reason === "invalid-bbox" ? "Enter S,W,N,E within range, with S<N and W<E."
        : reason === "too-many-tiles" ? "Area too large at this zoom — pick a smaller area."
        : reason === "unknown-provider" ? "Unknown provider."
        : "Cannot show this area (" + reason + ").";
    }

    // Per-tile loader over CCMapRasterLoader.loadTile, whose settled result is one of {status:"ok",url} /
    // "missing" / "http-error" / "too-large" / "decode-error" / "timeout" / "aborted" / "invalid" (it never
    // rejects). Records the richer outcome (cached / genuine miss / error) for THIS run and returns a decoded
    // image url to the renderer, or null (blank). A stale result is dropped by the run token; an abort is a
    // cancellation, not a miss or an error.
    function makeLoad(myRun) {
      var inst = loaderInstance();
      return function (provider, z, x, y, signal) {
        var call = (inst && inst.loadTile) ? inst.loadTile(provider, z, x, y, signal)
                                           : Promise.resolve({ status: "http-error", code: 0 });
        return Promise.resolve(call).then(function (res) {
          if (myRun !== runToken) return null;
          var s = res && res.status;
          if (s === "ok" && res.url) { tally.cached++; return res.url; }
          if (s === "aborted") return null;                               // cancellation, not miss/error
          if (s === "missing") tally.miss++; else tally.error++;          // http-error/too-large/decode/timeout/invalid
          return null;
        }, function () { if (myRun === runToken) tally.error++; return null; });   // defensive; loadTile shouldn't reject
      };
    }
    // Pure: a tally { cached, miss, error, total } -> the honest status line. A run still settling shows
    // progress (not a false empty); a terminal all-error view reports failures, never an empty cache.
    function statusText(t) {
      var loaded = t.cached, total = t.total;
      if (total === 0) return "No tiles in this view.";
      var settled = t.cached + t.miss + t.error;
      if (settled < total) return "Reading cache… " + loaded + "/" + total + " so far.";   // still in progress
      if (loaded === total) return "Complete — all " + total + " tiles cached.";
      if (loaded > 0) {
        var extra = [];
        if (t.error) extra.push(t.error + " failed");
        if (t.miss) extra.push(t.miss + " not cached");
        return "Partial — " + loaded + " of " + total + " cached" + (extra.length ? " (" + extra.join(", ") + ")" : "") + ".";
      }
      if (t.error > 0) return "Could not load tiles (" + t.error + " failed) — press Show to retry.";
      return "No tiles cached for this area.";   // a genuine empty cache, distinct from all-error above
    }

    function show() {
      if (!R) { msg.textContent = "Offline raster map is unavailable."; return; }
      stop(true); clearView();
      var vp = { width: view.clientWidth || 800, height: view.clientHeight || 304 };
      var b = parseSWNE(bboxIn.value);
      var plan = R.planView({ bbox: b, viewport: vp, provider: provSel.value });
      if (!plan.ok) { msg.textContent = planError(plan.reason); attr.textContent = "—"; lastShow = null; return; }
      attr.textContent = plan.attribution + "  ·  z" + plan.zoom;
      lastShow = { bbox: b, provider: provSel.value, zoom: plan.zoom };   // remember area+zoom so a resize re-fits without fetching
      var myRun = ++runToken;
      tally = { cached: 0, miss: 0, error: 0, total: plan.tiles.length };
      curLoad = makeLoad(myRun);
      if (!viewer) viewer = R.createViewer({
        concurrency: 4,
        load: function (p, z, x, y, signal) { return curLoad(p, z, x, y, signal); },
        onTile: function (tile, url) {
          var img = document.createElement("img"); img.src = url; img.alt = "";
          img.style.left = tile.px.left + "px"; img.style.top = tile.px.top + "px";
          img.style.width = tile.px.size + "px"; img.style.height = tile.px.size + "px";
          view.appendChild(img);
          tileImgs[tile.z + "/" + tile.x + "/" + tile.y] = img;   // keyed so a resize can reposition it
          refit();   // a tile can finish loading AFTER a resize — re-fit it (and the rest) to the current viewport
        },
        onStatus: function () { msg.textContent = statusText(tally); }
      });
      msg.textContent = "Reading cache…";
      viewer.show(plan);
    }
    function reset() { stop(); clearView(); bboxIn.value = ""; msg.textContent = ""; attr.textContent = "—"; lastShow = null; }

    wireBtn("rt-show", show);
    wireBtn("rt-stop", function () { stop(); });   // stop() settles "Stopped." only if a load was in progress
    wireBtn("rt-reset", reset);
  })();

  // The shared desktop/browser view currently supports uploading existing CSVs to WiGLE.
  function initWardrive() {
    var msg = document.getElementById("wd-msg");
    var upRow = document.getElementById("wd-upload-row");
    var upPath = document.getElementById("wd-upload-path");
    wireBtn("wd-upload", function () { if (upRow) upRow.hidden = !upRow.hidden; });
    function doUpload() {
      var p = (upPath && upPath.value || "").trim();
      if (!p) { if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "Pick a WiGLE CSV first."; } return; }
      var donate = document.getElementById("wd-upload-donate");
      var go = document.getElementById("wd-upload-go");
      if (go) { go.disabled = true; go.textContent = "Uploading…"; }
      if (msg) { msg.style.color = "var(--dim)"; msg.textContent = "Uploading to WiGLE…"; }
      postJSON("/api/wardrive/upload", { path: p, donate: !!(donate && donate.checked) }).then(function (r) {
        if (msg) {
          msg.style.color = "var(--green)";
          var tid = r && r.transid ? " (transid " + r.transid + ")" : "";
          msg.textContent = "✓ " + ((r && r.message) || "uploaded") + tid;
        }
        notifyDesktop("WiGLE upload", (r && r.message) || "uploaded");
        if (upRow) upRow.hidden = true;
      }).catch(function (err) {
        if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "✗ " + (typeof err === "string" ? err : "upload failed"); }
      }).then(function () { if (go) { go.disabled = false; go.textContent = "Upload to WiGLE"; } });
    }
    wireBtn("wd-upload-go", doUpload);
    if (upPath) upPath.addEventListener("keydown", function (e) { if (e.key === "Enter") doUpload(); });
    // Desktop shell only: a real OS file dialog fills the path (revealed when the native bridge is present).
    wireBtn("wd-upload-browse", function () { nativePick("wardrive", function (path) { if (upPath) upPath.value = path; }); });
    revealNativeControls();
  }
  initWardrive();

  // HUNT ▸ Sense — live Wi-Fi CSI presence/motion from a connected sensing node (/api/sensing).
  // Passive awareness: presence + motion only (the PROVEN tier), never identity, never a target.
  function initSense() {
    var rows = document.getElementById("sense-rows");
    if (!rows) return;
    var roomEl = document.getElementById("sense-room");
    var occEl = document.getElementById("sense-occupied");
    var sumEl = document.getElementById("sense-summary");
    var empty = '<tr><td class="off" colspan="5">no sensing node connected &#8212; flash the CSI ' +
      'node firmware + connect it to see live presence/motion</td></tr>';
    function render(d) {
      var s = (d && d.summary) || {};
      var nodes = (d && d.nodes) || [];
      if (occEl) {
        var occ = !!s.any_occupied;
        occEl.textContent = occ ? "● OCCUPIED" : "○ clear";
        occEl.className = "chip" + (occ ? " on" : "");
      }
      if (roomEl) roomEl.textContent = nodes.length ? (s.occupied + "/" + s.total + " occupied") : "—";
      if (sumEl) sumEl.textContent = nodes.length ? (s.fresh + " fresh · " + s.total + " node(s)") : "—";
      if (!nodes.length) { rows.innerHTML = empty; return; }
      rows.innerHTML = nodes.map(function (n) {
        var pres = n.presence ? '<span class="con">● present</span>' : '<span class="off">○ empty</span>';
        var stale = n.fresh ? "" : ' <span class="dim">(stale)</span>';
        var mot = (typeof n.motion === "number") ? n.motion.toFixed(2) : "—";
        var conf = (typeof n.confidence === "number") ? n.confidence.toFixed(2) : "—";
        return "<tr><td class='mono'>" + esc(n.node_id) + "</td><td class='r'>" + pres + stale +
          "</td><td class='r mono'>" + mot + "</td><td class='r mono'>" + conf +
          "</td><td class='r dim'>" + esc(n.tier || "") + "</td></tr>";
      }).join("");
    }
    function refresh() {
      getJSON("/api/sensing").then(render).catch(function () {
        rows.innerHTML = '<tr><td class="er" colspan="5">sensing unavailable</td></tr>';
      });
    }
    window.__ccRefreshSense = refresh;
    window.__ccRenderSense = render;   // exposed so a render-verify can inject seeded data
    refresh();
  }
  initSense();

  // Device inventory is shared. Other polling depends on the visible
  // view, and the timer stops when the window is hidden so a background
  // workspace needn't keep asking the host for updates.
  ctx.refreshHealth(); ctx.refreshDevices(); ctx.refreshTargets();   // seed the shared data before the first poll
  function _activeView() {
    var el = document.querySelector(".main .view.on");
    return el ? el.dataset.view : "";
  }
  function _activeHuntSub() {
    var el = document.querySelector('.view[data-view="hunt"] .sub.on');
    return el ? el.dataset.sub : "";
  }
  function _pollTick() {
    var v = _activeView();
    // Operate and Terminal also use the device list. Refresh it even
    // while the dashboard is hidden so a disconnected device can't stay
    // selected in another view.
    ctx.refreshDevices();
    if (v === "device") { ctx.refreshHealth(); ctx.refreshTargets(); }
    else if (v === "hunt") {
      ctx.refreshTargets();
      if (_activeHuntSub() === "ble") ctx.refreshBleObservations();
      // Other Hunt tabs have no use for sensing data.
      if (_activeHuntSub() === "sense" && window.__ccRefreshSense) window.__ccRefreshSense();
    }
    // Remaining views are static or receive socket events.
  }
  // An idle window can wait up to 20 seconds between polls to spare
  // the host extra requests. Navigation, an action or a return to the
  // window calls _forcePoll for an immediate refresh and resets the
  // delay to five seconds.
  var _POLL_MIN = 5000, _POLL_MAX = 20000, _pollEvery = _POLL_MIN, _pollTimer = null;
  function _schedule() {
    _pollTimer = setTimeout(function () {
      _pollTick();
      _pollEvery = Math.min(Math.round(_pollEvery * 1.5), _POLL_MAX);   // idle → slower
      _schedule();
    }, _pollEvery);
  }
  function _startPoll() { if (!_pollTimer) { _pollEvery = _POLL_MIN; _schedule(); } }
  function _stopPoll() { if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; } }
  function _forcePoll() {                    // instant refresh + reset to the fast cadence
    _pollEvery = _POLL_MIN;
    _pollTick();
    if (_pollTimer) { clearTimeout(_pollTimer); _pollTimer = null; _schedule(); }
  }
  document.addEventListener("visibilitychange", function () {
    if (document.hidden) { _stopPoll(); }
    else { _forcePoll(); _startPoll(); }   // catch-up on re-show, then resume fast
  });
  window.__ccPollTick = _forcePoll;        // nav handlers + actions force an instant refresh on switch
  if (_activeView() === "hunt" && _activeHuntSub() === "ble") ctx.refreshBleObservations();
  if (!document.hidden) { _startPoll(); }
})();
