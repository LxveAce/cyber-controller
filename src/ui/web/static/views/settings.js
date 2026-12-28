window.CCViews = window.CCViews || {};
window.CCViews["settings"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { getJSON, postJSON, recoverSocketAfterAuthChange } = ctx;

  // Keep the HTTP status as well as the reply body. A refusal can
  // arrive without an error string, and the password control still
  // needs to distinguish it from a lost response.
  function askPasswordChange(body) {
    return fetch("/api/web-password", {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      body: JSON.stringify(body)
    }).then(function (response) {
      return response.json().catch(function () { return null; }).then(function (data) {
        return { answered: true, ok: response.ok, status: response.status, data: data };
      });
    }, function () { return { answered: false, ok: false, status: 0, data: null }; });
  }
  // Preserve the server's reason for refusing a password change.
  // A remote request, a wrong password and a locked sign-in each
  // need a different explanation.
  function passwordRefusal(answer) {
    if (!answer.answered) return "The app did not answer, so nothing is known to have changed.";
    var words = answer.data && typeof answer.data.error === "string" ? answer.data.error : "";
    return words || "The app refused the change and gave no reason (status " + answer.status + ").";
  }

  function settingsWriteFeedback(reply, savedText) {
    var status = document.getElementById("set-status");
    if (!status) return;
    var problem = reply && typeof reply.problem === "string" ? reply.problem : "";
    if (reply && typeof reply.invalid === "string") problem = [problem, reply.invalid].filter(Boolean).join(" ");
    var runOnly = !!(reply && reply.run_only);
    status.textContent = runOnly ?
      "In use now, but not written to disk. This change will be lost when the app closes. " + problem :
      savedText + (problem ? (/[.!?]$/.test(savedText) ? " " : ". ") + problem : "");
    status.style.color = runOnly ? "var(--red)" : "var(--dim)";
    status.setAttribute("data-run-only", String(runOnly));
  }

  // Settings: live read + owner write-back to the real settings store
  // Hydrates every control from /api/settings, then Save posts only changed fields (secret-free:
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

  function initDisplay() {
    var app = document.getElementById("app");
    var size = document.getElementById("display-size");
    var touch = document.getElementById("display-touch");
    var status = document.getElementById("display-status");
    if (!app || !size || !touch || !status) return;

    function apply() {
      app.classList.toggle("text-large", size.value === "large");
      app.classList.toggle("text-largest", size.value === "largest");
      app.classList.toggle("touch-controls", touch.checked);
    }
    function save() {
      apply();
      try {
        window.localStorage.setItem("cc.display", JSON.stringify({ size: size.value, touch: touch.checked }));
        status.textContent = "Display settings saved in this browser.";
      } catch (e) {
        status.textContent = "Changes applied for this page only. This browser could not save them.";
      }
    }

    var saved;
    try {
      saved = JSON.parse(window.localStorage.getItem("cc.display"));
    } catch (e) {
      status.textContent = "Could not load display settings. Using defaults.";
    }
    size.value = saved && (saved.size === "large" || saved.size === "largest") ? saved.size : "normal";
    touch.checked = !!saved && saved.touch === true;
    apply();
    size.addEventListener("change", save);
    touch.addEventListener("change", save);
  }

  function initLoadout(fieldset, markEdited) {
    const boxes = Array.from(fieldset.querySelectorAll("input"));
    const restore = document.getElementById("set-loadout-restore");
    const rail = document.getElementById("rail-tabs");
    const tabs = Array.from(rail.querySelectorAll(".navitem"));
    const tools = boxes.filter(box => box.name === "tools");
    let edited = false;
    let omitted = new Set();

    function edit() {
      edited = true;
      markEdited();
    }
    fieldset.addEventListener("change", edit);
    restore.addEventListener("click", function () {
      tools.forEach(box => { box.checked = true; });
      edit();
    });

    // A deep link or palette command can open an omitted tool. Keep its tab until we leave it.
    function showTabs() {
      for (const tab of tabs) {
        tab.hidden = omitted.has(tab.dataset.view) && !tab.classList.contains("on");
      }
    }
    function apply() {
      omitted = new Set(tools.filter(box => !box.checked).map(box => box.value));
      showTabs();
    }
    apply();
    const observer = new MutationObserver(showTabs);
    tabs.forEach(tab => observer.observe(tab, { attributes: true, attributeFilter: ["class"] }));
    if (!location.hash) {
      document.addEventListener("DOMContentLoaded", function () {
        // The browser's last workspace can predate the saved selection.
        const current = tabs.find(tab => tab.classList.contains("on"));
        if (current && omitted.has(current.dataset.view)) {
          ctx.activateNav(document.getElementById("railtab-device"), false);
        }
      });
    }

    function fill(value) {
      for (const box of boxes) {
        box.checked = value ? value[box.name].includes(box.value) : box.hasAttribute("data-default");
      }
      edited = false;
    }
    function gather() {
      const value = { configured: true, full_stack: boxes.every(box => box.checked),
        tools: [], hardware: [], firmwares: [] };
      for (const box of boxes) {
        if (box.checked) value[box.name].push(box.value);
      }
      return value;
    }
    return { fill, apply, gather, get edited() { return edited; } };
  }

  function initSettings() {
    const { setDepth } = ctx;
    if (!document.getElementById("view-settings")) return;   // not the reform SETTINGS view
    initDisplay();

    // gate_card.js and activity_log.js manage their own forms.
    // Neither belongs in the general settings request.

    var loadRemote = ctx.remoteAccess();
    loadRemote();
    (function wirePassword() {
      var saveBtn = document.getElementById("pw-save");
      var resetBtn = document.getElementById("pw-reset");
      var status = document.getElementById("pw-status");
      var currentBox = document.getElementById("pw-current");
      function say(msg, isErr) { if (status) { status.textContent = msg; status.style.color = isErr ? "var(--red)" : "var(--dim)"; } }
      // Every change requires the current password. Send it once
      // and clear the field before another change.
      function typedCurrent() {
        var typed = currentBox ? currentBox.value || "" : "";
        if (!typed) say("Type the current password first: the app asks for it again before it changes or forgets the password.", true);
        return typed;
      }
      function change(body, button, done) {
        button.disabled = true;
        askPasswordChange(body).then(function (answer) {
          if (currentBox) currentBox.value = "";
          if (!answer.ok || !answer.data) { say(passwordRefusal(answer), true); return; }
          done(answer.data);
          loadRemote();
          recoverSocketAfterAuthChange();   // our cookie is re-stamped; reconnect our revoked live socket
        }).then(function () { button.disabled = false; });
      }
      if (saveBtn) saveBtn.addEventListener("click", function () {
        var np = (document.getElementById("pw-new").value || "");
        var un = (document.getElementById("pw-user").value || "").trim();
        if (np.length < 8) { say("Password must be at least 8 characters.", true); return; }
        var current = typedCurrent();
        if (!current) return;
        change({ new_password: np, username: un, current_password: current }, saveBtn, function () {
          document.getElementById("pw-new").value = "";
          say("Password saved. Use it next time you log in (this session stays open).");
        });
      });
      if (resetBtn) resetBtn.addEventListener("click", function () {
        var current = typedCurrent();
        if (!current) return;
        if (!window.confirm("Forget the saved password? CC will fall back to CC_WEB_PASS or a one-time password on the next start.")) return;
        change({ reset: true, current_password: current }, resetBtn, function (d) {
          say(typeof d.note === "string" && d.note ? d.note : "Saved password cleared.");
        });
      });
    })();

    // Every chip is a keyboard-operable switch (WCAG 2.1.1/4.1.2); click OR Enter/Space toggles it,
    // and Save reads its state.
    ["set-updates-enabled", "set-confirm-dangerous", "set-suppress-warnings",
     "set-identify-on-connect", "set-connect-on-arrival", "set-secure-container"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.setAttribute("role", "switch");
      el.setAttribute("tabindex", "0");
      el.setAttribute("aria-checked", chipOn(el) ? "true" : "false");
      function toggleChip() {
        if (el.getAttribute("aria-disabled") === "true") return;
        setChip(el, !chipOn(el));
        markEdited();   // editing invalidates the last save confirmation
      }
      el.addEventListener("click", toggleChip);
      el.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggleChip(); }
      });
    });

    var loadoutField = document.getElementById("set-loadout");
    var loadout = loadoutField && loadoutField.elements ? initLoadout(loadoutField, markEdited) : null;
    var statusEl = document.getElementById("set-status");
    var lastConfirmed = null, settingsWriting = false, settingsLoading = false, savedShown = false;
    var rejected = new Set();
    var portPicker = document.getElementById("set-serial-port");
    var refreshBtn = document.getElementById("set-refresh-ports");
    var portStatus = document.getElementById("set-port-status");
    var savedPort, portRequest = null;
    var settingIds = ["set-serial-baud", "set-flash-baud", "set-theme", "set-wigle-token",
      "set-vault-dir", "set-vault-browse", "set-updates-enabled", "set-confirm-dangerous", "set-suppress-warnings",
      "set-identify-on-connect", "set-connect-on-arrival", "set-secure-container", "set-save", "set-discard", "set-reset"];
    function settingsLocked() {
      return !lastConfirmed || settingsWriting || settingsLoading;
    }
    function showLockReason(el, reason) {
      if (!el) return;
      el.setAttribute("aria-description", reason);
      if (typeof document.createElement !== "function" ||
          typeof el.insertAdjacentElement !== "function") return;
      var id = el.id + "-lock-reason";
      var note = document.getElementById(id);
      if (!note) {
        note = document.createElement("span");
        note.id = id;
        note.className = "footnote";
        el.insertAdjacentElement("afterend", note);
      }
      note.textContent = reason;
      note.hidden = !reason;
    }
    function updateSettingControls() {
      var locked = settingsLocked();
      var reason = settingsLoading ? "Settings are loading." :
        settingsWriting ? "Settings are saving." :
        !lastConfirmed ? "Settings could not load. Retry loading." : "";
      if (loadout) {
        loadoutField.disabled = locked;
        showLockReason(loadoutField, reason);
      }
      if (portPicker) {
        portPicker.disabled = locked || savedPort === undefined;
        showLockReason(portPicker, reason || (savedPort === undefined ? "Serial ports are unavailable." : ""));
      }
      if (refreshBtn) {
        refreshBtn.disabled = locked || savedPort === undefined || !!portRequest;
        showLockReason(refreshBtn, reason || (savedPort === undefined ? "Serial ports are unavailable." :
          portRequest ? "Refreshing serial ports." : ""));
      }
      settingIds.forEach(function (id) {
        var el = document.getElementById(id);
        if (!el) return;
        if (el.matches("input, select, button")) el.disabled = locked;
        if (el.getAttribute("role") === "switch") {
          el.setAttribute("aria-disabled", String(locked));
          el.setAttribute("tabindex", locked ? "-1" : "0");
        }
        showLockReason(el, reason);
      });
    }
    updateSettingControls();
    function setStatus(t, err) {
      if (!statusEl) return;
      statusEl.textContent = t || "";
      statusEl.style.color = err ? "var(--red)" : "var(--dim)";
      statusEl.setAttribute("data-run-only", "false");
    }
    // A save or reset message describes the form only until the first
    // edit. Leaving it visible would imply the draft is already saved.
    function markEdited() {
      if (savedShown && statusEl.getAttribute("data-run-only") !== "true") {
        savedShown = false;
        setStatus("");
      }
    }
    ["set-serial-port", "set-serial-baud", "set-flash-baud", "set-theme", "set-vault-dir", "set-wigle-token"].forEach(function (id) {
      var el = document.getElementById(id);
      if (el) { el.addEventListener("change", markEdited); el.addEventListener("input", markEdited); }
    });

    function showPorts(selected, live) {
      portPicker.options.length = 1;
      var choices = new Set(live);
      if (savedPort) choices.add(savedPort);
      if (selected) choices.add(selected);
      choices.forEach(function (name) {
        var option = document.createElement("option");
        option.value = name;
        option.textContent = name + (live && !live.has(name) ? " (not present)" : "");
        portPicker.add(option);
      });
      portPicker.value = selected;
      if (live) {
        portStatus.textContent = savedPort && !live.has(savedPort) ? "Saved port " + savedPort + " is not present." :
          live.size ? "" : "No serial ports found.";
      }
    }
    function refreshPorts() {
      portStatus.textContent = "Checking serial ports…";
      var request = getJSON("/api/devices?ports=live");
      portRequest = request;
      updateSettingControls();
      request.then(function (rows) {
        if (request !== portRequest) return;
        if (!Array.isArray(rows) || !rows.every(function (row) { return row && typeof row.port === "string" && row.port; })) {
          throw new Error("Invalid port list");
        }
        showPorts(portPicker.value, new Set(rows.map(function (row) { return row.port; })));
      }).catch(function () {
        if (request !== portRequest) return;
        showPorts(portPicker.value, null);
        portStatus.textContent = "Could not check serial ports. Refresh ports to try again.";
      }).then(function () {
        if (request !== portRequest) return;
        portRequest = null;
        updateSettingControls();
      });
    }
    if (refreshBtn) refreshBtn.addEventListener("click", refreshPorts);

    // Reject incomplete replies before filling any control. Otherwise a
    // partial load can overwrite a draft or leave template defaults looking
    // like saved values. Accept any integer baud rate here. A stored rate
    // can be missing from the menu, and rejecting it would lock the user
    // out of the form they need to correct it.
    function confirmedSettings(response) {
      function record(value) { return value && typeof value === "object" && !Array.isArray(value); }
      var s = response && response.settings;
      if (!record(response) || response.ok !== true || !record(s)) return null;
      var sections = ["serial", "flash", "interface", "updates", "safety", "security", "vault", "uploads"];
      if (!sections.every(function (name) { return record(s[name]); })) return null;
      var selection = s.interface.loadout;
      if (selection !== undefined || (loadout && loadout.edited && settingsWriting && !response.reset)) {
        if (!record(selection) || typeof selection.configured !== "boolean" ||
            typeof selection.full_stack !== "boolean" ||
            !["tools", "hardware", "firmwares"].every(function (group) {
              return Array.isArray(selection[group]) && selection[group].every(item => typeof item === "string");
            })) return null;
      }
      if (!Number.isInteger(s.serial.default_baud) ||
          ((savedPort !== undefined || s.serial.default_port !== undefined) && typeof s.serial.default_port !== "string") ||
          (s.flash.flash_baud !== null && !Number.isInteger(s.flash.flash_baud)) ||
          ["pro", "simple"].indexOf(s.interface.mode) < 0 ||
          s.interface.theme !== "dark" ||
          typeof s.updates.enabled !== "boolean" ||
          typeof s.safety.confirm_dangerous !== "boolean" ||
          typeof s.safety.suppress_all_warnings !== "boolean" ||
          typeof s.safety.identify_on_connect !== "boolean" ||
          (s.safety.connect_on_arrival !== undefined && typeof s.safety.connect_on_arrival !== "boolean") ||
          typeof s.security.secure_container !== "boolean" ||
          typeof s.uploads.wigle_token_set !== "boolean" ||
          typeof s.vault.dir !== "string" || !s.vault.dir.trim()) return null;
      return s;
    }

    // Only a complete server reply can replace the last confirmed settings.
    function hydrate(s, reply) {
      rejected = new Set(reply.rejected || []);
      savedPort = s.serial.default_port;
      if (portPicker && savedPort !== undefined) {
        showPorts(savedPort, null);
        refreshPorts();
      }
      fillSettingsForm(s);
      if (loadout) loadout.apply();
      setDepth(s.interface.mode);
      lastConfirmed = s;
      if (retryBtn) retryBtn.hidden = true;
    }
    function fillSettingsForm(s) {
      if (loadout) loadout.fill(s.interface.loadout);
      setSelect(document.getElementById("set-serial-baud"), s.serial.default_baud);
      // Missing or null means the firmware supplies its own baud rate.
      setSelect(document.getElementById("set-flash-baud"), s.flash.flash_baud == null ? "auto" : s.flash.flash_baud);
      document.getElementById("set-theme").value = s.interface.theme;
      setChip(document.getElementById("set-updates-enabled"), s.updates.enabled);
      setChip(document.getElementById("set-confirm-dangerous"), s.safety.confirm_dangerous);
      setChip(document.getElementById("set-suppress-warnings"), s.safety.suppress_all_warnings);
      setChip(document.getElementById("set-identify-on-connect"), s.safety.identify_on_connect);
      setChip(document.getElementById("set-connect-on-arrival"), s.safety.connect_on_arrival === true);
      var arrivalSummary = document.getElementById("dash-arrival-setting");
      if (arrivalSummary) arrivalSummary.textContent = s.safety.connect_on_arrival === true
        ? "Connect on arrival is on. Boards connect when they arrive. Opening the port restarts some boards."
        : "Connect on arrival is off. You can turn it on in Safety settings.";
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
        hydrate(confirmed, r);
        var recovery = r.recovery && typeof r.recovery.message === "string" ? r.recovery.message : "";
        var notice = recovery || (r.problem ? "Settings problem. " + r.problem : "");
        if (typeof r.invalid === "string") notice = [notice, r.invalid].filter(Boolean).join(" ");
        setStatus(notice, !!notice);
      }).catch(function () {
        lastConfirmed = null;
        setStatus("could not load settings — retry before saving", true);
        if (retryBtn) retryBtn.hidden = false;
      }).then(function () {
        settingsLoading = false;
        updateSettingControls();
      });
    }
    if (retryBtn) retryBtn.addEventListener("click", loadGeneralSettings);
    loadGeneralSettings();

    // A blank token must stay out of the request so the stored one survives.
    function gather(repairs) {
      var tok = document.getElementById("set-wigle-token");
      var body = {};
      function changed(section, key, value, label) {
        if (rejected.has(section + "." + key)) {
          var shown = typeof value === "boolean" ? (value ? "On" : "Off") :
            value === null ? "Auto" : value === "" ? "No preference" : value;
          repairs.push(label + " · " + shown + ", the saved value could not be read");
        } else if (lastConfirmed[section][key] === value) return;
        if (!body[section]) body[section] = {};
        body[section][key] = value;
      }
      changed("serial", "default_baud", parseInt(valOf("set-serial-baud"), 10), "Default baud");
      if (portPicker && savedPort !== undefined) changed("serial", "default_port", portPicker.value, "Default serial port");
      var flash = valOf("set-flash-baud");
      changed("flash", "flash_baud", flash === "auto" ? null : parseInt(flash, 10), "Flash baud");
      changed("interface", "theme", valOf("set-theme"), "Theme");
      if (loadout && loadout.edited) changed("interface", "loadout", loadout.gather());
      changed("updates", "enabled", chipOn(document.getElementById("set-updates-enabled")), "Check for updates");
      changed("safety", "confirm_dangerous", chipOn(document.getElementById("set-confirm-dangerous")), "Confirm dangerous commands");
      changed("safety", "suppress_all_warnings", chipOn(document.getElementById("set-suppress-warnings")), "Suppress all safety warnings");
      changed("safety", "identify_on_connect", chipOn(document.getElementById("set-identify-on-connect")), "Identify on connect");
      var arrival = chipOn(document.getElementById("set-connect-on-arrival"));
      if (lastConfirmed.safety.connect_on_arrival !== undefined || arrival) {
        changed("safety", "connect_on_arrival", arrival, "Connect boards when they arrive");
      }
      changed("security", "secure_container", chipOn(document.getElementById("set-secure-container")), "Encrypt saved macros");
      changed("vault", "dir", valOf("set-vault-dir"));
      // Only send the token when the user typed a new one (blank field = leave the stored one alone).
      if (tok && tok.value.trim()) body.uploads = { wigle_token: tok.value.trim() };
      return body;
    }
    function valOf(id) { var el = document.getElementById(id); return el ? (el.value || "") : ""; }

    var discardBtn = document.getElementById("set-discard");
    if (discardBtn) discardBtn.addEventListener("click", function () {
      if (settingsLocked()) return;
      if (portPicker && savedPort !== undefined) portPicker.value = savedPort;
      fillSettingsForm(lastConfirmed);
      if (statusEl && statusEl.getAttribute("data-run-only") === "true") return;
      if (retryBtn && !retryBtn.hidden) {
        setStatus("Reload to check which settings were saved.", true);
        return;
      }
      setStatus("Edits discarded.");
      savedShown = true;
    });

    var saveBtn = document.getElementById("set-save");
    if (saveBtn) saveBtn.addEventListener("click", function () {
      if (settingsLocked()) return;
      var repairs = [];
      var changes = gather(repairs);
      if (repairs.length && !window.confirm("Save these choices?\n\n" + repairs.join("\n"))) return;
      settingsWriting = true;
      savedShown = false;
      updateSettingControls();
      setStatus("saving…");
      postJSON("/api/settings", changes).then(function (r) {
        var confirmed = confirmedSettings(r);
        if (!confirmed) {
          setStatus("could not confirm saved settings — your edits are unchanged; reload to check", true);
          if (retryBtn) { retryBtn.textContent = "Reload saved settings"; retryBtn.hidden = false; }
          return;
        }
        hydrate(confirmed, r);
        settingsWriteFeedback(r, "saved ✓");
        savedShown = !r.run_only;
      }).catch(function (err) {
        // The server explains a rejected folder. Any other failure has no detail to show.
        setStatus(typeof err === "string" ? err :
          "Save failed. Your edits are still here. Check the values and try again.", true);
      }).then(function () {
        settingsWriting = false;
        updateSettingControls();
        if ((!document.activeElement || document.activeElement === document.body) && saveBtn.focus) saveBtn.focus();
      });
    });

    var resetBtn = document.getElementById("set-reset");
    if (resetBtn) resetBtn.addEventListener("click", function () {
      if (settingsLocked()) return;
      if (!window.confirm("Reset settings to defaults? Keep the WiGLE token, WDG Wars token, Wardrift key and reporting identity, RuView address and RuView token, scanner boards, receiver corrections, LoRa names and node ID, disclaimer acknowledgement. Keep your Bluetooth history storage choice, vault location, Nmap path, handheld log import folder, BlueJammer control-map path and settings this version does not recognise.\n\nReset the GPS service address, tshark program, SDR program paths, Aircraft decoder folder, aircraft source and range, serial and flash choices, this computer's Wi-Fi and Bluetooth scan switches, LoRa country, networks and sending, LoRa transmit power, scanner country and bands, listening, display, alert sounds and drive logging. Clear My alerts, Silenced, muted categories, drive ignore list and interface mode acknowledgement. Automatic uploads turn off. Update checks turn on. Files and remote recordings stay.\nReset the safety switches. ‘Confirm dangerous commands’ turns on. ‘Suppress all safety warnings’, ‘Connect boards when they arrive’ and ‘Identify boards as soon as they connect’ turn off.\nIf encrypted macros exist, the app cannot check the files, or it has kept an unreadable settings file (settings.unreadable-*.json), ‘Encrypt saved macros’ applies until you choose again. Otherwise, Reset turns off encryption for new macros. Anyone with file access can read plain macros. Existing macros stay as they are.")) return;
      settingsWriting = true;
      savedShown = false;
      updateSettingControls();
      setStatus("resetting…");
      postJSON("/api/settings", { reset: true }).then(function (r) {
        var confirmed = confirmedSettings(r);
        if (!confirmed || r.reset !== true || !Array.isArray(r.removed) || r.removed.length > 64 ||
            !r.removed.every(function (name) { return typeof name === "string"; }) ||
            !Number.isInteger(r.removed_more) || r.removed_more < 0) {
          setStatus("Reset could not be confirmed. Reload settings to check.", true);
          if (retryBtn) { retryBtn.textContent = "Reload saved settings"; retryBtn.hidden = false; }
          return;
        }
        hydrate(confirmed, r);
        var details = r.removed.length ? "Fields reset or removed: " + r.removed.join(", ") :
          "No saved fields changed";
        if (r.removed_more) details += ", and " + r.removed_more + " more fields";
        details += ".";
        if (r.run_only) {
          setStatus("Reset for this run only. Saved settings could not be read. " + details +
            " The saved file was not changed. " +
            (typeof r.problem === "string" ? r.problem : ""), true);
          statusEl.setAttribute("data-run-only", "true");
        } else {
          settingsWriteFeedback(r, "Settings reset. " + details);
        }
        savedShown = !r.run_only;
      }).catch(function (error) {
        if (error === 500) setStatus("Could not save the reset. The previous settings still apply.", true);
        else if (error === "Cannot read the settings safely. Nothing was reset.") setStatus(error, true);
        else {
          setStatus("Reset could not be confirmed. Reload settings to check.", true);
          if (retryBtn) { retryBtn.textContent = "Reload saved settings"; retryBtn.hidden = false; }
        }
      })
        .then(function () { settingsWriting = false; updateSettingControls(); });
    });

    // Only the desktop bridge can open a folder dialog. Keep Browse hidden
    // until the bridge is ready and allow a typed path elsewhere. Choosing a
    // folder edits the draft, so Save and Discard still apply.
    var vaultField = document.getElementById("set-vault-dir");
    var browseBtn = document.getElementById("set-vault-browse");
    function folderBridge() {
      var bridge = window.ccbridge;
      return bridge && typeof bridge.pickFolder === "function" ? bridge : null;
    }
    function showBrowse() { browseBtn.hidden = !folderBridge(); }
    if (vaultField && browseBtn) {
      browseBtn.addEventListener("click", function () {
        var bridge = folderBridge();
        if (!bridge || settingsLocked()) return;
        bridge.pickFolder("firmware_vault", vaultField.value, function (folder) {
          // A cancelled dialog answers with no folder.
          if (typeof folder !== "string" || !folder || settingsLocked()) return;
          vaultField.value = folder;
          markEdited();
        });
      });
      window.addEventListener("ccbridge-ready", showBrowse);
      showBrowse();
    }

    // Updates card — one current client request; aborting it does not stop server work.
    var updStatus = document.getElementById("set-update-status");
    var checkBtn = document.getElementById("set-check-now");
    function updateRequest(url, signal) {
      return fetch(url, { method: "GET", signal: signal, credentials: "same-origin", cache: "no-store",
        redirect: "error" }).then(function (response) {
        if (!response.ok) throw new Error("Update request failed");
        return response.json();
      });
    }
    if (updStatus && checkBtn) {
      updStatus.setAttribute("role", "status");
      var updatesTransport = window.CCUpdatesTransport.create({
        fetch: window.fetch.bind(window),
        csrfToken: function () { return window.CSRF_TOKEN || ""; }
      });
      var updatesCard = window.CCUpdatesCard.create({
        getVersion: function (signal) { return updateRequest("/api/version", signal); },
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
          if (state.installation) {
            var notice = document.createElement("div");
            notice.textContent = state.installation;
            updStatus.appendChild(notice);
          }
        }
      });
      var settingsView = document.getElementById("view-settings");
      var installStatus, visibleRead, refreshTimer, installTimer;
      function stopReading() {
        clearTimeout(refreshTimer);
        clearTimeout(installTimer);
        if (visibleRead) visibleRead.abort();
        visibleRead = null;
      }
      function readUpdates() {
        if (document.hidden || !settingsView.classList.contains("on")) {
          stopReading();
          return;
        }
        if (visibleRead) return;
        var controller = new AbortController();
        visibleRead = controller;
        if (!installStatus) {
          installStatus = document.createElement("div");
          installStatus.setAttribute("role", "status");
          installStatus.className = "kv";
          updStatus.insertAdjacentElement("afterend", installStatus);
        }
        installTimer = setTimeout(function () {
          controller.abort();
          installStatus.textContent = window.CCUpdatesCard.updateNotice(null);
        }, 30000);
        updateRequest("/api/updates/install", controller.signal).catch(function () {
          return null;
        }).then(function (reply) {
          if (controller.signal.aborted) return;
          clearTimeout(installTimer);
          installStatus.textContent = window.CCUpdatesCard.updateNotice(reply);
        });
        var until = performance.now() + 30000;
        function refresh() {
          updatesCard.refresh().then(function (waiting) {
            if (waiting && !controller.signal.aborted && performance.now() < until) {
              refreshTimer = setTimeout(refresh, 2000);
            }
          });
        }
        refresh();
      }
      checkBtn.addEventListener("click", function () {
        clearTimeout(refreshTimer);
        updatesCard.check();
      });
      new MutationObserver(readUpdates).observe(settingsView, { attributes: true, attributeFilter: ["class"] });
      document.addEventListener("visibilitychange", readUpdates);
      window.addEventListener("pagehide", function () { stopReading(); updatesCard.suspend(); });
      window.addEventListener("pageshow", function () { updatesCard.resume(); readUpdates(); });
      updatesCard.start();
      readUpdates();
    }
  }
  ctx.settingsWriteFeedback = settingsWriteFeedback;
  return initSettings;
};
