/* Cyber Controller — reform web shell behavior.
 *
 * Two jobs:
 *   1) the mockup's own navigation (rail views, sub-tabs, depth toggle, terminal picker) — verbatim logic
 *      from the mockup so the shell feels identical;
 *   2) LIVE hydration of DEVICE ▸ Dashboard from the real Flask/core endpoints (/api/system-health,
 *      /api/devices, /api/targets) + the authenticated Socket.IO serial stream. Everything else is the
 *      static design preview that a later phase wires up the same way.
 *
 * Served same-origin ('self') and tagged with the per-request CSP nonce, so the strict CSP needs no
 * relaxation.
 */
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

  function settingsWriteFeedback(reply, savedText) {
    var status = document.getElementById("set-status");
    if (!status) return;
    var problem = reply && typeof reply.problem === "string" ? reply.problem : "";
    var runOnly = !!(reply && reply.run_only);
    status.textContent = runOnly ?
      "In use now, but not written to disk. This change will be lost when the app closes. " + problem :
      savedText + (problem ? (/[.!?]$/.test(savedText) ? " " : ". ") + problem : "");
    status.style.color = runOnly ? "var(--red)" : "var(--dim)";
    status.setAttribute("data-run-only", String(runOnly));
  }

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
  var crumbNames = { device: "DEVICE", hunt: "HUNT", operate: "OPERATE", crack: "CRACK", recon: "RECON", ruview: "RUVIEW", map: "MAP", "offline-data": "OFFLINE DATA", terminal: "TERMINAL", settings: "SETTINGS" };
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
    var gate = selectedPort ? gateFor(selectedPort) : null;
    gatePanel.hidden = !gate;
    var asked = !!gate && gate.erase_asked === true;
    // What an earlier unlock came to is said about one board in one state.
    var showing = gate ? selectedPort + (asked ? " asking" : " waiting") : "";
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
      var dev = lastDevices.filter(function (d) { return d.port === n.port; })[0];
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
    var port = selectedPort, password = field.value;
    field.value = "";
    if (!port || !password) { status.textContent = "Type the board's password first."; return; }
    status.textContent = "Sending the unlock to " + port + "…";
    postForAnswer("/api/device/gate-unlock", { port: port, password: password }).then(function (res) {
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
      if (unlocked) setDevMsg("unlocked " + port + ". Press Identify to find out what it runs.");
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
        if (unlocked) refreshDevices();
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
    var port = selectedPort;
    var status = document.getElementById("identify-status");
    if (!port || identifyButton.disabled) return;
    identifyButton.disabled = true;
    status.textContent = "Asking " + port + " what it runs…";
    postForAnswer("/api/device/identify", { port: port }).then(function (res) {
      var answer = res.data || {};
      if (res.status === 409 && answer.gated) {
        // The board is at its prompt. The unlock panel takes over, with what the server said.
        status.textContent = "";
        setDevMsg(answer.error || port + " is waiting at its Dead Man's Switch prompt.", true);
        return refreshSafetyState().then(refreshDevices);
      }
      if (!res.ok) { status.textContent = answer.error || "The board could not be asked."; return; }
      if (answer.identified) setDevMsg("identified " + port + " as " + answer.firmware);
      else {
        status.textContent = answer.note || (answer.alive ?
          "The board answered, but not with anything that says what it runs. It is still not identified." :
          "The board did not answer. One command was sent and nothing more.");
      }
      return refreshDevices();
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

  // ── Dashboard device actions (Connect / Disconnect / Scan) ─────────
  var selectedPort = null;
  var lastDevices = [];
  var deviceInventory = { status: "loading", issued: 0, settled: 0 };
  function replacePickerRows(container, html) {
    if (container._ccPickerHtml === html) return;
    var active = document.activeElement;
    var key = container.contains(active) ? active.getAttribute("data-picker-port") : null;
    var restore = key !== null && container.getClientRects().length > 0;
    container.innerHTML = html;
    container._ccPickerHtml = html;
    if (restore) {
      var buttons = container.querySelectorAll("button[data-picker-port]");
      var next = null;
      buttons.forEach(function (button) {
        if (button.getAttribute("data-picker-port") === key) next = button;
      });
      // Moving focus after removal does not select another device or run an action.
      (next || buttons[0] || container).focus({ preventScroll: true });
    }
  }
  function devicePickerRow(d, port) {
    var selected = d.port === port;
    return '<tr data-port="' + esc(d.port) + '" class="dev-row' + (selected ? " sel" : "") +
      '"><td class="' + (d.connected ? "con" : "off") + '"><button type="button" class="device-pick" data-picker-port="' +
      esc(d.port) + '" aria-pressed="' + selected + '"><span aria-hidden="true">' +
      (d.connected ? "●" : "○") + '</span><span>' + esc(d.port) + " — " +
      esc(d.name || d.firmware || "device") + '</span></button></td></tr>';
  }
  var devMsg = document.getElementById("dash-dev-msg");
  function setDevMsg(text, isErr) {
    if (!devMsg) return;
    devMsg.textContent = text || "";
    devMsg.style.color = isErr ? "var(--red)" : "var(--dim)";
  }
  // selectedPort is the ACTION target (Connect/Disconnect). It's whatever row the user last clicked and
  // PERSISTS even while that device is disconnected — only a port that has left the inventory entirely is
  // dropped. The serial terminal can only stream from a CONNECTED device, so the stream device is chosen
  // separately (the selection if it's connected, else the first connected device) WITHOUT moving the
  // action target — otherwise a disconnected selection got silently overwritten and Connect targeted the
  // wrong port / refused with "click a device row first" (N01/F01/F04).
  function applySelectedDevice() {
    if (selectedPort && !lastDevices.some(function (d) { return d.port === selectedPort; })) {
      selectedPort = null;   // the selected port is gone from the inventory — only then drop it
    }
    document.querySelectorAll("#dash-devices .dev-row").forEach(function (r) {
      r.classList.toggle("sel", r.dataset.port === selectedPort);
      var button = r.querySelector(".device-pick");
      if (button) button.setAttribute("aria-pressed", String(r.dataset.port === selectedPort));
    });
    var selDev = lastDevices.filter(function (d) { return d.port === selectedPort; })[0] || null;
    var streamDev = (selDev && selDev.connected)
      ? selDev
      : lastDevices.filter(function (d) { return d.connected; })[0] || null;
    updateSelectedPanel(selDev);
    subscribeSerial(streamDev ? streamDev.port : null, streamDev ? streamDev.firmware : null);
  }
  function reportedText(value) {
    return typeof value === "string" ? value.trim() : "";
  }
  function reportedDetails(device) {
    var t = device.telemetry;
    if (!t || typeof t !== "object" || Array.isArray(t)) t = {};
    var ident = [reportedText(t.board), reportedText(t.chip)].filter(Boolean).join("/") ||
      reportedText(device.detected_chip);
    var parts = ident ? [ident] : [];
    ["fw", "ui"].forEach(function (key) {
      var value = reportedText(t[key]);
      if (value) parts.push(key + " " + value);
    });
    if (t.ops && typeof t.ops === "object" && !Array.isArray(t.ops)) {
      var counts = ["ready", "planned", "attachable_unavailable"].map(function (key) {
        var count = t.ops[key];
        return Number.isSafeInteger(count) && count >= 0 ? String(count) : "—";
      });
      if (counts.some(function (count) { return count !== "—"; })) parts.push("ops " + counts.join("/"));
    }
    if (Number.isSafeInteger(t.heap) && t.heap >= 0) parts.push("heap " + Math.floor(t.heap / 1024) + " KB");
    return parts.join("  ·  ");
  }
  function updateSelectedPanel(selDev) {
    var selTitle = document.getElementById("sel-title");
    if (!selTitle) return;
    var status = deviceInventory.status;
    var messages = {
      loading: "Loading device inventory…",
      ready: "",
      stale: "Device inventory could not refresh; showing the last successful read.",
      unavailable: "Device inventory is unavailable. Try Scan Ports again.",
      unauthorized: "Sign in again to load device details.",
    };
    var notice = document.getElementById("sel-inventory-status");
    notice.textContent = messages[status];
    notice.hidden = !messages[status];
    var show = !!(selectedPort && selDev && status !== "unauthorized");
    document.getElementById("sel-body").hidden = !show;
    document.getElementById("sel-empty").hidden = show;
    document.getElementById("sel-empty").textContent = status === "unauthorized" ?
      "Selected device details are unavailable." : "Select a device to view its reported details.";
    var fw = show ? reportedText(selDev.firmware) || reportedText(selDev.name) : "";
    selTitle.textContent = status === "unauthorized" ? "sign-in required" : !show ? "none selected" :
      selectedPort + " · " + (selDev.connected ? fw || "device" : "disconnected");
    var connection = document.getElementById("sel-connection");
    connection.textContent = "";
    connection.classList.toggle("on", !!(show && selDev.connected && status === "ready"));
    if (show) connection.textContent = connectionText(selDev);
    document.getElementById("sel-cap-label").textContent = show && !selDev.connected ?
      "Previously reported capabilities" : "Reported capabilities";
    var caps = document.getElementById("sel-capabilities");
    caps.textContent = "";
    if (show) {
      var reported = Array.isArray(selDev.runtime_capabilities) ? selDev.runtime_capabilities : [];
      var labels = Array.from(new Set(reported.map(reportedText).filter(Boolean).map(function (s) { return s.toUpperCase(); }))).sort();
      labels.forEach(function (label) {
        var chip = document.createElement("span");
        chip.className = "chip cap";
        chip.textContent = label;
        caps.appendChild(chip);
      });
      if (!labels.length) caps.textContent = "No capabilities reported";
    }
    document.getElementById("sel-detail-label").textContent = show && !selDev.connected ?
      "Previously reported details" : "Last reported details";
    document.getElementById("sel-detail").textContent = show ? reportedDetails(selDev) || "No details reported" : "";
    refreshArmed();
    renderGatePanel();
    renderIdentifyPanel(show ? selDev : null);
    refreshSafetyState();   // rides the device poll, so a board that reboots into its prompt shows up
  }
  var devTable = document.getElementById("dash-devices");
  if (devTable) {
    devTable.addEventListener("click", function (e) {
      var row = e.target.closest("tr.dev-row");
      if (!row || !row.dataset.port) return;
      selectedPort = row.dataset.port;
      setDevMsg("selected " + selectedPort);
      applySelectedDevice();
    });
  }
  function wireBtn(id, fn) {
    var b = document.getElementById(id);
    if (b) b.addEventListener("click", fn);
  }
  wireBtn("dash-connect", function () {
    if (!selectedPort) { setDevMsg("select a device first", true); return; }
    var port = selectedPort;
    setDevMsg("connecting " + port + "…");
    postJSON("/api/connect", { port: port })
      .then(function (r) {
        // Connect listens and sends nothing. A board at its Dead Man's Switch prompt gets the
        // unlock panel on the Selected Device card, any other board the Identify button.
        setDevMsg(connectMessage(port, r));
        refreshDevices();
      })
      .catch(function (err) { setDevMsg("connect failed: " + err, true); });
  });
  wireBtn("dash-disconnect", function () {
    if (!selectedPort) { setDevMsg("select a device first", true); return; }
    setDevMsg("disconnecting " + selectedPort + "…");
    postJSON("/api/disconnect", { port: selectedPort })
      .then(function () { setDevMsg("disconnected " + selectedPort); refreshDevices(); })
      .catch(function (err) { setDevMsg("disconnect failed: " + err, true); });
  });
  wireBtn("dash-scan", function () {
    setDevMsg("scanning ports…");
    // Clear when the scan actually returns, not on a fixed timer that can blank a slow scan's result.
    refreshDevices().then(function () { setDevMsg(""); }).catch(function () { setDevMsg(""); });
  });

  // Cross-Comm pool Refresh + Clear (clears the operator's own scan results; re-scan repopulates).
  wireBtn("pool-refresh", function () { refreshTargets(true); });
  wireBtn("pool-clear", function () {
    if (!window.confirm("Clear the shared target pool?\n\nThis removes the current scan results (re-scanning repopulates them).")) return;
    postJSON("/api/targets/clear", {}).then(function () { refreshTargets(true); }).catch(function () {});
  });

  function setGauge(metric, v, num, det, invert) {
    var g = document.querySelector('.gauge[data-metric="' + metric + '"]');
    if (!g) return;
    if (v == null) {
      g.style.setProperty("--v", 0);
      g.style.setProperty("--c", "var(--dim)");
      g.querySelector(".num").textContent = "--";
      g.querySelector(".det").textContent = det || "n/a";
      return;
    }
    g.style.setProperty("--v", v);
    g.style.setProperty("--c", gaugeColor(v, invert));
    g.querySelector(".num").textContent = num;
    g.querySelector(".det").textContent = det;
  }

  function refreshHealth() {
    getJSON("/api/system-health").then(function (s) {
      // cpu_stale: the sampler hasn't posted a fresh reading — show "stale" rather than a misleading number.
      if (s.cpu_stale) {
        setGauge("cpu", 0, 0, "stale");
      } else {
        setGauge("cpu", Math.round(s.cpu_percent), Math.round(s.cpu_percent), s.cpu_percent.toFixed(1) + "%");
      }
      setGauge("ram", Math.round(s.memory_percent), Math.round(s.memory_percent),
        (s.memory_used_mb / 1024).toFixed(1) + "/" + Math.round(s.memory_total_mb / 1024) + " GB");
      setGauge("disk", Math.round(s.disk_percent), Math.round(s.disk_percent),
        s.disk_used_gb + "/" + s.disk_total_gb + " GB");
      if (s.battery_percent == null) {
        setGauge("batt", null, null, "no battery");
      } else {
        setGauge("batt", Math.round(s.battery_percent), Math.round(s.battery_percent), Math.round(s.battery_percent) + "%", true);
      }
      var gps = document.getElementById("dash-gps");
      if (gps) {
        gps.className = s.gps_fix ? "con" : "dim";
        gps.style.fontWeight = "600";
        gps.innerHTML = s.gps_fix ? "● Fix Acquired" : "○ no fix";
      }
    }).catch(function () { /* transient — keep last render */ });
  }

  function refreshDevices() {
    var request = ++deviceInventory.issued;
    return getJSON("/api/devices").then(function (devs) {
      if (!Array.isArray(devs)) throw new Error("Invalid device inventory");
      var ports = new Set();
      devs.forEach(function (d) {
        if (!d || typeof d !== "object" || Array.isArray(d) ||
            typeof d.port !== "string" || !d.port.trim() || ports.has(d.port) || typeof d.connected !== "boolean") {
          throw new Error("Invalid device inventory");
        }
        ["name", "firmware"].forEach(function (key) {
          if (d[key] != null && typeof d[key] !== "string") throw new Error("Invalid device label");
        });
        ports.add(d.port);
      });
      return devs;
    }).then(function (devs) {
      if (request < deviceInventory.settled) return;
      deviceInventory.settled = request;
      deviceInventory.status = "ready";
      // Detect connect-state transitions vs the previous inventory so serial subscriptions survive a
      // same-port reconnect (N02): a port that just dropped forgets its stale subscription; a port that
      // just came back (or a still-connected port that vanished then returned) re-subscribes its sinks.
      var wasConnected = Object.create(null);
      lastDevices.forEach(function (d) { wasConnected[d.port] = d.connected; });
      devs.forEach(function (d) {
        if (wasConnected[d.port] === true && !d.connected) invalidateSubscription(d.port);
        if (wasConnected[d.port] === false && d.connected) resubscribeSubscription(d.port);
      });
      Object.keys(wasConnected).forEach(function (p) {
        if (wasConnected[p] && !devs.some(function (d) { return d.port === p; })) invalidateSubscription(p);
      });
      var listHtml = devs.length ? devs.map(function (d) {
        return devicePickerRow(d, selectedPort);
      }).join("") : '<tr><td class="off">○ no devices — press Scan Ports</td></tr>';
      var list = document.getElementById("dash-devices");
      if (list) replacePickerRows(list, listHtml);

      var rowsHtml = devs.length ? devs.map(function (d) {
        return '<tr><td class="mono ' + (d.connected ? "con" : "off") + '">' + esc(d.port) + "</td><td class=\"" +
          (d.connected ? "" : "off") + '">' + esc(d.firmware || "—") + '</td><td class="r off">--</td><td class="r off">--</td></tr>';
      }).join("") : '<tr><td class="off" colspan="4">no devices attached</td></tr>';
      var rows = document.getElementById("dash-health-rows");
      if (rows) rows.innerHTML = rowsHtml;

      var count = devs.length;
      var rc = document.getElementById("rail-device-count");
      if (rc) rc.textContent = count;

      lastDevices = devs;
      applySelectedDevice();
      if (huntSelection) huntSelection.control.setDevices(devs);
      if (window.__opSyncDevices) window.__opSyncDevices(devs);
      if (window.__fwSyncPorts) window.__fwSyncPorts(devs);
      if (window.__termSyncDevices) window.__termSyncDevices(devs);
      if (window.__macroSyncDevices) window.__macroSyncDevices(devs);
      if (window.__rulesSyncDevices) window.__rulesSyncDevices(devs);
      if (window.__bcSyncDevices) window.__bcSyncDevices(devs);
    }, function (error) {
      if (request < deviceInventory.settled) return;
      deviceInventory.settled = request;
      if (error === 401 || error === 403) deviceInventory.status = "unauthorized";
      else if (deviceInventory.status !== "unauthorized") {
        deviceInventory.status = deviceInventory.status === "ready" || deviceInventory.status === "stale" ? "stale" : "unavailable";
      }
      updateSelectedPanel(lastDevices.filter(function (d) { return d.port === selectedPort; })[0] || null);
    });
  }

  var huntSelection = window.CCTargetSelection.mount({
    host: document.querySelector('.view[data-view="hunt"]'),
    onDraftChange: function (state) { if (window.__opSyncDraft) window.__opSyncDraft(state); },
    openOperate: function (draft) {
      if (!draft || !window.__opOpenDraft) return;
      window.__opOpenDraft(draft);
      activateNav(document.querySelector('.navitem[data-view="operate"]'), false);
      document.querySelector('.view[data-view="operate"] .subtabs [data-sub="console"]').click();
      document.getElementById("op-device").focus();
    },
  });
  var targetSnapshots = window.CCTargetSnapshots.create({
    onStatus: function (state) {
      var message = state === "error" ? "Targets could not refresh. Any rows shown are from the last successful refresh." :
        state === "unauthorized" ? "Sign in again to load targets." :
        state === "loading" ? "Refreshing targets…" : "";
      document.querySelectorAll("[data-target-status]").forEach(function (el) {
        el.textContent = message;
        el.hidden = !message;
      });
      huntSelection.checkGeometry();
    },
    onSnapshot: function (ts, event) {
      huntSelection.beforeRender();
      if (event && event.kind === "auth-loss") huntSelection.authLoss();
      else huntSelection.control.snapshot(ts);
      var body = document.getElementById("dash-pool");
      if (body) {
        var TLABELS = { ap: "AP", client: "Client", ble: "BLE", subghz: "SubGHz", nfc: "NFC", rfid: "RFID", alpr: "ALPR" };
        body.innerHTML = ts.length ? ts.map(function (t) {
          return "<tr><td>" + esc(TLABELS[t.target_type] || t.target_type || "—") + "</td><td>" + esc(t.ssid || t.mac || "—") +
            '</td><td class="r">' + targetSignalText(t) + '</td><td class="r">' +
            (t.channel != null ? esc(t.channel) : "—") + "</td></tr>";
        }).join("") : '<tr><td class="off" colspan="4">pool empty — targets appear as devices discover them</td></tr>';
      }
      var xc = document.getElementById("xc-count");
      if (xc) xc.textContent = ts.length;
      var poolCount = document.getElementById("sel-pool-count");
      if (poolCount) poolCount.textContent = event && event.kind === "auth-loss" ? "Shared pool unavailable" :
        "Shared pool: " + ts.length + " targets at last refresh";
      renderHunt(ts);
      huntSelection.afterRender();
      if (window.__ccRefreshTails) window.__ccRefreshTails();
    },
  });
  function refreshTargets(replace) {
    return targetSnapshots.refresh(replace);
  }
  window.addEventListener("pagehide", function () { targetSnapshots.suspend(); });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) targetSnapshots.resume();
  });

  var bleReportCount = 0;
  var bleReports = window.CCBLEReports.create({
    onReports: function (data, event) {
      var reports = data.observations.slice().reverse();
      var placeholder = event.kind === "auth-loss" ? "Sign in again to load scan reports." :
        !data.available ? "Scan report collection is unavailable in this session." :
        "No scan reports yet. Start a BLE scan from a connected device.";
      var html = reports.length ? reports.map(function (r) {
        var provenance = r.format === "list" ? "List entry " + r.reported_index : "Live scan";
        var detail = "Connection " + r.connection_epoch + "; scan " + r.scan_epoch + "; " + r.observed_at;
        return '<tr><td>' + esc(r.label) + (r.label_truncated ? " … (truncated)" : "") +
          '</td><td class="r mono">' + esc(r.rssi) + ' dBm</td><td class="mono">' + esc(r.device_source) +
          '</td><td title="' + esc(detail) + '">' + esc(provenance) + '</td><td class="r" title="' +
          esc(r.observed_at) + '">' + esc(ageOf(r.observed_at)) + "</td></tr>";
      }).join("") : '<tr><td class="off" colspan="5">' + esc(placeholder) + '</td></tr>';
      document.getElementById("ble-observation-rows").innerHTML = html;
      bleReportCount = reports.length;
      document.getElementById("ble-observation-count").textContent = bleReportCount;
    },
    onStatus: function (state) {
      document.getElementById("ble-observation-status").textContent =
        state === "loading" ? "Refreshing scan reports. Any rows shown are from the previous successful read." :
        state === "unavailable" ? "Scan report collection is unavailable in this session." :
        state === "unauthorized" ? "Sign in again to load scan reports." :
        state === "error" ? "Scan reports could not refresh. Any rows shown are from the last successful read. Use Refresh reports to retry." :
        bleReportCount ? "Newest first. Repeated reports are kept separately; address not reported separately by this firmware." :
        "No scan reports in the current session window.";
    },
  });
  function refreshBleObservations(replace) {
    return bleReports.refresh(replace);
  }
  document.getElementById("ble-observation-refresh").addEventListener("click", function () { refreshBleObservations(true); });
  window.addEventListener("pagehide", function () { bleReports.suspend(); });
  window.addEventListener("pageshow", function (event) { if (event.persisted) bleReports.resume(); });

  // BLE session history (memory-only, OLDEST-first with a forward cursor). Read-only: a row is never
  // a Target or an action. Loads lazily on first expand of the collapsible card.
  var bleHistoryCount = 0, bleHistoryLoaded = false;
  var BLE_HISTORY_KINDS = { ble_found: "found", ble_observation: "observation" };
  // Per-category wording for admission rejections — each category is named accurately (only
  // queue-full is load/rate related), never a blanket "rate limit".
  var BLE_HISTORY_REJECTIONS = {
    invalid: "malformed reports",
    queue_full: "reports arriving faster than they could be recorded",
    degraded_rejected: "reports while recording was degraded",
    closing_rejected: "reports arriving while the session was closing",
  };
  var bleHistory = window.CCBLEHistory.create({
    onPage: function (rows, meta) {
      document.getElementById("ble-history-rows").innerHTML = rows.length ? rows.map(function (r) {
        return "<tr><td>" + esc(r.label) + '</td><td class="r mono">' + esc(r.rssi) +
          ' dBm</td><td class="mono" title="' + esc(r.source_firmware ? "firmware: " + r.source_firmware : "") +
          '">' + esc(r.source_port) + "</td><td>" +
          esc(BLE_HISTORY_KINDS[r.kind] || r.kind) + '</td><td class="r" title="' +
          esc(r.observed_at) + '">' + esc(ageOf(r.observed_at)) + "</td></tr>";
      }).join("") : '<tr><td class="off" colspan="5">No session history in this run.</td></tr>';
      bleHistoryCount = meta.count;
      document.getElementById("ble-history-count").textContent = bleHistoryCount;
      document.getElementById("ble-history-more").disabled = !meta.has_more;
      // "Check for newer" polls the held forward cursor; offer it once caught up (no more pages) when
      // a cursor exists, so newly-arrived reports are reachable without restarting from oldest.
      document.getElementById("ble-history-check-newer").disabled = meta.has_more || !meta.can_check_newer;
      var trim = document.getElementById("ble-history-trim");
      trim.hidden = !meta.trimmed;
      if (meta.trimmed) {
        trim.textContent = "Showing the most recent " + rows.length +
          " loaded reports; older rows were trimmed from view.";
      }
      // Server-side retention notice — distinct from the client trim above: the memory journal aged
      // older reports out of its window (earliest retained seq > 1). retained_from is the SERVER's
      // window start, NOT the displayed first row (older reports loaded earlier may still be shown
      // below it) and NOT a lost count.
      var retained = document.getElementById("ble-history-retained");
      retained.hidden = !meta.evicted;
      if (meta.evicted) {
        retained.textContent = "The server retains reports from #" + meta.retained_from +
          " onward; older reports have aged out of its window, though some may still be shown " +
          "here from an earlier load.";
      }
      // Admission-rejection notice — a THIRD distinct signal from the server-retention and client-trim
      // notices above: the recorder declined to record some reports for the named reasons. Categories
      // only, never an exact count; shown only when a rejection was actually counted (absent/unknown
      // counters show nothing, so no false zero-loss assurance).
      var rejected = document.getElementById("ble-history-rejected");
      rejected.hidden = !meta.rejected;
      if (meta.rejected) {
        var reasons = (meta.rejected_kinds || []).map(function (k) {
          return BLE_HISTORY_REJECTIONS[k];
        }).filter(Boolean);
        rejected.textContent = "Some reports were not recorded this session (" +
          reasons.join("; ") + ").";
      }
    },
    onStatus: function (state) {
      var el = document.getElementById("ble-history-status");
      var more = document.getElementById("ble-history-more");
      var checkNewer = document.getElementById("ble-history-check-newer");
      // "loading" (a user read) AND "expired" (the one automatic recovery reloading from oldest) are
      // both read-in-flight: keep the controls marked busy for either, so a pending reload is never
      // reported as settled. Every other state is finite and clears busy.
      var pending = state === "loading" || state === "expired";
      more.setAttribute("aria-busy", pending ? "true" : "false");
      checkNewer.setAttribute("aria-busy", pending ? "true" : "false");
      el.textContent =
        state === "loading" ? "Loading session history. Any rows shown are from the last successful read." :
        state === "expired" ? "The retained history window moved; reloading from the oldest still-available report." :
        state === "disabled" ? "Session history is off for this session." :
        state === "unavailable" ? "Session history is unavailable in this session." :
        state === "unauthorized" ? "Sign in again to load session history." :
        state === "stale" ? "The retained history window moved past the last reload. Use Refresh to load the current oldest page." :
        state === "error" ? "Session history could not refresh. Any rows shown are from the last successful read. Use Refresh to retry." :
        state === "idle" ? "No session history loaded. Expand or use Refresh to load (oldest first)." :
        state === "empty" ? "No session history in the current run." :
        bleHistoryCount ? "Oldest first. " + bleHistoryCount + " report" + (bleHistoryCount === 1 ? "" : "s") +
          " loaded." + (more.disabled ? " Caught up — use Check for newer to poll for new reports." : "") :
        "No session history in the current run.";
    },
  });
  var bleHistoryCard = document.getElementById("ble-history-card");
  bleHistoryCard.addEventListener("toggle", function () {
    if (bleHistoryCard.open && !bleHistoryLoaded) { bleHistoryLoaded = true; bleHistory.refresh(); }
  });
  document.getElementById("ble-history-refresh").addEventListener("click", function () {
    bleHistoryLoaded = true;
    // Do NOT pre-hide the trim/retained notices here: a refresh whose read then FAILS (503/error)
    // preserves the prior rows WITHOUT re-presenting, so pre-hiding would leave the notices gone
    // while the rows they describe stay shown. present() re-sets both on the next successful load,
    // keeping notice and rows consistent in every outcome.
    bleHistory.refresh();
  });
  document.getElementById("ble-history-more").addEventListener("click", function (event) {
    bleHistory.loadMore();
    event.currentTarget.focus();   // keep focus on the button after appending newer rows
  });
  document.getElementById("ble-history-check-newer").addEventListener("click", function (event) {
    bleHistory.checkNewer();
    event.currentTarget.focus();   // keep focus on the button after appending any newer rows
  });
  window.addEventListener("pagehide", function () { bleHistory.suspend(); });
  window.addEventListener("pageshow", function (event) {
    // A bfcache/persisted restore must un-suspend the reader whether or not the card is open, and
    // WITHOUT reloading (loaded rows + the restored DOM are preserved) — so a later expand or
    // Refresh issues requests again instead of staying permanently suspended.
    if (event.persisted) bleHistory.wake();
  });

  // Address-bearing targets keep their existing shared-pool identity.
  function tile(cls, n, label) {
    return '<div class="tile ' + esc(cls) + '"><div class="n">' + esc(n) + '</div><div class="l">' + esc(label) + "</div></div>";
  }
  function targetSignalText(target) {
    var signal = target.target_type === "ble" ? window.CCTargetSnapshots.bleSignal(target.rssi) : target.rssi;
    return signal != null ? esc(signal) : "—";
  }
  function targetRowStart(target) {
    var key = window.CCTargetSelection.key(target);
    return '<tr' + (key ? ' data-target-key="' + esc(key) + '" data-target-label="' +
      esc((target.ssid || target.mac) + ' (' + target.target_type + ')') + '"' : '') + '>' + (key ? '' : '<td></td>') + '<td>';
  }
  function renderHunt(ts) {
    var wifi = ts.filter(function (t) { return t.target_type === "ap" || t.target_type === "client"; });
    var aps = ts.filter(function (t) { return t.target_type === "ap"; });
    var clients = ts.filter(function (t) { return t.target_type === "client"; });
    var open = aps.filter(function (t) { return (t.encryption || "").toUpperCase() === "OPEN"; });
    var ble = ts.filter(function (t) { return t.target_type === "ble"; });

    var wt = document.getElementById("hunt-wifi-tiles");
    if (wt) wt.innerHTML = tile("green", aps.length, "APs") + tile("", clients.length, "Clients") +
      tile("orange", open.length, "Open");
    var wr = document.getElementById("hunt-wifi-rows");
    if (wr) wr.innerHTML = wifi.length ? wifi.map(function (t) {
      var name = t.extra && t.extra.name_incomplete ? "(name incomplete)" : (t.ssid || "(hidden)");
      return targetRowStart(t) + esc(name) + '</td><td class="mono dim">' + esc(t.mac || "—") +
        '</td><td class="dim">' + esc(t.vendor || "—") + '</td><td class="r">' + (t.channel != null ? esc(t.channel) : "—") + '</td><td class="r">' +
        (t.rssi != null ? esc(t.rssi) : "—") + "</td><td>" + esc(t.encryption || "—") + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="7">no Wi-Fi targets yet — scan from a connected device</td></tr>';

    var strongest = ble.reduce(function (m, t) {
      var signal = window.CCTargetSnapshots.bleSignal(t.rssi);
      return signal !== null && (m === null || signal > m) ? signal : m;
    }, null);
    var named = ble.filter(function (t) { return t.ssid; });
    var bt = document.getElementById("hunt-ble-tiles");
    if (bt) bt.innerHTML = tile("green", ble.length, "Addresses") + tile("", named.length, "Named") +
      tile("green", strongest !== null ? strongest : "—", "Strongest");
    // signal sparkline: one bar per BLE device, height scaled from RSSI (~-100..-30 dBm → 0..100%)
    var spark = document.querySelector("#hunt-ble-spark .bars");
    if (spark) {
      spark.parentElement.hidden = !ble.length;
      spark.innerHTML = ble.length ? ble.map(function (t) {
        var signal = window.CCTargetSnapshots.bleSignal(t.rssi);
        var h = signal === null ? 0 : Math.max(5, Math.min(100, Math.round((signal + 100) / 70 * 100)));
        var label = (t.ssid || t.mac || "BLE device") + ": " + (signal === null ? "signal unknown" : signal + " dBm");
        return '<i role="img" aria-label="' + esc(label) + '" title="' + esc(label) + '" style="height:' + h + '%"></i>';
      }).join("") : "";
    }
    var br = document.getElementById("hunt-ble-rows");
    if (br) br.innerHTML = ble.length ? ble.map(function (t) {
      return targetRowStart(t) + esc(t.ssid || "(unnamed)") + '</td><td class="mono dim">' + esc(t.mac || "—") +
        "</td><td>" + esc(t.vendor || "—") + '</td><td class="r">' + targetSignalText(t) +
        '</td><td class="r dim">' + esc(ageOf(t.last_seen)) + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="6">no BLE targets yet — scan BLE from a connected device</td></tr>';

    var TL = { ap: "AP", client: "Client", ble: "BLE", subghz: "SubGHz", nfc: "NFC", rfid: "RFID", alpr: "ALPR" };
    var tc = document.getElementById("hunt-tgt-count");
    if (tc) tc.textContent = ts.length;
    var tr = document.getElementById("hunt-targets-rows");
    if (tr) tr.innerHTML = ts.length ? ts.map(function (t) {
      return targetRowStart(t) + esc(TL[t.target_type] || t.target_type || "—") + "</td><td>" + esc(t.ssid || "—") +
        '</td><td class="mono dim">' + esc(t.mac || "—") + '</td><td class="dim">' + esc(t.vendor || "—") + '</td><td class="r">' + targetSignalText(t) +
        '</td><td class="r">' + (t.channel != null ? esc(t.channel) : "—") + "</td><td class=\"mono\">" + esc(t.device_source || "—") + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="8">pool empty</td></tr>';
  }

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
    if (dashBoundPort === port) dashBoundPort = null;
  }
  function resubscribeSubscription(port) {
    delete subscribedPorts[port];
    if (serialSinks[port] && serialSinks[port].length) subscribePort(port);
  }

  // Dashboard terminal: bind to the SELECTED (else first connected) device's stream.
  var dashTerm = document.getElementById("dash-term");
  var dashBoundPort = null;
  function subscribeSerial(port, fw) {
    // Owns the terminal-stream header only; the Selected Device panel is driven by updateSelectedPanel so
    // the panel can show the (possibly disconnected) action target while the terminal streams elsewhere.
    var title = document.getElementById("term-title");
    if (!port) {
      if (title) title.textContent = "no device";
      unbindTerminalEl(dashTerm);
      dashBoundPort = null;
      return;
    }
    if (title) title.textContent = port + " — " + (fw || "device");
    if (dashBoundPort === port) return;
    unbindTerminalEl(dashTerm);   // release the old port before binding the new one
    dashBoundPort = port;
    bindTerminal(port, dashTerm, "[Connected to " + port + "]");
  }

  // ── OPERATE console (device select · command grid · send · activity) ─
  // Like postJSON, but a refusal keeps its status and body. The server's answer to a send says
  // whether it wants a confirmation (403) or the board is waiting at its gate prompt (409).
  function postForAnswer(url, body) {
    return fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      credentials: "same-origin",
      body: JSON.stringify(body || {}),
    }).then(function (r) {
      return r.json().then(function (data) { return { ok: r.ok, status: r.status, data: data }; });
    });
  }
  // The server decides what is dangerous and whether to ask (Settings can turn asking off). It
  // labels the command, this page shows the label, and OK resends the command confirmed.
  function sendCommand(port, command, termEl, statusEl, confirmed) {
    function report(cls, text) {
      appendLine(termEl, cls, text);
      if (statusEl) statusEl.textContent = text;
    }
    postForAnswer("/api/command", { port: port, command: command, confirm: confirmed === true })
      .then(function (res) {
        if (res.ok) {
          appendLine(termEl, "tx", "> " + command);
          if (statusEl) statusEl.textContent = "» sent: " + command;
        } else if (res.data.needs_confirm) {
          if (window.confirm(res.data.label)) sendCommand(port, command, termEl, statusEl, true);
          else report("wa", "cancelled: " + command);
        } else {
          report("er", "error: " + (res.data.error || res.status));
          if (res.data.gated) {
            appendLine(termEl, "wa", "To unlock it, select " + port + " under DEVICE ▸ Dashboard.");
            refreshSafetyState();
          }
        }
      })
      .catch(function () { report("er", "error: request failed"); });
  }
  function renderCmdGrid(groups, port, gridEl, termEl, statusEl) {
    if (!groups || !groups.length) {
      gridEl.innerHTML = '<div class="dim" style="font-size:12px">This firmware has no one-tap commands — use the raw input below.</div>';
      return;
    }
    gridEl.innerHTML = groups.map(function (g) {
      var btns = g.commands.map(function (c) {
        var dcls = c.danger ? " danger" : "";
        var badge = c.danger ? ' <span class="badge" style="background:#2a2109;color:var(--amber)">' + esc(c.danger) + "</span>" : "";
        var title = c.native ? ' title="' + esc(c.native) + '"' : "";
        return '<button class="cmdbtn' + dcls + '" data-cmd="' + esc(c.command) + '" data-danger="' +
          esc(c.danger || "") + '"' + title + ">" + esc(c.label) + badge +
          '<span class="raw">' + esc(c.command) + "</span></button>";
      }).join("");
      // g.category is now a canonical bucket (Scanning/Attack/Network/Other).
      var hcls = g.category === "Attack" ? ' class="atk"' : "";
      return '<div class="cat"><h4' + hcls + ">" + esc(g.category) + '</h4><div class="cmdgrid">' + btns + "</div></div>";
    }).join("");
    gridEl.querySelectorAll(".cmdbtn").forEach(function (b) {
      b.addEventListener("click", function () {
        sendCommand(port, b.getAttribute("data-cmd"), termEl, statusEl);
      });
    });
  }
  function initOperate() {
    var sel = document.getElementById("op-device");
    var grid = document.getElementById("op-cmdgrid");
    var termEl = document.getElementById("op-term");
    var statusEl = document.getElementById("op-status");
    var fwEl = document.getElementById("op-fw");
    var input = document.getElementById("op-input");
    var sendBtn = document.getElementById("op-send");
    if (!sel || !grid) return;

    var localDraft = null, draftBlocked = false;
    var draftEl = document.getElementById("op-target-draft");
    function showDraft() {
      draftEl.hidden = !localDraft;
      if (!localDraft) return;
      var stale = localDraft.targets.filter(function (entry) { return entry.stale; }).length;
      document.getElementById("op-target-draft-text").textContent = "Local draft for " + localDraft.port + ": " +
        localDraft.targets.length + " records" + (stale ? " · " + stale + " unavailable" : "") + ". " +
        (localDraft.available ? "Nothing sent to the device. Commands do not use this draft." : localDraft.reason);
      var records = document.getElementById("op-target-draft-records"); records.textContent = "";
      localDraft.targets.forEach(function (entry) {
        var row = document.createElement("li");
        row.textContent = (entry.record.ssid || entry.record.mac) + " · " + entry.record.target_type + " · " + entry.record.mac +
          (entry.stale ? " — unavailable: " + entry.reason : "");
        records.appendChild(row);
      });
    }
    var commandGeneration = 0;
    function loadFor(port) {
      var generation = ++commandGeneration;
      unbindTerminalEl(termEl);   // release the previously-selected device so its output can't leak here (F02)
      // Old buttons hold command closures for the previous port. Retire them immediately.
      grid.innerHTML = '<div class="dim" style="font-size:12px">Loading commands…</div>';
      if (fwEl) fwEl.textContent = "—";
      if (!port) { grid.innerHTML = '<div class="dim" style="font-size:12px">Connect a device (DEVICE ▸ Dashboard) to load its command set.</div>'; if (fwEl) fwEl.textContent = "—"; return; }
      bindTerminal(port, termEl, "[Activity — " + port + "]");
      getJSON("/api/quick-commands?port=" + encodeURIComponent(port)).then(function (data) {
        if (generation !== commandGeneration || sel.value !== port) return;
        if (fwEl) fwEl.textContent = data.firmware || "device";
        renderCmdGrid(data.groups, port, grid, termEl, statusEl);
      }).catch(function () {
        if (generation !== commandGeneration || sel.value !== port) return;
        grid.innerHTML = '<div class="er" style="font-size:12px">Could not load commands.</div>';
      });
    }
    sel.addEventListener("change", function () {
      // A manual choice is explicit; it never transfers an existing draft to that port.
      localDraft = null; draftBlocked = false; if (sendBtn) sendBtn.disabled = false; showDraft(); loadFor(sel.value);
    });
    if (sendBtn) sendBtn.addEventListener("click", function () {
      var cmd = (input.value || "").trim();
      if (!cmd || !sel.value || draftBlocked) { if (statusEl) statusEl.textContent = "select a device + type a command"; return; }
      sendCommand(sel.value, cmd, termEl, statusEl);
      input.value = "";
    });
    if (input) input.addEventListener("keydown", function (e) { if (e.key === "Enter" && sendBtn) sendBtn.click(); });

    // keep the device dropdown in sync with connected devices
    window.__opSyncDevices = function (devs) {
      var connected = devs.filter(function (d) { return d.connected; });
      var prev = sel.value;
      sel.innerHTML = connected.length
        ? connected.map(function (d) { return '<option value="' + esc(d.port) + '">' + esc(d.port) + " — " + esc(d.firmware || d.name || "device") + "</option>"; }).join("")
        : '<option value="">no connected device</option>';
      var want = localDraft ? localDraft.port : connected.some(function (d) { return d.port === prev; }) ? prev : (connected[0] ? connected[0].port : "");
      var blocked = !!localDraft && (!localDraft.available || !connected.some(function (d) { return d.port === localDraft.port; }));
      if (localDraft && !connected.some(function (d) { return d.port === localDraft.port; })) {
        var missing = document.createElement("option"); missing.value = localDraft.port;
        missing.textContent = localDraft.port + " — local draft unavailable"; sel.appendChild(missing);
      }
      sel.value = want;
      if (want !== prev || !grid.dataset.loaded || blocked !== draftBlocked) { grid.dataset.loaded = "1"; loadFor(blocked ? "" : want); }
      draftBlocked = blocked;
      if (sendBtn) sendBtn.disabled = blocked;
      showDraft();
    };
    window.__opOpenDraft = function (draft) {
      localDraft = draft; grid.dataset.loaded = ""; window.__opSyncDevices(lastDevices);
    };
    window.__opSyncDraft = function (state) {
      if (!localDraft) return;
      var current = state.drafts.find(function (draft) { return draft.port === localDraft.port; });
      if (current) localDraft = current;
      else { localDraft = null; draftBlocked = false; if (sendBtn) sendBtn.disabled = false; loadFor(""); sel.value = ""; }
      showDraft();
    };
    document.getElementById("op-target-draft-clear").addEventListener("click", function () { huntSelection.control.clearDrafts(); });
  }
  initOperate();

  // ── firmware card: how a flash ended ──
  // The final event decides the card's words. `note` is the desktop notification title.
  function flashEnding(d) {
    if (d.success === true && d.wrote === true) {
      if (d.verified === true) {
        return { text: "✔ Flashed and verified", cls: "ok", note: "Flash complete" };
      }
      return { text: "✔ Flashed", cls: "ok", note: "Flash complete" };
    }
    if (d.success === false && d.wrote === false && d.verified === false &&
        d.choose_from && d.choose_from.length) {
      return { text: "Choose the build for your board, then press Flash", cls: "", note: "Choose a build",
               choose: true };
    }
    if (d.success === false && d.wrote === false && d.verified === false) {
      return { text: "✖ Nothing was written", cls: "er", note: "Nothing was written" };
    }
    return { text: "⚠ Write may have happened. Check the board before retrying", cls: "er",
             note: "Write may have happened. Check the board before retrying" };
  }
  // Put the builds the server sent back into a firmware's picker, in the place of what it held, and
  // put the keyboard there. They are the builds for the chip the board said it is.
  function offerBuilds(select, builds) {
    select.innerHTML = "";
    var first = document.createElement("option");
    first.value = "";
    first.textContent = "Choose a build…";
    select.appendChild(first);
    builds.forEach(function (b) {
      var o = document.createElement("option");
      o.value = b.name;
      o.textContent = b.label ? b.name + " — " + b.label : b.name;
      select.appendChild(o);
    });
    select.value = "";
    select.dataset.loaded = "1";
    select.focus();
  }

  // ── DEVICE ▸ Firmware (flash, wired to /api/flash + /api/variants) ──
  function initFirmware() {
    var portsBody = document.getElementById("fw-ports");
    var portMsg = document.getElementById("fw-port-msg");
    var logEl = document.getElementById("fw-log");
    var bar = document.getElementById("fw-bar");
    if (!portsBody) return;
    var fwPort = null;

    // Firmware search + category filter over the collapsible groups (presentation only — never changes
    // what flashes). Filters rows, hides empty groups, and auto-opens groups with matches while searching.
    (function () {
      var search = document.getElementById("fw-search");
      var catSel = document.getElementById("fw-cat");
      var noMatch = document.getElementById("fw-nomatch");
      var collapseBtn = document.getElementById("fw-collapse-all");
      var rows = Array.prototype.slice.call(document.querySelectorAll(".fwrow[data-name]"));
      var groups = Array.prototype.slice.call(document.querySelectorAll(".fwgroup"));
      function syncCollapseButton() {
        if (!collapseBtn) return;
        var visibleGroups = groups.filter(function (g) { return g.style.display !== "none"; });
        var anyOpen = visibleGroups.some(function (g) { return g.open; });
        collapseBtn.textContent = anyOpen ? "Collapse all" : "Expand all";
        collapseBtn.disabled = !visibleGroups.length;
      }
      syncCollapseButton();
      if (!rows.length) return;
      groups.forEach(function (g) { g.addEventListener("toggle", syncCollapseButton); });
      function apply() {
        var q = ((search && search.value) || "").trim().toLowerCase();
        var cat = (catSel && catSel.value) || "";
        var filtering = !!(q || cat);
        var shown = 0;
        rows.forEach(function (r) {
          var ok = (!q || r.dataset.name.indexOf(q) !== -1) && (!cat || r.dataset.cat === cat);
          r.style.display = ok ? "" : "none";
          if (ok) shown++;
        });
        // Hide groups with no visible rows; while filtering, force-open the ones that still have matches.
        groups.forEach(function (g) {
          var any = Array.prototype.some.call(g.querySelectorAll(".fwrow"), function (r) {
            return r.style.display !== "none";
          });
          g.style.display = any ? "" : "none";
          if (filtering && any) g.open = true;
        });
        if (noMatch) noMatch.style.display = shown ? "none" : "";
        syncCollapseButton();
      }
      if (search) search.addEventListener("input", apply);
      if (catSel) catSel.addEventListener("change", apply);
      if (collapseBtn) collapseBtn.addEventListener("click", function () {
        var anyOpen = groups.some(function (g) { return g.open && g.style.display !== "none"; });
        groups.forEach(function (g) { g.open = !anyOpen; });
        syncCollapseButton();
      });
    })();

    window.__fwSyncPorts = function (devs) {
      replacePickerRows(portsBody, devs.length ? devs.map(function (d) {
        return devicePickerRow(d, fwPort);
      }).join("") : '<tr><td class="off">no ports — plug in a device</td></tr>');
    };
    portsBody.addEventListener("click", function (e) {
      var row = e.target.closest("tr.dev-row");
      if (!row || !row.dataset.port) return;
      fwPort = row.dataset.port;
      portsBody.querySelectorAll(".dev-row").forEach(function (r) {
        r.classList.toggle("sel", r === row);
        r.querySelector(".device-pick").setAttribute("aria-pressed", String(r === row));
      });
      if (portMsg) portMsg.textContent = "target: " + fwPort;
    });

    // lazy-load each profile's variants on first interaction. A picker that was filled with the
    // builds for the board's chip, after a flash had to ask, is left as it is.
    /** @type {NodeListOf<HTMLSelectElement>} */ (document.querySelectorAll(".fw-variant")).forEach(function (sel) {
      sel.addEventListener("focus", function () {
        if (sel.dataset.loaded) return;
        sel.dataset.loaded = "1";
        getJSON("/api/variants?profile=" + encodeURIComponent(sel.dataset.profile)).then(function (data) {
          if (!(data.variants || []).length && data.problem && sel.children[0]) {
            sel.children[0].textContent = data.problem;
          }
          (data.variants || []).forEach(function (v) {
            var o = document.createElement("option");
            o.value = v.name;
            o.textContent = v.label ? v.name + " — " + v.label : v.name;
            sel.appendChild(o);
          });
        }).catch(function () {});
      });
    });

    var statusEl = document.getElementById("fw-status");
    var pctEl = document.getElementById("fw-pct");
    var bootCallout = document.getElementById("fw-bootcallout");
    var flashWatchdog = null;   // fires if the progress stream stays silent after a flash starts
    var sawProgress = false;
    var fwFlashing = null;      // the firmware of the flash that is running, or ran last
    var lastLine = null;        // the line the flash sent last, where it stands in the log

    // esptool markers that mean "the board never entered the ROM bootloader" — the hold-BOOT case.
    var DL_MARKERS = ["failed to connect", "wrong boot mode", "no serial data received",
                      "invalid head of packet", "a fatal error occurred", "could not open",
                      "the board did not answer"];
    function isDownloadModeFail(msg) {
      var m = (msg || "").toLowerCase();
      return DL_MARKERS.some(function (k) { return m.indexOf(k) !== -1; });
    }
    // Turn a raw esptool line into a short phase label so the status reads like an SOP, not a log tail.
    function phaseOf(msg) {
      var m = (msg || "").toLowerCase();
      if (m.indexOf("connecting") !== -1) return "Connecting to the board…";
      if (m.indexOf("chip is") !== -1 || m.indexOf("detecting chip") !== -1) return "Board detected — preparing…";
      if (m.indexOf("erasing") !== -1 || m.indexOf("erase") !== -1) return "Erasing flash…";
      if (m.indexOf("writing") !== -1 || m.indexOf("wrote ") !== -1) return "Writing firmware…";
      if (m.indexOf("hash of data verified") !== -1 || m.indexOf("verify") !== -1) return "Verifying…";
      if (m.indexOf("hard resetting") !== -1 || m.indexOf("leaving") !== -1) return "Finishing up…";
      return null;   // keep the current phase for uninteresting lines
    }
    function setStatusLine(text, cls) {
      if (!statusEl) return;
      statusEl.textContent = text;
      statusEl.style.color = cls === "ok" ? "var(--green)" : cls === "er" ? "var(--red)" : "var(--tx)";
    }

    document.querySelectorAll(".fw-flash").forEach(function (btn) {
      btn.addEventListener("click", function () {
        if (!fwPort) { if (portMsg) { portMsg.textContent = "click a target port first"; portMsg.style.color = "var(--red)"; } return; }
        var profile = btn.dataset.profile;
        var vsel = document.querySelector('.fw-variant[data-profile="' + profile + '"]');
        var variant = vsel ? vsel.value : "";
        if (!window.confirm("Flash " + profile + " to " + fwPort + "?\n\nThis overwrites the device firmware and cannot be undone mid-write.")) return;
        if (bar) bar.style.width = "0";
        if (pctEl) pctEl.textContent = "";
        if (bootCallout) bootCallout.style.display = "none";
        if (logEl) { logEl.innerHTML = ""; appendLine(logEl, "p", "[Flashing " + profile + " → " + fwPort + "]"); }
        setStatusLine("Starting…", "");
        sawProgress = false;
        fwFlashing = profile;
        ensureSocket();
        postJSON("/api/flash", { port: fwPort, profile_id: profile, variant: variant })
          .then(function () {
            appendLine(logEl, "tx", "flash started…");
            // Watchdog: if the live progress stream says nothing for a while, the socket may be down —
            // tell the user instead of leaving them at a silent bar (Ace's "held BOOT, nothing popped up").
            if (flashWatchdog) clearTimeout(flashWatchdog);
            flashWatchdog = setTimeout(function () {
              if (!sawProgress) {
                setStatusLine("No response yet — the board may not be in download mode.", "er");
                if (bootCallout) bootCallout.style.display = "";
                appendLine(logEl, "er", "no progress from the flasher yet — hold BOOT and try again, or reconnect the cable.");
              }
            }, 12000);
          })
          .catch(function (err) { setStatusLine("Couldn't start the flash", "er"); appendLine(logEl, "er", "error: " + err); });
      });
    });

    // flash progress stream
    ensureSocket();
    if (socket) socket.on("flash_progress", function (d) {
      if (!d || (fwPort && d.port && d.port !== fwPort)) return;
      sawProgress = true;
      if (flashWatchdog) { clearTimeout(flashWatchdog); flashWatchdog = null; }
      if (bar && typeof d.percent === "number") bar.style.width = d.percent + "%";
      if (pctEl && typeof d.percent === "number" && !d.done) pctEl.textContent = d.percent + "%";
      if (d.message && !d.done) {
        appendLine(logEl, "rx", d.message);
        lastLine = logEl ? logEl.lastChild : null;
        var ph = phaseOf(d.message); if (ph) setStatusLine(ph, "");
        if (isDownloadModeFail(d.message) && bootCallout) bootCallout.style.display = "";
      }
      if (d.done) {
        var ending = flashEnding(d);
        // The engine says its last word as a line, and the final event says it again as the
        // reason. The log holds it once, in the colour of how the flash ended.
        if (d.message) {
          var kind = ending.cls || "rx";
          if (lastLine && lastLine.parentNode === logEl && lastLine.textContent === d.message) lastLine.className = kind;
          else appendLine(logEl, kind, d.message);
        }
        if (pctEl) pctEl.textContent = ending.cls === "ok" ? "100%" : "";
        setStatusLine(ending.text, ending.cls);
        if (ending.choose && fwFlashing) {
          var picker = document.querySelector('.fw-variant[data-profile="' + fwFlashing + '"]');
          if (picker) offerBuilds(picker, d.choose_from);
        }
        if (!d.success && bootCallout && isDownloadModeFail(d.message)) bootCallout.style.display = "";
        notifyDesktop(ending.note, (d.port || "device") + (d.message ? " — " + d.message : ""));
      }
    });
  }
  initFirmware();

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

  // ── TERMINAL view: one live terminal per connected port ────────────
  function initTerminal() {
    var listEl = document.getElementById("reform-termlist");
    var panesEl = document.getElementById("reform-termpanes");
    if (!listEl || !panesEl) return;
    var built = {};   // port -> true (pane already built)
    var activePort = null;
    var lastConnected = null;   // last device list seen (null = not synced yet)
    // ── Local host shell (only present when /api/host-shell says enabled) ──
    var HOST = "__hostshell__";
    var hostShellEnabled = false;
    var hostOpened = false;
    var hostOutEl = null;

    function selectPort(port) {
      activePort = port;
      var empty = document.getElementById("reform-term-empty");
      if (empty) empty.hidden = port !== null;
      listEl.querySelectorAll(".termrow").forEach(function (r) {
        r.classList.toggle("on", r.dataset.term === port);
        r.setAttribute("aria-pressed", String(r.dataset.term === port));
      });
      panesEl.querySelectorAll(".rterm-pane").forEach(function (p) { p.style.display = p.dataset.term === port ? "block" : "none"; });
      if (port === HOST) openHostShell();
    }
    function openHostShell() {
      if (hostOpened) return;
      hostOpened = true;
      ensureSocket();
      if (socket) socket.emit("host_shell_open", { csrf: window.CSRF_TOKEN || "" });
    }
    function buildHostPane() {
      if (built[HOST]) return;
      built[HOST] = true;
      var pane = document.createElement("div");
      pane.className = "rterm-pane"; pane.dataset.term = HOST; pane.style.display = "none";
      var head = document.createElement("div"); head.className = "between";
      head.innerHTML = '<h3 style="margin:0 0 8px"><span class="t">Local — host shell</span> <span class="dim">· this machine</span></h3>';
      var clearBtn = document.createElement("button"); clearBtn.className = "btn sm"; clearBtn.textContent = "Clear";
      var headRow = document.createElement("div"); headRow.className = "row"; headRow.appendChild(clearBtn);
      head.appendChild(headRow);
      var term = document.createElement("div"); term.className = "term termbig"; term.style.whiteSpace = "pre-wrap"; term.tabIndex = 0; term.setAttribute("aria-label", "Host shell output");
      hostOutEl = term;
      var inp = document.createElement("div"); inp.className = "terminput"; inp.style.marginTop = "8px";
      inp.innerHTML = '<span class="pr">$</span>';
      var field = document.createElement("input");
      field.className = "field mono"; field.setAttribute("aria-label", "Host command"); field.placeholder = "run a host command on this machine…";
      var btn = document.createElement("button"); btn.className = "btn"; btn.textContent = "Run";
      function doRun() {
        var cmd = field.value || "";
        if (!cmd.trim()) return;
        ensureSocket();
        if (socket) socket.emit("host_shell_input", { data: cmd + "\n", csrf: window.CSRF_TOKEN || "" });
        field.value = "";
      }
      btn.addEventListener("click", doRun);
      field.addEventListener("keydown", function (e) { if (e.key === "Enter") doRun(); });
      clearBtn.addEventListener("click", function () { if (hostOutEl) hostOutEl.textContent = ""; });
      inp.appendChild(field); inp.appendChild(btn);
      pane.appendChild(head); pane.appendChild(term); pane.appendChild(inp);
      panesEl.appendChild(pane);
    }
    function hostRowHtml() {
      return '<button type="button" class="termrow' + (activePort === HOST ? " on" : "") + '" data-term="' + HOST +
        '" data-picker-port="' + HOST + '" aria-pressed="' + (activePort === HOST) +
        '"><span class="sw" style="background:#c9d1d9"></span><span class="nm">Local (host shell)</span><span class="st">this machine</span></button>';
    }
    function renderList(connected) {
      var rows = hostShellEnabled ? hostRowHtml() : "";
      if (connected && connected.length) {
        rows += connected.map(function (d) {
          return '<button type="button" class="termrow' + (d.port === activePort ? " on" : "") + '" data-term="' + esc(d.port) +
            '" data-picker-port="' + esc(d.port) + '" aria-pressed="' + (d.port === activePort) +
            '"><span class="sw" style="background:var(--green)"></span><span class="nm">' + esc(d.port) +
            " — " + esc(d.firmware || d.name || "device") + '</span><span class="st con">● live</span></button>';
        }).join("");
      } else if (!hostShellEnabled) {
        rows += '<div class="dim" style="font-size:12px;padding:6px">no connected ports — connect a device under DEVICE ▸ Dashboard.</div>';
      }
      replacePickerRows(listEl, rows);
    }
    function buildPane(port, fw) {
      if (built[port]) return;
      built[port] = true;
      var pane = document.createElement("div");
      pane.className = "rterm-pane";
      pane.dataset.term = port;
      pane.style.display = "none";
      var head = document.createElement("div");
      head.className = "between";
      head.innerHTML = '<h3 style="margin:0 0 8px"><span class="t">' + esc(port) + "</span> <span class=\"dim\">· " + esc(fw || "serial") + "</span></h3>";
      var term = document.createElement("div");
      term.className = "term termbig";
      term.tabIndex = 0;
      term.setAttribute("aria-label", port + " serial output");
      var inp = document.createElement("div");
      inp.className = "terminput";
      inp.style.marginTop = "8px";
      inp.innerHTML = '<span class="pr">&gt;</span>';
      var field = document.createElement("input");
      field.className = "field mono";
      field.setAttribute("aria-label", "Command for " + port);
      field.placeholder = "type a raw command (danger verbs still confirm)…";
      var btn = document.createElement("button");
      btn.className = "btn";
      btn.textContent = "Send";
      function doSend() {
        var cmd = (field.value || "").trim();
        if (!cmd) return;
        sendCommand(port, cmd, term, null);
        field.value = "";
      }
      btn.addEventListener("click", doSend);
      field.addEventListener("keydown", function (e) { if (e.key === "Enter") doSend(); });
      inp.appendChild(field); inp.appendChild(btn);
      pane.appendChild(head); pane.appendChild(term); pane.appendChild(inp);
      panesEl.appendChild(pane);
      bindTerminal(port, term, "[Live terminal — " + port + "]");
    }

    window.__termSyncDevices = function (devs) {
      var connected = devs.filter(function (d) { return d.connected; });
      lastConnected = connected;
      renderList(connected);
      connected.forEach(function (d) { buildPane(d.port, d.firmware); });
      // Keep a valid selection: prefer the current one; else the first port; else the host shell.
      var stillValid = activePort === HOST ? hostShellEnabled : connected.some(function (d) { return d.port === activePort; });
      if (!stillValid) {
        if (connected.length) selectPort(connected[0].port);
        else if (hostShellEnabled) selectPort(HOST);
        else selectPort(null);
      }
    };
    listEl.addEventListener("click", function (e) {
      var r = e.target.closest(".termrow");
      if (r && r.dataset.term) selectPort(r.dataset.term);
    });

    // Host shell is opt-in + loopback-only; the probe tells us whether to offer the Local tab at all.
    getJSON("/api/host-shell").then(function (d) {
      if (!d || !d.enabled) return;
      hostShellEnabled = true;
      buildHostPane();
      ensureSocket();
      if (socket) {
        socket.on("host_shell_output", function (msg) {
          if (!msg || !hostOutEl) return;
          hostOutEl.textContent += msg.text || "";
          if (hostOutEl.textContent.length > 20000) hostOutEl.textContent = hostOutEl.textContent.slice(-20000);
          hostOutEl.scrollTop = hostOutEl.scrollHeight;
        });
      }
      renderList(lastConnected || []);            // reveal the Local row now, even before a device sync
      if (!activePort) selectPort(HOST);           // land on it if nothing else is open
    }).catch(function () { /* probe unavailable -> no Local tab, serial terminals unaffected */ });
  }
  initTerminal();

  // ── SETTINGS: live read + owner write-back to the real settings store ─────────
  // Hydrates every control from /api/settings, then Save posts the whole form back (secret-free:
  // the WiGLE token only leaves the box when the user types a NEW one). Gate status stays read-only.
  function chipOn(el) { return !!(el && el.classList.contains("on")); }
  function setChip(el, on) {
    if (!el) return;
    el.classList.toggle("on", !!on);
    el.setAttribute("aria-checked", on ? "true" : "false");
    var t = el.textContent.replace(/^[☐☑☒]︎?\s*/, "");
    el.textContent = (on ? "☑︎ " : "☐︎ ") + t;
  }
  // A stored value the list does not offer (set by hand or by an older build) gets its own option,
  // so the form shows what is stored and the user can change it. Only the current one is kept.
  function setSelect(el, val) {
    if (!el) return;
    var v = String(val), i;
    for (i = el.options.length - 1; i >= 0; i--) {
      if (el.options[i].getAttribute("data-custom")) el.remove(i);
    }
    for (i = 0; i < el.options.length; i++) {
      if ((el.options[i].value || el.options[i].text) === v) { el.selectedIndex = i; return; }
    }
    var custom = document.createElement("option");
    custom.value = v;
    custom.textContent = v + " (custom)";
    custom.setAttribute("data-custom", "1");
    el.add(custom);
    el.selectedIndex = el.options.length - 1;
  }

  function initSettings() {
    if (!document.getElementById("view-settings")) return;   // not the reform SETTINGS view

    // The Access Gate card builds and fills itself (gate_card.js). So does the Activity Log
    // card (activity_log.js).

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
    loadRemote();
    (function wirePassword() {
      var saveBtn = document.getElementById("pw-save");
      var resetBtn = document.getElementById("pw-reset");
      var status = document.getElementById("pw-status");
      function say(msg, isErr) { if (status) { status.textContent = msg; status.style.color = isErr ? "var(--red)" : "var(--dim)"; } }
      if (saveBtn) saveBtn.addEventListener("click", function () {
        var np = (document.getElementById("pw-new").value || "");
        var un = (document.getElementById("pw-user").value || "").trim();
        if (np.length < 8) { say("Password must be at least 8 characters.", true); return; }
        saveBtn.disabled = true;
        postJSON("/api/web-password", { new_password: np, username: un }).then(function (d) {
          document.getElementById("pw-new").value = "";
          say("Password saved. Use it next time you log in (this session stays open).");
          loadRemote();
          recoverSocketAfterAuthChange();   // our cookie is re-stamped; reconnect our revoked live socket
        }).catch(function (err) {
          say("Could not save: " + (typeof err === "string" ? err : "error"), true);
        }).then(function () { saveBtn.disabled = false; });
      });
      if (resetBtn) resetBtn.addEventListener("click", function () {
        if (!window.confirm("Forget the saved password? CC will fall back to CC_WEB_PASS or a one-time password on the next start.")) return;
        postJSON("/api/web-password", { reset: true }).then(function (d) {
          say(d.note || "Saved password cleared.");
          loadRemote();
          recoverSocketAfterAuthChange();   // our cookie is re-stamped; reconnect our revoked live socket
        }).catch(function (err) {
          say("Could not reset: " + (typeof err === "string" ? err : "error"), true);
        });
      });
    })();

    // Every chip is a keyboard-operable switch (WCAG 2.1.1/4.1.2); click OR Enter/Space toggles it,
    // and Save reads its state.
    ["set-updates-enabled", "set-confirm-dangerous", "set-suppress-warnings",
     "set-identify-on-connect", "set-secure-container"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.setAttribute("role", "switch");
      el.setAttribute("tabindex", "0");
      el.setAttribute("aria-checked", chipOn(el) ? "true" : "false");
      function toggleChip() {
        if (el.getAttribute("aria-disabled") === "true") return;
        setChip(el, !chipOn(el));
        markEdited();   // a toggle is an edit -> invalidate a stale saved-confirmation
      }
      el.addEventListener("click", toggleChip);
      el.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleChip(); }
      });
    });

    var statusEl = document.getElementById("set-status");
    var settingsReady = false, settingsWriting = false, settingsLoading = false, savedShown = false;
    var settingIds = ["set-serial-baud", "set-flash-baud", "set-theme", "set-wigle-token",
      "set-vault-dir", "set-updates-enabled", "set-confirm-dangerous", "set-suppress-warnings",
      "set-identify-on-connect", "set-secure-container", "set-save", "set-reset"];
    function updateSettingControls() {
      var locked = !settingsReady || settingsWriting || settingsLoading;
      settingIds.forEach(function (id) {
        var el = document.getElementById(id);
        if (!el) return;
        if (el.matches("input, select, button")) el.disabled = locked;
        if (el.getAttribute("role") === "switch") {
          el.setAttribute("aria-disabled", String(locked));
          el.setAttribute("tabindex", locked ? "-1" : "0");
        }
      });
    }
    updateSettingControls();
    function setStatus(t, err) {
      if (!statusEl) return;
      statusEl.textContent = t || "";
      statusEl.style.color = err ? "var(--red)" : "var(--dim)";
      statusEl.setAttribute("data-run-only", "false");
    }
    // A "saved ✓" / "reset to defaults ✓" confirmation is only truthful until the form changes again. Clear it
    // on the first edit so the status never shows a saved-state that no longer matches the visible form.
    function markEdited() {
      if (savedShown && statusEl.getAttribute("data-run-only") !== "true") {
        savedShown = false;
        setStatus("");
      }
    }
    ["set-serial-baud", "set-flash-baud", "set-theme", "set-vault-dir", "set-wigle-token"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) { el.addEventListener("change", markEdited); el.addEventListener("input", markEdited); }
    });

    // Check the whole response before touching any controls: every field the form shows must be
    // there with the right type. A partial response must not replace part of a user's draft or
    // leave HTML defaults looking like loaded settings. A baud is only checked to be a whole
    // number: refusing a stored one the lists do not offer would lock the form with no way to
    // repair it.
    function confirmedSettings(response) {
      function record(value) { return value && typeof value === "object" && !Array.isArray(value); }
      var s = response && response.settings;
      if (!record(response) || response.ok !== true || !record(s)) return null;
      var sections = ["serial", "flash", "interface", "updates", "safety", "security", "vault", "uploads"];
      if (!sections.every(function (name) { return record(s[name]); })) return null;
      if (!Number.isInteger(s.serial.default_baud) ||
          (s.flash.flash_baud !== null && !Number.isInteger(s.flash.flash_baud)) ||
          ["pro", "simple"].indexOf(s.interface.mode) < 0 ||
          s.interface.theme !== "dark" ||
          typeof s.updates.enabled !== "boolean" ||
          typeof s.safety.confirm_dangerous !== "boolean" ||
          typeof s.safety.suppress_all_warnings !== "boolean" ||
          typeof s.safety.identify_on_connect !== "boolean" ||
          typeof s.security.secure_container !== "boolean" ||
          typeof s.uploads.wigle_token_set !== "boolean" ||
          typeof s.vault.dir !== "string" || !s.vault.dir.trim()) return null;
      return s;
    }

    // Hydrate from the real store.
    function hydrate(s) {
      if (!s) return;
      setSelect(document.getElementById("set-serial-baud"), s.serial.default_baud);
      // null/absent flash_baud == "Auto" (use the firmware's own baud); a number is an explicit override.
      setSelect(document.getElementById("set-flash-baud"), s.flash.flash_baud == null ? "auto" : s.flash.flash_baud);
      document.getElementById("set-theme").value = s.interface.theme;
      setDepth(s.interface.mode);   // a reset or a save from another window changes the stored depth
      setChip(document.getElementById("set-updates-enabled"), s.updates.enabled);
      setChip(document.getElementById("set-confirm-dangerous"), s.safety.confirm_dangerous);
      setChip(document.getElementById("set-suppress-warnings"), s.safety.suppress_all_warnings);
      setChip(document.getElementById("set-identify-on-connect"), s.safety.identify_on_connect);
      setChip(document.getElementById("set-secure-container"), s.security.secure_container);
      var vd = document.getElementById("set-vault-dir");
      if (vd) vd.value = s.vault.dir;
      var wt = document.getElementById("set-wigle-state");
      if (wt) wt.textContent = s.uploads.wigle_token_set ? "· set" : "· not set";
      var wi = document.getElementById("set-wigle-token");
      if (wi) wi.value = "";   // never echo the token back; blank = "leave unchanged"
    }
    var retryBtn = document.getElementById("set-retry");
    function loadGeneralSettings() {
      if (settingsLoading || settingsWriting) return;
      settingsLoading = true;
      savedShown = false;
      if (retryBtn) { retryBtn.hidden = true; retryBtn.textContent = "Retry loading"; }
      updateSettingControls();
      setStatus("loading settings…");
      getJSON("/api/settings").then(function (r) {
        var confirmed = confirmedSettings(r);
        if (!confirmed) throw new Error("settings unavailable");
        hydrate(confirmed);
        settingsReady = true;
        setStatus(r.problem ? "Settings problem. " + r.problem : "", !!r.problem);
      }).catch(function () {
        settingsReady = false;
        setStatus("could not load settings — retry before saving", true);
        if (retryBtn) retryBtn.hidden = false;
      }).then(function () {
        settingsLoading = false;
        updateSettingControls();
      });
    }
    if (retryBtn) retryBtn.addEventListener("click", loadGeneralSettings);
    loadGeneralSettings();

    // Gather the form into the /api/settings shape.
    function gather() {
      var tok = document.getElementById("set-wigle-token");
      var body = {
        serial: { default_baud: parseInt(valOf("set-serial-baud"), 10) },
        flash: {
          // "auto" -> null (use the firmware's own baud); a number -> explicit override.
          flash_baud: valOf("set-flash-baud") === "auto" ? null : parseInt(valOf("set-flash-baud"), 10),
        },
        interface: { theme: valOf("set-theme") },
        updates: { enabled: chipOn(document.getElementById("set-updates-enabled")) },
        safety: {
          confirm_dangerous: chipOn(document.getElementById("set-confirm-dangerous")),
          suppress_all_warnings: chipOn(document.getElementById("set-suppress-warnings")),
          identify_on_connect: chipOn(document.getElementById("set-identify-on-connect")),
        },
        security: { secure_container: chipOn(document.getElementById("set-secure-container")) },
        vault: { dir: valOf("set-vault-dir") },
      };
      // Only send the token when the user typed a new one (blank field = leave the stored one alone).
      if (tok && tok.value.trim()) body.uploads = { wigle_token: tok.value.trim() };
      return body;
    }
    function valOf(id) { var el = document.getElementById(id); return el ? (el.value || "") : ""; }

    var saveBtn = document.getElementById("set-save");
    if (saveBtn) saveBtn.addEventListener("click", function () {
      if (!settingsReady || settingsWriting || settingsLoading) return;
      settingsWriting = true;
      savedShown = false;
      updateSettingControls();
      setStatus("saving…");
      postJSON("/api/settings", gather()).then(function (r) {
        var confirmed = confirmedSettings(r);
        if (!confirmed) {
          setStatus("could not confirm saved settings — your edits are unchanged; reload to check", true);
          if (retryBtn) { retryBtn.textContent = "Reload saved settings"; retryBtn.hidden = false; }
          return;
        }
        hydrate(confirmed);
        settingsWriteFeedback(r, "saved ✓");
        savedShown = !r.run_only;
      }).catch(function (err) {
        // The server explains a rejected folder. Any other failure has no detail to show.
        setStatus(typeof err === "string" ? err :
          "Save failed. Your edits are still here. Check the values and try again.", true);
      })
        .then(function () { settingsWriting = false; updateSettingControls(); });
    });

    var resetBtn = document.getElementById("set-reset");
    if (resetBtn) resetBtn.addEventListener("click", function () {
      if (!settingsReady || settingsWriting || settingsLoading) return;
      if (!window.confirm("Reset settings to defaults? This removes saved WiGLE token, WDG Wars token, RuView address and RuView token, Nmap path, custom vault location, BlueJammer control-map path, saved choices, and extra saved settings. Pointed-to files and remote recordings remain. A token or key without a separate copy may not be recoverable.")) return;
      settingsWriting = true;
      savedShown = false;
      updateSettingControls();
      setStatus("resetting…");
      postJSON("/api/settings", { reset: true }).then(function (r) {
        var confirmed = confirmedSettings(r);
        if (!confirmed || r.reset !== true || !Array.isArray(r.removed) || r.removed.length > 64 ||
            !r.removed.every(function (name) { return typeof name === "string"; }) ||
            !Number.isInteger(r.removed_more) || r.removed_more < 0) {
          setStatus("could not confirm reset — your edits are unchanged; reload to check", true);
          if (retryBtn) { retryBtn.textContent = "Reload saved settings"; retryBtn.hidden = false; }
          return;
        }
        hydrate(confirmed);
        var details = r.removed.length ? "Fields reset or removed: " + r.removed.join(", ") :
          "No saved fields changed";
        if (r.removed_more) details += ", and " + r.removed_more + " more fields";
        details += ".";
        if (r.run_only) {
          setStatus("Settings reset for this run. " + details +
            " The reset holds only until the app closes; the saved file was not changed. " +
            (typeof r.problem === "string" ? r.problem : ""), true);
          statusEl.setAttribute("data-run-only", "true");
        } else {
          settingsWriteFeedback(r, "Settings reset. " + details);
        }
        savedShown = !r.run_only;
      }).catch(function () { setStatus("reset failed", true); })
        .then(function () { settingsWriting = false; updateSettingControls(); });
    });

    // Updates card — one current client request; aborting it does not stop server work.
    var updStatus = document.getElementById("set-update-status");
    var checkBtn = document.getElementById("set-check-now");
    function updateRequest(url, method, signal) {
      var options = { method: method, signal: signal, credentials: "same-origin", cache: "no-store",
        redirect: "error", headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" } };
      if (method === "POST") { options.headers["Content-Type"] = "application/json"; options.body = "{}"; }
      return fetch(url, options).then(function (response) {
        if (!response.ok) throw new Error("Update request failed");
        return response.json();
      });
    }
    if (updStatus && checkBtn) {
      var updatesTransport = window.CCUpdatesTransport.create({
        fetch: window.fetch.bind(window),
        csrfToken: function () { return window.CSRF_TOKEN || ""; }
      });
      var updatesCard = window.CCUpdatesCard.create({
        getVersion: function (signal) { return updateRequest("/api/version", "GET", signal); },
        check: function (signal) { return updatesTransport.check(signal); },
        onState: function (state) {
          checkBtn.disabled = state.busy;
          checkBtn.setAttribute("aria-busy", String(state.busy));
          var line = window.CCUpdatesCard.describe(state);
          updStatus.textContent = line.text;
          if (line.link) {
            var link = document.createElement("a");
            link.href = line.link.url;
            link.textContent = line.link.text;
            link.target = "_blank";
            link.rel = "noopener";
            updStatus.appendChild(link);
          }
        }
      });
      checkBtn.addEventListener("click", function () { updatesCard.check(); });
      window.addEventListener("pagehide", function () { updatesCard.suspend(); });
      window.addEventListener("pageshow", function () { updatesCard.resume(); });
      updatesCard.start();
    }
  }
  initSettings();

  // OPERATE Macros card: the list, playing, recording and the editor are macro_editor.js. This
  // hands it the card's own elements and what it needs from the rest of the page.
  function initMacros() {
    var root = document.getElementById("macro-editor-root");
    if (!root || !window.CCMacroEditor) return;
    var editor = window.CCMacroEditor.mount(document, root, {
      fetch: window.fetch.bind(window),
      csrf: function () { return window.CSRF_TOKEN || ""; },
      parts: {
        body: document.getElementById("macros-body"),
        count: document.getElementById("macros-count"),
        device: document.getElementById("macro-device"),
        consent: document.getElementById("macro-consent"),
        stop: document.getElementById("macro-stop"),
        tools: document.getElementById("macro-tools"),
        status: document.getElementById("macro-status"),
      },
      socket: ensureSocket(),
      onGated: refreshSafetyState,
      notify: notifyDesktop,
    });
    window.__macroSyncDevices = editor.setDevices;
    // The list is read when the Macros tab is first opened. Listing an encrypted macro costs
    // a key derivation, and a page that never shows the tab should not pay for it.
    whenFirstShown(document.getElementById("subpanel-operate-macros"), editor.load);
  }
  initMacros();

  // A rule armed, disarmed or removed in any tab moves the SAFE lamp here at once.
  (function () {
    var s = ensureSocket();
    if (s) s.on("safety_changed", refreshSafetyState);
  })();

  // OPERATE ▸ Broadcast — one command → many checked devices. Offensive
  // commands are gated by the "authorized use" chip + a server-side re-check; recon fans out freely.
  function initBroadcast() {
    var list = document.getElementById("bc-devices");
    var input = document.getElementById("bc-input");
    var sendBtn = document.getElementById("bc-send");
    var consent = document.getElementById("bc-consent");
    var statusEl = document.getElementById("bc-status");
    var resultsEl = document.getElementById("bc-results");
    if (!list || !sendBtn) return;

    function setStatus(t, err) {
      if (!statusEl) return;
      statusEl.textContent = t || "";
      statusEl.style.color = err ? "var(--red)" : "var(--dim)";
    }

    // Re-render the device checklist, preserving which ports were already checked.
    window.__bcSyncDevices = function (devs) {
      var checked = {};
      list.querySelectorAll('input[type="checkbox"]:checked').forEach(function (cb) {
        checked[cb.value] = true;
      });
      var connected = (devs || []).filter(function (d) { return d.connected; });
      if (!connected.length) {
        list.innerHTML = '<span class="dim" style="font-size:12px">no connected devices — connect some in DEVICE ▸ Dashboard</span>';
        return;
      }
      list.innerHTML = connected.map(function (d) {
        var on = checked[d.port] ? " checked" : "";
        return '<label class="chip"><input type="checkbox" value="' + esc(d.port) + '"' + on +
          ' style="vertical-align:-1px"> ' + esc(d.port) + " — " +
          esc(d.firmware || d.name || "device") + "</label>";
      }).join("");
    };

    function selectedPorts() {
      return Array.prototype.map.call(
        list.querySelectorAll('input[type="checkbox"]:checked'),
        function (cb) { return cb.value; }
      );
    }

    sendBtn.addEventListener("click", function () {
      var cmd = (input.value || "").trim();
      var ports = selectedPorts();
      if (!cmd) { setStatus("type a command to broadcast", true); return; }
      if (!ports.length) { setStatus("check at least one device", true); return; }
      if (!window.confirm("Broadcast to " + ports.length + " device(s):\n\n" + cmd + "\n\nProceed?")) return;
      setStatus("broadcasting to " + ports.length + " device(s)…");
      if (resultsEl) resultsEl.innerHTML = "";
      postJSON("/api/broadcast", { command: cmd, ports: ports, consent: !!(consent && consent.checked) })
        .then(function (r) {
          setStatus("sent to " + r.sent + " · failed " + r.failed +
            (r.offensive ? " · flagged transmitting" : ""));
          if (resultsEl) {
            resultsEl.innerHTML = (r.results || []).map(function (x) {
              var ok = x.status === "sent";
              return "<tr><td class='mono'>" + esc(x.port) + "</td><td class='" +
                (ok ? "con" : "off") + "'>" + esc(ok ? "sent" : (x.error || "failed")) + "</td></tr>";
            }).join("");
          }
        })
        .catch(function (err) {
          // postJSON rejects with the server's `error` string (e.g. the offensive-gate 403), else a status.
          setStatus(typeof err === "string" ? err : "broadcast refused (" + err + ")", true);
        });
    });
    if (input) input.addEventListener("keydown", function (e) { if (e.key === "Enter") sendBtn.click(); });
  }
  initBroadcast();

  // Cross-Comm live event stream (stream half) — read-only fan-out of the bus events the app
  // already emits (target_discovered / device connect+disconnect). The auto-routing RULES half stays
  // deferred (a rule can auto-fire an offensive command — that needs its own consent/gating pass).
  function initCrossCommStream() {
    var el = document.getElementById("xc-stream");
    if (!el) return;
    var s = ensureSocket();
    if (!s) return;
    var first = true;
    function line(cls, text) {
      if (first) { el.innerHTML = ""; first = false; }
      appendLine(el, cls, text);
    }
    s.on("target_discovered", function (t) {
      t = t || {};
      line("rx", "[target] " + (t.target_type || "?") + " " + (t.ssid || t.mac || "?") +
        (t.rssi != null ? " rssi=" + t.rssi : ""));
    });
    s.on("device_connected", function (d) { line("ok", "[device] connected " + ((d || {}).port || "?")); });
    s.on("device_disconnected", function (d) { line("wa", "[device] disconnected " + ((d || {}).port || "?")); });
  }
  initCrossCommStream();

  // Cross-Comm auto-routing rules (rules half) — offensive rules are consent-gated on add AND
  // land disabled; arming (enabling) an offensive rule is a second consent-gated act. Mirrors the
  // server gates so the UI can't imply an offensive rule is live without the operator arming it.
  function initRules() {
    var listEl = document.getElementById("xc-rules");
    var addBtn = document.getElementById("rule-add");
    var msg = document.getElementById("rule-msg");
    var portSel = document.getElementById("rule-port");
    if (!listEl || !addBtn) return;
    function setMsg(t, err) { if (msg) { msg.textContent = t || ""; msg.style.color = err ? "var(--red)" : "var(--dim)"; } }

    function refresh() {
      getJSON("/api/rules").then(function (rules) {
        if (!rules.length) { listEl.innerHTML = '<div class="dim" style="font-size:11px">no rules</div>'; return; }
        listEl.innerHTML = "";
        rules.forEach(function (r) {
          var row = document.createElement("div");
          row.className = "between";
          row.style.cssText = "font-size:11px;padding:3px 0;border-bottom:1px solid var(--bd2)";
          var badge = r.offensive ? ' <span class="badge" style="background:#2b1416;color:var(--red)">offensive</span>' : "";
          var state = r.enabled ? '<span class="con">● armed</span>' : '<span class="dim">○ disabled</span>';
          row.innerHTML = "<span>" + esc(r.name) + badge + ' <span class="dim mono">' + esc(r.command_template) +
            " → " + esc(r.device_port) + "</span></span>";
          var ctrl = document.createElement("span");
          ctrl.style.cssText = "display:flex;gap:6px;align-items:center;white-space:nowrap";
          var toggle = document.createElement("button");
          toggle.className = "btn sm";
          toggle.innerHTML = r.enabled ? "Disable" : "Enable";
          toggle.addEventListener("click", function () {
            var body = { name: r.name, enabled: !r.enabled };
            if (!r.enabled && r.offensive) {
              if (!window.confirm("Arm the offensive rule “" + r.name + "”?\n\nIt will auto-fire “" +
                r.command_template + "” on every matching target until disabled.")) return;
              body.consent = true;
            }
            postJSON("/api/rules/toggle", body).then(refresh).catch(function (e) { setMsg(e, true); });
          });
          var rm = document.createElement("button");
          rm.className = "btn sm danger";
          rm.textContent = "×";
          rm.addEventListener("click", function () {
            postJSON("/api/rules/remove", { name: r.name }).then(refresh).catch(function () {});
          });
          ctrl.innerHTML = state + " ";
          ctrl.appendChild(toggle); ctrl.appendChild(rm);
          row.appendChild(ctrl);
          listEl.appendChild(row);
        });
      }).catch(function () { listEl.innerHTML = '<div class="dim" style="font-size:11px">rules unavailable</div>'; });
    }

    addBtn.addEventListener("click", function () {
      var name = (document.getElementById("rule-name").value || "").trim();
      var cmd = (document.getElementById("rule-cmd").value || "").trim();
      var port = portSel ? portSel.value : "";
      var consent = document.getElementById("rule-consent");
      if (!name || !cmd || !port) { setMsg("name, device + command required", true); return; }
      var body = {
        name: name, command_template: cmd, device_port: port,
        ssid_pattern: (document.getElementById("rule-ssid").value || "").trim(),
        consent: !!(consent && consent.checked),
      };
      postJSON("/api/rules", body).then(function (res) {
        setMsg(res.offensive && !res.enabled ? "added (offensive → disabled; Enable to arm)" : "added");
        document.getElementById("rule-name").value = "";
        document.getElementById("rule-cmd").value = "";
        refresh();
      }).catch(function (e) { setMsg(typeof e === "string" ? e : "add failed", true); });
    });

    window.__rulesSyncDevices = function (devs) {
      if (!portSel) return;
      var connected = devs.filter(function (d) { return d.connected; });
      var prev = portSel.value;
      portSel.innerHTML = '<option value="">device</option>' + connected.map(function (d) {
        return '<option value="' + esc(d.port) + '">' + esc(d.port) + "</option>";
      }).join("");
      if (connected.some(function (d) { return d.port === prev; })) portSel.value = prev;
    };
    refresh();
    window.__ccRefreshRules = refresh;
  }
  initRules();

  // Software-OS tab: live OS catalog + live REMOVABLE-drive detection. The destructive write (erases a
  // whole drive) is owner-gated, so Flash hands over the exact reviewed host command rather than firing
  // an unvetted web drive-erase — honest, not a dead button, not an irreversible action taken blind.
  function initSoftwareOS() {
    var osSel = document.getElementById("os-select");
    var drvSel = document.getElementById("os-drive");
    var desc = document.getElementById("os-desc");
    var log = document.getElementById("os-log");
    var flash = document.getElementById("os-flash");
    var rescan = document.getElementById("os-rescan");
    var count = document.getElementById("os-count");
    if (!osSel || !drvSel) return;
    var images = [];
    function human(sz) { return sz ? (sz / 1e9).toFixed(1) + " GB" : "?"; }

    getJSON("/api/os/images").then(function (imgs) {
      images = imgs || [];
      if (count) count.textContent = images.length + " images";
      osSel.innerHTML = images.length
        ? images.map(function (i) { return '<option value="' + esc(i.id) + '">' + esc(i.name) + " [" + esc(i.category) + "]</option>"; }).join("")
        : '<option value="">catalog unavailable</option>';
      updateDesc();
    }).catch(function () { osSel.innerHTML = '<option value="">catalog unavailable</option>'; });

    function updateDesc() {
      var img = images.filter(function (i) { return i.id === osSel.value; })[0];
      if (desc && img) desc.textContent = (img.description || "") + " — SHA-256 verified (plus OpenPGP when the signing key is available) before writing.";
    }
    osSel.addEventListener("change", updateDesc);

    function loadDrives() {
      drvSel.innerHTML = '<option value="">scanning…</option>';
      getJSON("/api/os/drives").then(function (drives) {
        drvSel.innerHTML = drives.length
          ? drives.map(function (d) { return '<option value="' + esc(d.device) + '">' + esc(d.device) + "  " + esc(d.name || "") + "  " + human(d.size) + "</option>"; }).join("")
          : '<option value="">no removable drives detected</option>';
      }).catch(function () { drvSel.innerHTML = '<option value="">drive scan unavailable</option>'; });
    }
    // The scan starts PowerShell on Windows, so it waits until the Software OS tab is opened.
    whenFirstShown(document.getElementById("subpanel-device-sw"), loadDrives);
    if (rescan) rescan.addEventListener("click", function (e) { e.preventDefault(); loadDrives(); });

    if (flash) flash.addEventListener("click", function () {
      var id = osSel.value, dev = drvSel.value;
      if (log) {
        log.innerHTML = "";
        if (log._ccPane) log._ccPane.clearEvicted();   // user cleared this pane -> reset the eviction notice now, without waiting for the next line
        if (!id || !dev) {
          appendLine(log, "er", "Pick an OS and a removable drive first.");
          return;
        }
        appendLine(log, "wa", "Writing an OS erases the ENTIRE drive — this is owner-gated in the web UI.");
        appendLine(log, "p", "Run this on the host (it verifies SHA-256 + OpenPGP, then writes):");
        appendLine(log, "tx", "cyber-controller --flash-os " + id + " --target " + dev);
        appendLine(log, "p", "Add --yes to skip the confirm. Only removable drives are ever accepted.");
      }
    });
  }
  initSoftwareOS();

  // HUNT Tail Detect — live follower/persistence table from /api/tails (fed by the pool's BLE +
  // client discoveries). Awareness-only; empty until a device reappears across windows.
  function refreshTails() {
    var body = document.getElementById("tail-rows");
    var summary = document.getElementById("tail-summary");
    if (!body) return;
    getJSON("/api/tails").then(function (hits) {
      if (summary) {
        summary.textContent = hits.length
          ? hits.length + (hits.length === 1 ? " device keeps reappearing" : " devices keep reappearing")
          : "none reappearing";
        summary.style.color = hits.length ? "var(--orange)" : "var(--dim)";
      }
      body.innerHTML = hits.length ? hits.map(function (h) {
        var col = h.persistence >= 0.9 ? "var(--red)" : (h.persistence >= 0.7 ? "var(--orange)" : "var(--amber)");
        return '<tr><td class="mono">' + esc(h.device) + "</td><td>" + esc(h.label || "—") +
          '</td><td class="r" style="color:' + col + '">' + h.persistence.toFixed(2) +
          '</td><td class="r">' + esc(h.windows) + "</td></tr>";
      }).join("") : '<tr><td class="off" colspan="4">no persistent followers — a device must reappear across time windows to flag</td></tr>';
    }).catch(function () {});
  }
  window.__ccRefreshTails = refreshTails;
  refreshTails();

  // ── CRACK: live engine detection + optional-tool fetch (the RUN stays consent-gated) ─
  var crackJobPanel = null;
  function crackToolRow(a) {
    var mark = a.present ? "✓" : "✗";
    var col = a.present ? "var(--green)" : "var(--dim)";
    var where = a.present ? (a.source === "PATH" ? "on PATH" : (a.source === "installed" ? "installed" : "ready")) : "not installed";
    var btn = (!a.present && a.can_autofetch) ? '<button class="btn sm" data-install="' + esc(a.tool) + '">Install</button>' : "";
    return '<div class="crack-tool-row">' +
      '<span style="color:' + col + '">' + mark + " " + esc(a.tool) + " · " + where + "</span>" +
      '<span class="dim crack-tool-guidance">' + esc(a.guidance || "") + "</span>" + btn + "</div>";
  }
  function renderCrackPanel(panel) {
    var avail = panel.__avail || [];
    var packs = panel.__packs || [];
    var dfn = panel.__defender || {};
    var html = '<div class="dim" style="font-size:11px;margin-bottom:4px">Optional engines. The built-in engine needs none of these. Bundled tools can be enabled offline; other tools need a compatible download.</div>';
    // Windows Defender flags these standard tools as PUA — offer the one-time folder exclusion up front.
    if (dfn.is_windows && dfn.pua_on) {
      html +=
        '<div class="dim" style="font-size:11px;margin:4px 0">Windows Defender flags these standard tools as PUA and deletes them unless you add a one-time exclusion for CC\'s tools folder (that folder only). Prefer not to? The native cracker already does the job.</div>' +
        '<div class="row" style="align-items:center;gap:6px;margin:4px 0">' +
        '<input class="field mono" id="crack-excl-cmd" readonly style="flex:1;font-size:10.5px" value="' + esc(dfn.exclusion_command || "") + '">' +
        '<button class="btn sm" id="crack-excl-copy">Copy</button>' +
        '<button class="btn sm" id="crack-excl-add">Add exclusion (admin)</button></div>';
    }
    // Bundled packs — Enable unpacks the encrypted pack (offline). The design path, no vendor fetch.
    packs.forEach(function (p) {
      html += '<div class="row" style="align-items:center;margin:4px 0;font-size:11px">' +
        '<span style="flex:1"><b>' + esc(p.tool) + '</b> ' + esc(p.version) + ' &#8212; bundled, encrypted, no download. Enable to unpack it and use its full CLI.</span>' +
        '<button class="btn sm" data-enable="' + esc(p.name) + '">Enable</button></div>';
    });
    // Detected tools + guidance for anything without a bundled pack.
    avail.forEach(function (a) {
      var hasPack = packs.some(function (p) { return p.tool === a.tool; });
      if (a.present) {
        html += '<div class="row" style="font-size:11px;margin:3px 0"><span style="color:var(--green)">&#10003; ' + esc(a.tool) + ' detected' + (a.source ? " (" + esc(a.source) + ")" : "") + ' &#8212; usable as-is</span></div>';
      } else if (!hasPack) {
        html += crackToolRow(a);
      }
    });
    html += '<div id="crack-panel-msg" class="dim" style="font-size:11px;margin-top:6px"></div>';
    panel.innerHTML = html;
    var msg = panel.querySelector("#crack-panel-msg");
    function setMsg(color, text) { if (msg) { msg.style.color = color; msg.textContent = text; } }

    // One controller survives inventory refresh, collapse and tab changes.
    panel.querySelectorAll("button[data-enable]").forEach(function (b) {
      b.addEventListener("click", function () {
        if (crackJobPanel) void crackJobPanel.start(b.getAttribute("data-enable"));
        else setMsg("var(--amber)", "Tool progress controls could not load. Reload the page before installing.");
      });
    });

    // Defender exclusion: copy the command, or one-click elevated add.
    var copyBtn = panel.querySelector("#crack-excl-copy");
    if (copyBtn) copyBtn.addEventListener("click", function () {
      var f = panel.querySelector("#crack-excl-cmd");
      if (f) { f.select(); try { document.execCommand("copy"); } catch (e) {} }
      setMsg("var(--dim)", "exclusion command copied");
    });
    var addBtn = panel.querySelector("#crack-excl-add");
    if (addBtn) addBtn.addEventListener("click", function () {
      addBtn.disabled = true;
      setMsg("var(--dim)", "Requesting an elevated exclusion - approve the UAC prompt...");
      postJSON("/api/crack/defender-exclusion", {}).then(function (res) {
        addBtn.disabled = false;
        setMsg(res.ok ? "var(--green)" : "var(--amber)", res.ok ? "✓ exclusion added - now Enable a tool" : "not added (declined/failed) - run the command manually");
      }).catch(function () { addBtn.disabled = false; setMsg("var(--amber)", "exclusion request failed - run the command manually"); });
    });

    // Network downloads share the owned progress/cancel/recovery controller with bundled tools.
    panel.querySelectorAll("button[data-install]").forEach(function (b) {
      b.addEventListener("click", function () {
        var tool = b.getAttribute("data-install");
        if (crackJobPanel) void crackJobPanel.startDownload(tool);
        else setMsg("var(--amber)", "Tool progress controls could not load. Reload the page before installing.");
      });
    });
    if (crackJobPanel) crackJobPanel.refreshControls();
  }
  function initCrack() {
    var eng = document.getElementById("crack-engine");
    var foot = document.getElementById("crack-tools");
    if (!eng || !foot) return;
    getJSON("/api/crack-tools").then(function (d) {
      var backends = d.backends || [];
      var labels = { native: "Built-in native cracker", hashcat: "hashcat (GPU)", aircrack: "aircrack-ng (CPU)" };
      eng.innerHTML = backends.map(function (b) { return '<option value="' + esc(b) + '">' + esc(labels[b] || b) + "</option>"; }).join("");
      foot.innerHTML = (d.tools || []).map(function (t) {
        var mark = t.present ? "✓" : "✗";
        var col = t.present ? "var(--green)" : "var(--dim)";
        return '<span style="color:' + col + '">' + mark + " " + esc(t.name) + (t.present && t.version ? " " + esc(t.version.split(" ")[0]) : "") + "</span>";
      }).join(" · ") || "native ready";
      var panel = document.getElementById("crack-tools-panel");
      if (panel) { panel.__avail = d.availability || []; panel.__packs = d.packs || []; panel.__defender = d.defender || {}; if (!panel.hidden) renderCrackPanel(panel); }
    }).catch(function () { foot.textContent = "engine detection unavailable"; });
  }
  (function wireCrack() {
    var getBtn = document.getElementById("crack-get-tools");
    var reBtn = document.getElementById("crack-recheck");
    var panel = document.getElementById("crack-tools-panel");
    if (window.CCToolJobPanel) crackJobPanel = window.CCToolJobPanel.mount({
      element: document.getElementById("crack-tool-job"), inventory: panel, onComplete: initCrack,
    });
    if (getBtn && panel) getBtn.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      if (!panel.hidden) renderCrackPanel(panel);
    });
    if (reBtn) reBtn.addEventListener("click", function () { initCrack(); });
    // Detection probes tool versions and asks PowerShell about Defender, so it waits for the view.
    whenFirstShown(document.getElementById("view-crack"), initCrack);
  })();

  // ── DEVICE ▸ Flipper Zero: qFlipper provisioning + device-management ops ──
  function flipperLog(text, isErr) {
    var pre = document.getElementById("flipper-log");
    if (!pre) return;
    pre.style.display = "block";
    pre.textContent = text || "";
    pre.style.color = isErr ? "var(--red)" : "";
  }
  function renderFlipper(d) {
    var body = document.getElementById("flipper-body");
    var status = document.getElementById("flipper-status");
    if (!body) return;
    if (status) status.textContent = d.present ? ("qFlipper " + (d.source || "ready")) : "qFlipper not installed";
    var html = "";
    if (!d.present) {
      html += '<div class="card2">CC drives the headless qFlipper to flash Flipper firmware and manage the device. It is not bundled into the installer — install it once and CC keeps it in its tools folder.</div>';
      if (d.can_provision) {
        html += '<button class="btn acc" data-flip="install" style="margin-top:8px">Get qFlipper</button>';
      } else {
        html += '<div class="card2" style="margin-top:8px">On this OS, install qFlipper from flipperzero.one/update — CC will then find it on PATH.</div>';
      }
    } else {
      html += '<div class="kv mono muted">cli: ' + esc(d.cli || "") + "</div>";
      html += '<div class="row" style="margin-top:8px;gap:6px;flex-wrap:wrap">';
      (d.control_ops || []).forEach(function (op) {
        var cls = op.destructive ? "btn danger" : "btn";
        html += '<button class="' + cls + '" data-flip="op" data-op="' + esc(op.op) +
          '" data-destructive="' + (op.destructive ? 1 : 0) + '" title="' + esc(op.help) + '">' + esc(op.label) + "</button>";
      });
      html += "</div>";
      html += '<div class="card2" style="margin-top:6px">qFlipper-cli finds the Flipper over USB — no COM port needed. Live serial control (SubGHz / NFC / RFID / IR / GPIO) is under Operate &amp; Terminal.</div>';
    }
    body.innerHTML = html;
  }
  function initFlipper() {
    if (!document.getElementById("flipper-body")) return;
    getJSON("/api/qflipper").then(renderFlipper).catch(function () {
      var b = document.getElementById("flipper-body");
      if (b) b.textContent = "qFlipper status unavailable";
    });
  }
  (function wireFlipper() {
    var card = document.getElementById("flipper-card");
    if (!card) return;
    card.addEventListener("click", function (e) {
      var btn = e.target.closest("[data-flip]");
      if (!btn) return;
      var kind = btn.getAttribute("data-flip");
      if (kind === "install") {
        e.preventDefault();
        btn.disabled = true;
        btn.textContent = "Downloading qFlipper…";
        flipperLog("Downloading + verifying qFlipper (~65 MB)… this runs once.");
        postJSON("/api/qflipper/install", {}).then(function (d) {
          flipperLog((d.log || []).join("\n") + "\nqFlipper ready.");
          initFlipper();
        }).catch(function (err) {
          flipperLog("Install failed: " + (typeof err === "string" ? err : JSON.stringify(err)), true);
          btn.disabled = false;
          btn.textContent = "Get qFlipper";
        });
      } else if (kind === "op") {
        e.preventDefault();
        var op = btn.getAttribute("data-op");
        var destructive = btn.getAttribute("data-destructive") === "1";
        var reqBody = { op: op };
        if (op === "backup" || op === "restore") {
          var p = window.prompt(op === "backup" ? "Backup the Flipper's internal storage to which folder on this PC?" : "Restore from which folder on this PC?", "");
          if (!p) return;
          reqBody.path = p;
        }
        if (destructive || op === "update") {
          var warn = btn.getAttribute("title") || "This affects the Flipper.";
          if (!window.confirm(warn + "\n\nProceed?")) return;
          reqBody.confirm = true;
        }
        flipperLog("Running " + op + " … (watch the Flipper screen for prompts)");
        postJSON("/api/qflipper/control", reqBody).then(function (d) {
          flipperLog((d.log || []).join("\n") + "\n" + (d.ok ? (op + " complete.") : (op + " failed (rc " + d.rc + ").")), !d.ok);
        }).catch(function (err) {
          flipperLog(op + " failed: " + (typeof err === "string" ? err : JSON.stringify(err)), true);
        });
      }
    });
    initFlipper();
  })();

  // ── OPERATE ▸ Antenna: wavelength + element lengths from a frequency (pure math) ──
  (function wireAntenna() {
    var btn = document.getElementById("ant-calc");
    if (!btn) return;
    var out = document.getElementById("ant-result");
    function calc() {
      var freq = (document.getElementById("ant-freq").value || "").trim();
      var unit = document.getElementById("ant-unit").value;
      var vf = (document.getElementById("ant-vf").value || "1.0").trim();
      if (!freq) { out.innerHTML = '<div class="card2">Enter a frequency first.</div>'; return; }
      var q = "/api/antenna?freq=" + encodeURIComponent(freq) + "&unit=" + encodeURIComponent(unit) + "&vf=" + encodeURIComponent(vf);
      out.innerHTML = '<div class="card2">calculating…</div>';
      getJSON(q).then(function (d) {
        var band = d.band ? " · " + esc(d.band) : "";
        var wl = d.wavelength;
        var rows = Object.keys(d.elements).map(function (k) {
          var e = d.elements[k];
          return "<tr><td>" + esc(e.label) + '</td><td class="mono r">' + e.cm + ' cm</td><td class="mono r">' + e.in + ' in</td><td class="mono r">' + e.mm + " mm</td></tr>";
        }).join("");
        var notes = (d.notes || []).map(function (n) { return "<li>" + esc(n) + "</li>"; }).join("");
        out.innerHTML =
          '<div class="kv mono" style="margin-bottom:6px">' + esc(d.freq_label) + band + " · λ = " + wl.cm + " cm / " + wl.in + " in" + (d.velocity_factor !== 1 ? (" · VF " + d.velocity_factor) : "") + "</div>" +
          '<table><thead><tr><th>Element</th><th class="r">metric</th><th class="r">inch</th><th class="r">mm</th></tr></thead><tbody>' + rows + "</tbody></table>" +
          (notes ? ('<ul class="footnote" style="margin-top:8px;padding-left:16px">' + notes + "</ul>") : "");
      }).catch(function (err) {
        out.innerHTML = '<div class="card2" style="color:var(--red)">' + esc(typeof err === "string" ? err : "calculation failed") + "</div>";
      });
    }
    btn.addEventListener("click", calc);
    var f = document.getElementById("ant-freq");
    if (f) f.addEventListener("keydown", function (e) { if (e.key === "Enter") calc(); });
  })();

  // ── DEVICE ▸ Orbic / rayhunter (IMSI-catcher / cell-site-simulator detector) ──
  function orbicLog(text, isErr) {
    var p = document.getElementById("orbic-log");
    if (!p) return;
    p.style.display = "block";
    p.textContent = text || "";
    p.style.color = isErr ? "var(--red)" : "";
  }
  function renderOrbic(d) {
    var body = document.getElementById("orbic-body");
    var status = document.getElementById("orbic-status");
    if (!body) return;
    var st = d.status || {}, cf = d.conflict || {};
    if (status) status.textContent = st.running ? ("running v" + (st.version || "?")) : (st.reachable ? "reachable" : "IMSI-catcher detector");
    var html = "";
    if (st.running) {
      html += '<div class="kv mono" style="color:var(--green)">rayhunter ' + esc(st.version || "") + ' running · <a href="' + esc(st.url) + '" target="_blank" rel="noopener" style="color:var(--acc)">open dashboard</a> · <button class="btn sm" data-orbic="snapshot">Live view</button></div>';
      html += '<div id="orbic-snapshot" class="footnote" style="margin-top:4px"></div>';
    } else {
      html += '<div class="card2">rayhunter is a headless daemon on the Orbic RC400L (detects IMSI catchers / cell-site simulators). It installs over the network and needs a <b>deactivated SIM</b> in the Orbic to actually capture. Nothing shows on the Orbic\'s own screen.</div>';
    }
    if (cf.conflict) {
      html += '<div class="footnote" style="color:var(--amber);margin-top:6px">Heads up: another network (' + esc((cf.other_ifaces || []).join(", ")) + ") shares the Orbic's 192.168.1.x subnet, so this PC can't reliably reach it. Open the dashboard from a phone on the Orbic's WiFi, or disconnect that adapter.</div>";
    }
    html += '<div class="row" style="margin-top:8px;gap:6px;flex-wrap:wrap;align-items:center">' +
      '<input class="field mono" id="orbic-pw" type="password" aria-label="Orbic admin password" placeholder="Orbic admin / WiFi password" style="width:200px">' +
      '<button class="btn acc" id="orbic-install">Install rayhunter</button>' +
      '<button class="btn sm" data-orbic="refresh">Check again</button></div>' +
      '<div class="footnote" style="margin-top:4px">Installer: ' + (d.installer_present ? "ready" : "downloads on first use") + ".</div>";
    body.innerHTML = html;
  }
  function initOrbic() {
    var body = document.getElementById("orbic-body");
    if (!body) return;
    body.textContent = "checking…";
    getJSON("/api/rayhunter").then(renderOrbic).catch(function () {
      var again = document.createElement("button");
      again.className = "btn sm";
      again.setAttribute("data-orbic", "refresh");
      again.textContent = "Check again";
      body.textContent = "rayhunter status unavailable. ";
      body.appendChild(again);
    });
  }
  (function wireOrbic() {
    var card = document.getElementById("orbic-card");
    if (!card) return;
    card.addEventListener("click", function (e) {
      // The status read connects to the Orbic's address and starts PowerShell, so it runs when the
      // user opens the card or asks for a check. A card restored open at load waits for that.
      if (e.target.closest("summary")) {
        if (!card.open) initOrbic();
        return;
      }
      if (e.target.closest('[data-orbic="refresh"]')) {
        e.preventDefault();
        initOrbic();
        return;
      }
      var snap = e.target.closest('[data-orbic="snapshot"]');
      if (snap) {
        e.preventDefault();
        var out = document.getElementById("orbic-snapshot");
        if (out) out.textContent = "reading live status…";
        getJSON("/api/rayhunter/snapshot").then(function (d) {
          if (!out) return;
          var rec = d.recording === "recording" ? ("recording (" + esc(d.recording_name || "?") + ")")
            : (d.recording === "stopped" ? "not recording" : "recording state unknown");
          var batt = d.battery && d.battery.level != null ? (" · battery " + esc(String(d.battery.level))) : "";
          var actions = d.recording_name ?
            (' · <button class="btn sm" data-orbic="report" data-name="' + esc(d.recording_name) + '">Report</button>' +
             ' <button class="btn sm" data-orbic="export" data-name="' + esc(d.recording_name) + '">Export HTML</button>') : "";
          out.innerHTML = "transport " + esc(d.transport) + " · " + rec + batt + actions +
            '<br><span style="color:var(--dim)">Read-only. A reachable daemon isn\'t proof of capture — needs a SIM + live traffic. Events are heuristic, not proof of an IMSI catcher.</span>' +
            '<div id="orbic-report"></div>';
        }).catch(function () { if (out) out.textContent = "live status unavailable"; });
        return;
      }
      var rep = e.target.closest('[data-orbic="report"]');
      if (rep) {
        e.preventDefault();
        var rout = document.getElementById("orbic-report");
        if (rout) rout.textContent = "loading report…";
        getJSON("/api/rayhunter/report?name=" + encodeURIComponent(rep.getAttribute("data-name"))).then(function (r) {
          if (!rout) return;
          var c = r.counts || {}, by = c.by_level || {};
          var cov = r.complete ? "" : (' · <span style="color:var(--amber)">incomplete (' + esc(r.coverage) + ')</span>');
          rout.innerHTML = 'warnings ' + esc(String(c.warnings)) + ' (H ' + esc(String(by.High)) + '/M ' +
            esc(String(by.Medium)) + '/L ' + esc(String(by.Low)) + ') · info ' + esc(String(c.informational)) +
            ' · skipped ' + esc(String(c.skipped)) + cov;
        }).catch(function () { if (rout) rout.textContent = "report unavailable"; });
        return;
      }
      var exp = e.target.closest('[data-orbic="export"]');
      if (exp) {
        e.preventDefault();
        getJSON("/api/rayhunter/export?name=" + encodeURIComponent(exp.getAttribute("data-name"))).then(function (x) {
          if (!x.html) return;
          // The export HTML is fully escaped server-side; render it via a Blob URL (no document.write).
          var url = URL.createObjectURL(new Blob([x.html], { type: "text/html" }));
          window.open(url, "_blank");
          setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
        }).catch(function () { });
        return;
      }
      var btn = e.target.closest("#orbic-install");
      if (!btn) return;
      e.preventDefault();
      var pwEl = document.getElementById("orbic-pw");
      var pw = pwEl ? pwEl.value : "";
      if (!pw) { orbicLog("Enter the Orbic's admin / WiFi password first.", true); return; }
      if (!window.confirm("Install rayhunter on the Orbic? This modifies the hotspot (installs a daemon and reboots it).")) return;
      btn.disabled = true;
      btn.textContent = "Installing…";
      orbicLog("Installing rayhunter over the network… (~1 min, the Orbic reboots at the end)");
      postJSON("/api/rayhunter/install", { admin_password: pw }).then(function (r) {
        orbicLog((r.log || []).join("\n") + "\n" + (r.ok ? "Install complete." : "Install failed (rc " + r.rc + ")."), !r.ok);
        if (pwEl) pwEl.value = "";
        initOrbic();
      }).catch(function (err) {
        orbicLog("Install failed: " + (typeof err === "string" ? err : JSON.stringify(err)), true);
        btn.disabled = false;
        btn.textContent = "Install rayhunter";
      });
    });
  })();

  // ── CRACK ▸ Wordlists: bundled + installed picker, on-demand catalog download, bring-your-own ─
  function initWordlists() {
    var sel = document.getElementById("wl-select");
    if (!sel) return;
    var panel = document.getElementById("wl-catalog-panel");
    var foot = document.getElementById("wl-foot");
    var byoEntries = [];   // user-added bring-your-own wordlists, preserved across catalog refreshes (F05)
    function wlOption(w, group) {
      var size = w.size_human ? " (" + esc(w.size_human) + ")" : "";
      return '<option value="' + esc(w.path || w.name) + '">' + esc(w.name) + size + (group ? " · " + group : "") + "</option>";
    }
    function load() {
      var prev = sel.value;
      // Revalidate the tracked BYO paths on the server FIRST: a BYO file deleted or made unreadable after
      // it was added must drop out of the picker (and, if it was selected, surface an unavailable notice)
      // rather than keep showing as selectable and be cracked against silently (N04). We keep them tracked
      // in byoEntries but only re-insert the ones that still validate; a network hiccup on the check is
      // treated as "still there" so a transient blip doesn't wipe the user's lists.
      var byoCheck = byoEntries.length
        ? postJSON("/api/wordlists/byo/validate", { paths: byoEntries.map(function (e) { return e.path; }) })
            .then(function (r) { return (r && r.valid) || null; })
            .catch(function () { return null; })
        : Promise.resolve([]);
      Promise.all([getJSON("/api/wordlists"), byoCheck]).then(function (res) {
        var d = res[0];
        var validPaths = res[1];   // array of {path} still valid, or null == check unavailable (keep all)
        var missingByo = [];
        if (validPaths) {
          var ok = {};
          validPaths.forEach(function (v) { ok[v.path] = true; });
          byoEntries.forEach(function (e) { if (!ok[e.path]) missingByo.push(e); });
          byoEntries = byoEntries.filter(function (e) { return ok[e.path]; });
        }
        var opts = [];
        (d.bundled || []).forEach(function (w) { opts.push(wlOption(w, "bundled")); });
        (d.installed || []).forEach(function (w) { opts.push(wlOption(w, "installed")); });
        // Keep the surviving BYO entries across a refresh — the server reads them in place (not from the
        // wordlist dir), so rebuilding from bundled+installed alone would drop them + jump the selection (F05).
        byoEntries.forEach(function (e) {
          opts.push('<option value="' + esc(e.path) + '">' + esc(e.name) + " · BYO</option>");
        });
        sel.innerHTML = opts.length ? opts.join("") : '<option>no wordlists &#8212; Get more&#8230; or Bring your own&#8230;</option>';
        var stillThere = prev && Array.prototype.some.call(sel.options, function (o) { return o.value === prev; });
        if (stillThere) sel.value = prev;   // preserve the selection instead of silently jumping to the first
        var prevWasMissingByo = prev && missingByo.some(function (e) { return e.path === prev; });
        if (foot) {
          if (prevWasMissingByo) {
            foot.style.color = "var(--amber)";
            foot.textContent = "the selected wordlist is no longer on disk — pick another (it was removed)";
          } else if (prev && !stillThere) {
            foot.style.color = "var(--amber)";
            foot.textContent = "the selected wordlist is no longer available — pick another";
          } else if (d.dir) {
            foot.style.color = "";
            foot.textContent = "Wordlists in " + d.dir + " · the bundled WPA core works offline.";
          }
        }
        if (panel) { panel.__catalog = d.catalog || []; if (!panel.hidden) renderCatalog(); }
      }).catch(function () { sel.innerHTML = '<option>wordlist listing unavailable</option>'; });
    }
    function renderCatalog() {
      var cat = panel.__catalog || [];
      panel.innerHTML = '<div class="dim" style="font-size:11px;margin-bottom:4px">Downloadable wordlists (integrity-checked on install):</div>' +
        cat.map(function (c) {
          var right = c.installed
            ? '<span style="color:var(--green)">&#10003; installed</span>'
            : '<button class="btn sm" data-dl="' + esc(c.id) + '">Download ' + esc(c.size_human) + "</button>";
          return '<div class="row" style="align-items:center;margin:4px 0;font-size:11px">' +
            '<span style="min-width:160px">' + esc(c.name) + ' <span class="dim">&#183; ' + esc(c.category) + "</span></span>" +
            '<span class="dim" style="flex:1">' + esc(c.description || "") + "</span>" + right + "</div>";
        }).join("") + '<div id="wl-msg" class="dim" style="font-size:11px;margin-top:4px"></div>';
      var msg = panel.querySelector("#wl-msg");
      panel.querySelectorAll("button[data-dl]").forEach(function (b) {
        b.addEventListener("click", function () {
          var id = b.getAttribute("data-dl");
          b.disabled = true; b.textContent = "Downloading…";
          if (msg) { msg.style.color = "var(--dim)"; msg.textContent = "Fetching " + id + "… (large lists take a while)"; }
          postJSON("/api/wordlists/download", { id: id }).then(function () {
            if (msg) { msg.style.color = "var(--green)"; msg.textContent = "✓ " + id + " installed"; }
            load();
          }).catch(function (err) {
            b.disabled = false; b.textContent = "Download";
            if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "✗ " + (typeof err === "string" ? err : "download failed"); }
          });
        });
      });
    }
    var catBtn = document.getElementById("wl-catalog");
    if (catBtn && panel) catBtn.addEventListener("click", function () {
      panel.hidden = !panel.hidden;
      if (!panel.hidden) renderCatalog();
    });
    var byoRow = document.getElementById("wl-byo-row");
    var byoBtn = document.getElementById("wl-byo");
    if (byoBtn && byoRow) byoBtn.addEventListener("click", function () { byoRow.hidden = !byoRow.hidden; });
    var byoAdd = document.getElementById("wl-byo-add");
    var byoPath = document.getElementById("wl-byo-path");
    function addByo() {
      var p = (byoPath.value || "").trim();
      if (!p) return;
      postJSON("/api/wordlists/byo", { path: p }).then(function (r) {
        // The server reads a BYO list IN PLACE (no copy), so load() — which only lists bundled+installed
        // from the wordlist dir — would never show it. Append the validated path as a selected option so
        // it's usable in the crack run right now (the run sends the option's value = the full path).
        var resolved = (r && r.path) || p;
        var name = resolved.replace(/\\/g, "/").split("/").pop() || resolved;
        // Track it so a later catalog Refresh keeps it (F05), then append + select it now.
        if (!byoEntries.some(function (e) { return e.path === resolved; })) {
          byoEntries.push({ path: resolved, name: name });
        }
        var opt = document.createElement("option");
        opt.value = resolved;
        opt.textContent = name + " · BYO";
        sel.appendChild(opt);
        sel.value = resolved;
        if (foot) { foot.style.color = "var(--green)"; foot.textContent = "✓ added + selected " + name; }
        byoPath.value = ""; byoRow.hidden = true;
      }).catch(function (err) {
        if (foot) { foot.style.color = "var(--amber)"; foot.textContent = "✗ " + (typeof err === "string" ? err : "couldn't add that file"); }
      });
    }
    if (byoAdd) byoAdd.addEventListener("click", addByo);
    if (byoPath) byoPath.addEventListener("keydown", function (e) { if (e.key === "Enter") addByo(); });
    // Desktop shell: a real OS file picker fills the path (revealed only when the native bridge exists).
    var byoBrowse = document.getElementById("wl-byo-browse");
    if (byoBrowse) byoBrowse.addEventListener("click", function () {
      nativePick("wordlist", function (path) { byoPath.value = path; addByo(); });
    });
    revealNativeControls();   // in case the bridge was already ready before this init ran
    var refreshBtn = document.getElementById("wl-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", load);
    load();
  }
  initWordlists();

  // ── CRACK ▸ Run state (shared by the captures table + the Run card) ─
  var crackSel = null;   // selected capture: { key, ssid, bssid, crackable }
  function crackUpdateRunEnabled() {
    var runBtn = document.getElementById("crack-run");
    var consent = document.getElementById("crack-consent");
    if (!runBtn) return;
    var ok = !!(crackSel && crackSel.crackable && consent && consent.checked);
    runBtn.disabled = !ok;
    runBtn.style.opacity = ok ? "1" : ".6";
  }
  function crackSelect(c) {
    crackSel = c;
    var selEl = document.getElementById("crack-sel");
    if (selEl) {
      if (!c) selEl.textContent = "Choose a row in Captured Handshakes to load it into the run.";
      else if (!c.crackable) { selEl.style.color = "var(--amber)"; selEl.textContent = "“" + (c.ssid || c.bssid) + "” has nothing this app can crack from. If the board saved a file for it, that file is on the board."; }
      else { selEl.style.color = "var(--dim)"; selEl.textContent = "Loaded: " + (c.ssid || c.bssid) + " (" + c.type + ")"; }
    }
    crackUpdateRunEnabled();
  }

  // ── CRACK ▸ Captured Handshakes: live from the shared CaptureStore (click a crackable row to load it) ─
  function initCaptures() {
    var body = document.getElementById("crack-captures-body");
    if (!body) return;
    function pwCell(c) {
      if (c.crack_status === "cracked" && c.password_hex) {
        // The recovered key is not text. Its bytes are shown as hex and named as such, so they
        // are not read as a password that happens to look like hex.
        return '<td class="con mono" title="This key is not text. These are its bytes in hex.">' +
          '<span class="dim">bytes (hex) </span>' + esc(c.password_hex) + "</td>";
      }
      if (c.crack_status === "cracked" && c.password) return '<td class="con mono">' + esc(c.password) + "</td>";
      if (c.crack_status === "running") return '<td style="color:var(--amber)">cracking&#8230;</td>';
      return '<td class="dim">&#8212;</td>';
    }
    var lastList = [];
    function render(list) {
      lastList = list;
      if (!list.length) {
        body.innerHTML = '<tr><td class="off" colspan="6">no captures yet &#8212; they auto-log as your devices capture handshakes / PMKIDs</td></tr>';
        return;
      }
      body.innerHTML = list.map(function (c, i) {
        var st = [];
        if (c.crackable) st.push("cursor:pointer");
        if (crackSel && crackSel.key === c.key) st.push("background:#141b24");
        var style = st.length ? ' style="' + st.join(";") + '"' : "";
        return "<tr data-i=\"" + i + "\"" + style + "><td>" + esc(c.ssid || "—") + '</td><td class="mono dim">' + esc(c.bssid || "—") +
          "</td><td>" + esc(c.type || "—") + '</td><td class="mono">' + esc(c.source || "—") +
          '</td><td class="dim">' + esc(c.captured || "—") + "</td>" + pwCell(c) + "</tr>";
      }).join("");
    }
    body.addEventListener("click", function (e) {
      var tr = e.target.closest("tr[data-i]");
      if (!tr) return;
      var c = lastList[parseInt(tr.getAttribute("data-i"), 10)];
      if (c && c.crackable) { crackSelect(c); render(lastList); }
    });
    function load() {
      getJSON("/api/captures").then(function (d) {
        render(d.captures || []);
        // keep the loaded capture's live status (e.g. it just cracked) in sync
        if (crackSel) {
          var still = (d.captures || []).filter(function (x) { return x.key === crackSel.key; })[0];
          if (!still) crackSelect(null);
        }
      }).catch(function () { body.innerHTML = '<tr><td class="er" colspan="6">captures unavailable</td></tr>'; });
    }
    window.__ccRefreshCaptures = load;   // the rail handler re-pulls this when CRACK is opened
    // Export the captures table as CSV (display fields only — the server never writes secrets into it).
    // A programmatic <a download> keeps the SPA in place; same-origin, so the session cookie authes it.
    var exportBtn = document.getElementById("captures-export");
    if (exportBtn) exportBtn.addEventListener("click", function () {
      var a = document.createElement("a");
      a.href = "/api/captures/export";
      a.download = "cc-captures.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
    });
    load();
  }
  initCaptures();

  // ── CRACK ▸ Run: consent-gated native crack, streamed to the Log card ─
  function initCrackRun() {
    var runBtn = document.getElementById("crack-run");
    var stopBtn = document.getElementById("crack-stop");
    var consent = document.getElementById("crack-consent");
    var logEl = document.getElementById("crack-log");
    if (!runBtn) return;
    if (consent) consent.addEventListener("change", crackUpdateRunEnabled);
    function logLine(text, cls) {
      if (!logEl) return;
      var d = document.createElement("div");
      d.className = cls || "rx";
      d.textContent = text;
      logEl.appendChild(d);
      while (logEl.childNodes.length > 300) logEl.removeChild(logEl.firstChild);
      logEl.scrollTop = logEl.scrollHeight;
    }
    function running(on) {
      if (stopBtn) { stopBtn.disabled = !on; stopBtn.style.opacity = on ? "1" : ".5"; }
      if (on) { runBtn.disabled = true; runBtn.style.opacity = ".6"; } else { crackUpdateRunEnabled(); }
    }
    ensureSocket();
    if (socket) {
      socket.on("crack_log", function (m) { if (m) logLine(m.line || ""); });
      socket.on("crack_done", function (m) {
        if (m && m.cracked) {
          logLine("RECOVERED → " + (m.ssid || "") + " : " +
            (m.password_hex ? "not text, bytes in hex: " + m.password_hex : (m.password || "")), "ok");
          // notify the network name only — never the recovered password in an OS-level notice.
          notifyDesktop("Key recovered", (m.ssid || m.key || "handshake") + " cracked");
        } else if (m) {
          logLine("[done] " + (m.detail || "key not in wordlist"), "wa");
          notifyDesktop("Crack finished", m.detail || "key not in wordlist");
        }
        running(false);
        if (window.__ccRefreshCaptures) window.__ccRefreshCaptures();
      });
    }
    runBtn.addEventListener("click", function () {
      if (!crackSel || !consent || !consent.checked) return;
      var wl = document.getElementById("wl-select");
      var wordlist = wl && wl.value ? wl.value : "";
      if (logEl) { logEl.innerHTML = ""; if (logEl._ccPane) logEl._ccPane.clearEvicted(); }   // user cleared this pane -> reset the eviction notice now
      logLine("[launch] " + (crackSel.ssid || crackSel.bssid), "tx");
      running(true);
      postJSON("/api/crack/run", { consent: true, capture_key: crackSel.key, wordlist: wordlist, engine: (document.getElementById("crack-engine") || {}).value || "native", bssid: crackSel.bssid || "" })
        .catch(function (err) { logLine("✗ " + (typeof err === "string" ? err : "run refused"), "wa"); running(false); });
    });
    if (stopBtn) stopBtn.addEventListener("click", function () {
      postJSON("/api/crack/stop", {}).then(function () { logLine("[stopping…]", "wa"); }).catch(function () {});
    });
    crackUpdateRunEnabled();
  }
  initCrackRun();

  // ── Mesh ▸ Provisioned Nodes: live vault status + management (keys redacted server-side) ─
  // Renders the key-free node table with per-node actions (Rotate / Deprovision / Attach / Detach) and a
  // Provision form, wired to the existing /api/nodes/* endpoints. Rotate + Deprovision are two-click confirm
  // (destructive: a key rotation / a registration removal); Attach/Detach are reversible so they fire direct.
  function initNodes() {
    var body = document.getElementById("mesh-nodes-body");
    var state = document.getElementById("mesh-nodes-state");
    if (!body) return;
    getJSON("/api/nodes-status").then(function (d) {
      if (state) state.textContent = d.unlocked ? "unlocked" : "locked";
      if (!d.unlocked) {
        body.innerHTML = '<div class="card2">Unlock the access gate to manage nodes.</div>';
        return;
      }
      renderNodes(body, d.rows || [], d.gateways || []);
    }).catch(function () { body.innerHTML = '<div class="er" style="font-size:12px;padding:6px">nodes status unavailable</div>'; });
  }
  function renderNodes(body, rows, gateways) {
    var gwOpts = gateways.map(function (g) { return '<option>' + esc(g) + '</option>'; }).join("");
    var tableRows = rows.length ? rows.map(function (r) {
      var id = r.node_id != null ? r.node_id : "—";
      var attached = !!r.attached;
      var stateTxt = attached ? '<span class="con">&#9679; attached</span>' : '<span class="off">&#9675; detached</span>';
      var gw = attached ? esc(r.port || "—") : "—";
      var attachBtn = attached
        ? '<button class="btn sm" data-act="detach" data-id="' + esc(id) + '">Detach</button>'
        : '<button class="btn sm" data-act="attach" data-id="' + esc(id) + '"' + (gwOpts ? '' : ' disabled title="open a gateway in Devices first"') + '>Attach</button>';
      return '<tr><td class="mono">' + esc(id) + '</td><td>' + esc(r.label || "—") + '</td><td class="dim">' + esc(r.role || "—") +
        '</td><td>' + stateTxt + ' <span class="mono dim">' + gw + '</span></td>' +
        '<td class="r"><div class="row" style="justify-content:flex-end;gap:5px">' + attachBtn +
        '<button class="btn warn sm" data-act="rotate" data-id="' + esc(id) + '">Rotate</button>' +
        '<button class="btn danger sm" data-act="deprovision" data-id="' + esc(id) + '">Deprovision</button>' +
        '</div></td></tr>';
    }).join("") : '<tr><td class="off" colspan="5">No provisioned nodes yet — provision one below.</td></tr>';

    body.innerHTML =
      '<table><thead><tr><th>Node</th><th>Label</th><th>Role</th><th>State</th><th class="r">Actions</th></tr></thead><tbody>' + tableRows + '</tbody></table>' +
      '<div class="row" style="margin-top:10px;align-items:center;gap:6px;flex-wrap:wrap">' +
        '<label class="dim" style="font-size:11px">Attach gateway</label>' +
        '<select class="field" id="mesh-gw" style="width:auto"' + (gwOpts ? '' : ' disabled') + '>' + (gwOpts || '<option>no open gateway</option>') + '</select>' +
        '<span class="dim" style="font-size:11px">— open a gateway in Devices, then Attach a node over it</span>' +
      '</div>' +
      '<div class="row" style="margin-top:8px;align-items:center;gap:6px;flex-wrap:wrap">' +
        '<input class="field mono" id="mesh-prov-id" placeholder="node id 0–65535" style="width:120px" inputmode="numeric">' +
        '<select class="field" id="mesh-prov-role" style="width:auto"><option value="host">host</option><option value="node">node</option></select>' +
        '<input class="field" id="mesh-prov-label" placeholder="label (optional)" maxlength="64" style="width:150px">' +
        '<button class="btn green sm" id="mesh-prov-btn">Provision&#8230;</button>' +
      '</div>' +
      '<div id="mesh-nodes-msg" class="footnote" style="min-height:14px;margin-top:6px"></div>';

    var msg = body.querySelector("#mesh-nodes-msg");
    var gwSel = body.querySelector("#mesh-gw");
    function act(path, payload) {
      if (msg) { msg.style.color = "var(--dim)"; msg.textContent = "working…"; }
      postJSON(path, payload).then(function () {
        if (msg) { msg.style.color = "var(--green)"; msg.textContent = "✓ done"; }
        initNodes();
      }).catch(function (err) {
        if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "✗ " + (typeof err === "string" ? err : "action failed"); }
      });
    }
    body.querySelectorAll("button[data-act]").forEach(function (b) {
      b.addEventListener("click", function () {
        var actName = b.getAttribute("data-act");
        var id = parseInt(b.getAttribute("data-id"), 10);
        if (actName === "detach") { act("/api/nodes/detach", { node_id: id }); return; }
        if (actName === "attach") {
          var gw = gwSel && gwSel.value;
          if (!gw || gwSel.disabled) { if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "open a gateway in Devices first"; } return; }
          act("/api/nodes/attach", { node_id: id, gateway_port: gw }); return;
        }
        // rotate / deprovision — two-click confirm (matches the card's "each confirm" promise)
        if (b.dataset.armed === "1") { act("/api/nodes/" + actName, { node_id: id }); return; }
        var orig = b.textContent;
        b.dataset.armed = "1";
        b.textContent = "Confirm " + orig + "?";
        setTimeout(function () { if (b.dataset.armed === "1") { b.dataset.armed = ""; b.textContent = orig; } }, 4000);
      });
    });
    var provBtn = body.querySelector("#mesh-prov-btn");
    if (provBtn) provBtn.addEventListener("click", function () {
      var raw = (body.querySelector("#mesh-prov-id").value || "").trim();
      if (!/^\d+$/.test(raw) || parseInt(raw, 10) > 65535) {
        if (msg) { msg.style.color = "var(--amber)"; msg.textContent = "node id must be a whole number 0–65535"; }
        return;
      }
      act("/api/nodes/provision", {
        node_id: parseInt(raw, 10),
        role: body.querySelector("#mesh-prov-role").value,
        label: (body.querySelector("#mesh-prov-label").value || "").trim(),
      });
    });
  }
  initNodes();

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
  // Survey capture, export and local track rendering are not connected to this view yet.
  function initWardrive() {
    var msg = document.getElementById("wd-msg");
    var multiMsg = document.getElementById("wd-multi-msg");
    var need = "Live survey capture is not available in this view yet. You can upload an existing CSV to WiGLE.";
    wireBtn("wd-start", function () { if (msg) msg.textContent = need; });
    wireBtn("wd-export", function () { if (msg) msg.textContent = "Survey export is not available in this view yet."; });
    wireBtn("wd-multi-start", function () { if (multiMsg) multiMsg.textContent = "Live multi-device surveys are not available in this view yet."; });

    // Upload a WiGLE CSV you already have. This sends it to WiGLE; it does not render a local track.
    // The token comes from Settings (server-side); the
    // server rejects with a plain message if it isn't set. Browse uses the native picker on the desktop shell.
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

  // Surface-gated, visibility-aware live cadence: one tick that refreshes ONLY the visible
  // surface's data, and stops entirely while the window is hidden/minimized — so an idle or
  // backgrounded app costs nothing on hardware. (The mockup's "live 5s", only where it's on screen.)
  refreshHealth(); refreshDevices(); refreshTargets();   // initial hydrate (once, seeds every surface)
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
    refreshDevices();
    if (v === "device") { refreshHealth(); refreshTargets(); }
    else if (v === "hunt") {
      refreshTargets();
      if (_activeHuntSub() === "ble") refreshBleObservations();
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
  if (_activeView() === "hunt" && _activeHuntSub() === "ble") refreshBleObservations();
  if (!document.hidden) { _startPoll(); }
})();
