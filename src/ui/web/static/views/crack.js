window.CCViews = window.CCViews || {};
window.CCViews["crack"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const {
    postJSON, getJSON, whenFirstShown, nativePick, revealNativeControls, ensureSocket,
    notifyDesktop
  } = ctx;
  function removeJSON(url) {
    return fetch(url, {
      method: "DELETE", credentials: "same-origin",
      headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }
    }).then(function (response) {
      return response.json().then(function (data) {
        return response.ok ? data : Promise.reject(data.error || response.status);
      });
    });
  }

  // Detecting or installing a tool never grants consent to run it.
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
    // Defender may flag optional tools as potentially unwanted software.
    if (dfn.is_windows && dfn.pua_on) {
      html +=
        '<div class="dim" style="font-size:11px;margin:4px 0">Windows Defender flags these standard tools as PUA and deletes them unless you add a one-time exclusion for CC\'s tools folder (that folder only). Prefer not to? The native cracker already does the job.</div>' +
        '<div class="row" style="align-items:center;gap:6px;margin:4px 0">' +
        '<input class="field mono" id="crack-excl-cmd" readonly style="flex:1;font-size:10.5px" value="' + esc(dfn.exclusion_command || "") + '">' +
        '<button class="btn sm" id="crack-excl-copy">Copy</button>' +
        '<button class="btn sm" id="crack-excl-add">Add exclusion (admin)</button></div>';
    }
    // Bundled packs work offline without contacting a vendor.
    packs.forEach(function (p) {
      html += '<div class="row" style="align-items:center;margin:4px 0;font-size:11px">' +
        '<span style="flex:1"><b>' + esc(p.tool) + '</b> ' + esc(p.version) + ' &#8212; bundled, encrypted, no download. Enable to unpack it and use its full CLI.</span>' +
        '<button class="btn sm" data-enable="' + esc(p.name) + '">Enable</button></div>';
    });
    // Avoid duplicate entries when the same tool also has a bundled pack.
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

    // Changes to Defender settings require a separate user action.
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

  // The catalog omits files the user added from other folders.
  function initWordlists() {
    var sel = document.getElementById("wl-select");
    if (!sel) return;
    var panel = document.getElementById("wl-catalog-panel");
    var foot = document.getElementById("wl-foot");
    var removeBtn = document.getElementById("wl-remove");
    var removeStatus = document.getElementById("wl-remove-status");
    var installed = [];
    var byoEntries = [];   // keep local choices across catalog refreshes
    function selectedInstalled() {
      return installed.filter(function (w) { return (w.path || w.name) === sel.value; })[0];
    }
    function updateRemove() { if (removeBtn) removeBtn.disabled = !selectedInstalled(); }
    function wlOption(w, group) {
      var size = w.size_human ? " (" + esc(w.size_human) + ")" : "";
      return '<option value="' + esc(w.path || w.name) + '">' + esc(w.name) + size + (group ? " · " + group : "") + "</option>";
    }
    function load() {
      var prev = sel.value;
      // Keep the user's paths across refreshes, but hide files the server
      // confirms are missing or unreadable. If the selection disappears,
      // tell the user instead of silently picking a different file. A failed
      // check says nothing about file availability, so a network error must
      // leave the existing choices intact.
      var byoCheck = byoEntries.length
        ? postJSON("/api/wordlists/byo/validate", { paths: byoEntries.map(function (e) { return e.path; }) })
            .then(function (r) { return (r && r.valid) || null; })
            .catch(function () { return null; })
        : Promise.resolve([]);
      Promise.all([getJSON("/api/wordlists"), byoCheck]).then(function (res) {
        var d = res[0];
        installed = d.installed || [];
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
        // The catalog only lists files in its own directory. Restore valid
        // local entries so a refresh cannot silently change the selection.
        byoEntries.forEach(function (e) {
          opts.push('<option value="' + esc(e.path) + '">' + esc(e.name) + " · BYO</option>");
        });
        sel.innerHTML = opts.length ? opts.join("") : '<option>no wordlists &#8212; Get more&#8230; or Bring your own&#8230;</option>';
        var stillThere = prev && Array.prototype.some.call(sel.options, function (o) { return o.value === prev; });
        if (stillThere) sel.value = prev;   // preserve the selection instead of silently jumping to the first
        updateRemove();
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
      }).catch(function () { sel.innerHTML = '<option>wordlist listing unavailable</option>'; installed = []; updateRemove(); });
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
        // User files stay in place. Their paths won't appear in a directory
        // listing, so the selected option needs the validated full path
        // even when its label only shows a filename.
        var resolved = (r && r.path) || p;
        var name = resolved.replace(/\\/g, "/").split("/").pop() || resolved;
        // remember the entry for the next refresh
        if (!byoEntries.some(function (e) { return e.path === resolved; })) {
          byoEntries.push({ path: resolved, name: name });
        }
        var opt = document.createElement("option");
        opt.value = resolved;
        opt.textContent = name + " · BYO";
        sel.appendChild(opt);
        sel.value = resolved;
        updateRemove();
        if (foot) { foot.style.color = "var(--green)"; foot.textContent = "✓ added + selected " + name; }
        byoPath.value = ""; byoRow.hidden = true;
      }).catch(function (err) {
        if (foot) { foot.style.color = "var(--amber)"; foot.textContent = "✗ " + (typeof err === "string" ? err : "couldn't add that file"); }
      });
    }
    if (byoAdd) byoAdd.addEventListener("click", addByo);
    if (byoPath) byoPath.addEventListener("keydown", function (e) { if (e.key === "Enter") addByo(); });
    // Only the desktop bridge can supply an absolute path from the dialog.
    var byoBrowse = document.getElementById("wl-byo-browse");
    if (byoBrowse) byoBrowse.addEventListener("click", function () {
      nativePick("wordlist", function (path) { byoPath.value = path; addByo(); });
    });
    revealNativeControls();   // in case the bridge was already ready before this init ran
    var refreshBtn = document.getElementById("wl-refresh");
    if (refreshBtn) refreshBtn.addEventListener("click", load);
    sel.addEventListener("change", updateRemove);
    if (removeBtn) removeBtn.addEventListener("click", function () {
      var chosen = selectedInstalled();
      if (!chosen || !window.confirm("Remove installed wordlist " + chosen.name + " from this computer?")) return;
      removeBtn.disabled = true;
      removeJSON("/api/wordlists/" + encodeURIComponent(chosen.name)).then(function () {
        if (removeStatus) { removeStatus.style.color = "var(--green)"; removeStatus.textContent = "Removed " + chosen.name + "."; }
        load();
      }).catch(function (error) {
        if (removeStatus) { removeStatus.style.color = "var(--amber)"; removeStatus.textContent = String(error); }
        updateRemove();
      });
    });
    load();
  }

  // The table and Run card share a selection. Consent is separate.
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

  // Only this computer receives a local file result with a key. Saved
  // capture events reach all browsers and omit the key. Use this browser's
  // own list and disclosure notice for those events. A failed list read
  // leaves the result unknown.
  function recoveredLine(m, listed) {
    var row = null;
    if (!(m.password || m.password_hex) && listed) {
      row = listed.captures.filter(function (c) { return c.key === m.key; })[0] || null;
    }
    var from = row || m;
    var name = m.ssid || (row && (row.cracked_ssid || row.ssid)) || "";
    if (from.password_hex) return "RECOVERED → " + name + " : not text, bytes in hex: " + from.password_hex;
    if (from.password) return "RECOVERED → " + name + " : " + from.password;
    if (!listed) return "RECOVERED → " + name + ". The list of captures could not be read, so its key is not shown here.";
    return "RECOVERED → " + name + ". " + (listed.note || "Captured Handshakes holds no key for it now.");
  }

  // A shared capture can have different visible fields in each browser.
  function initCaptures() {
    var body = document.getElementById("crack-captures-body");
    if (!body) return;
    // Only local requests can receive recovered keys. When keys_shown
    // is false, keys_note explains where they are available. An empty
    // password alone cannot establish that no key exists.
    function keysNoteWords(d) {
      if (d.keys_shown !== false) return "";
      return typeof d.keys_note === "string" && d.keys_note ? d.keys_note :
        "The app did not send the recovered keys to this browser, and did not say why.";
    }
    function pwCell(c) {
      if (c.crack_status === "cracked" && c.key_withheld === true) {
        return '<td class="dim">recovered &#8212; shown only at this computer</td>';
      }
      if (c.crack_status === "cracked" && c.password_hex) {
        // Label binary keys as hex so the display cannot be mistaken
        // for a password made up of hexadecimal characters.
        return '<td class="con mono" title="This key is not text. These are its bytes in hex.">' +
          '<span class="dim">bytes (hex) </span>' + esc(c.password_hex) + "</td>";
      }
      if (c.crack_status === "cracked" && c.password) return '<td class="con mono">' + esc(c.password) + "</td>";
      if (c.crack_status === "running") return '<td style="color:var(--amber)">cracking&#8230;</td>';
      return '<td class="dim">&#8212;</td>';
    }
    var lastList = [];
    var removeStatus = document.getElementById("captures-remove-status");
    // The server may withhold keys. Keep its explanation by the table
    // even when there was no notice on the first read.
    var keysNote = null;
    function sayKeysNote(words) {
      if (!keysNote && words && removeStatus && removeStatus.parentNode) {
        keysNote = document.createElement("div");
        keysNote.className = "footnote";
        removeStatus.parentNode.insertBefore(keysNote, removeStatus);
      }
      if (keysNote) { keysNote.textContent = words; keysNote.hidden = !words; }
    }
    function render(list) {
      lastList = list;
      if (!list.length) {
        body.innerHTML = '<tr><td class="off" colspan="7">no captures yet &#8212; they auto-log as your devices capture handshakes / PMKIDs</td></tr>';
        return;
      }
      body.innerHTML = list.map(function (c, i) {
        var st = [];
        if (c.crackable) st.push("cursor:pointer");
        if (crackSel && crackSel.key === c.key) st.push("background:#141b24");
        var style = st.length ? ' style="' + st.join(";") + '"' : "";
        return "<tr data-i=\"" + i + "\"" + style + "><td>" + esc(c.ssid || "—") + '</td><td class="mono dim">' + esc(c.bssid || "—") +
          "</td><td>" + esc(c.type || "—") + '</td><td class="mono">' + esc(c.source || "—") +
          '</td><td class="dim">' + esc(c.captured || "—") + "</td>" + pwCell(c) +
          '<td><button class="btn sm" type="button" data-remove="">Remove</button></td></tr>';
      }).join("");
    }
    body.addEventListener("click", function (e) {
      var tr = e.target.closest("tr[data-i]");
      if (!tr) return;
      var c = lastList[parseInt(tr.getAttribute("data-i"), 10)];
      var button = e.target.closest("button[data-remove]");
      if (button) {
        if (!c || !window.confirm("Remove this capture from the local list? Its source file will remain where it is.")) return;
        button.disabled = true;
        removeJSON("/api/captures/" + encodeURIComponent(c.key)).then(function (answer) {
          if (crackSel && crackSel.key === c.key) crackSelect(null);
          if (removeStatus) {
            removeStatus.style.color = answer.saved === false ? "var(--amber)" : "var(--green)";
            removeStatus.textContent = answer.saved === false
              ? "Removed for now, but the change could not be saved. " + (answer.problem || "")
              : "Capture removed from the local list.";
          }
          load();
        }).catch(function (error) {
          button.disabled = false;
          if (removeStatus) { removeStatus.style.color = "var(--amber)"; removeStatus.textContent = String(error); }
        });
        return;
      }
      if (c && c.crackable) { crackSelect(c); render(lastList); }
    });
    // A successful read can have an empty notice. Reserve null for
    // a failed read so the two cases remain distinct.
    function load() {
      return getJSON("/api/captures").then(function (d) {
        var rows = d.captures || [];
        var note = keysNoteWords(d);
        rows.forEach(function (c) { c.key_withheld = d.keys_shown === false && c.crack_status === "cracked"; });
        sayKeysNote(note);
        render(rows);
        // keep the loaded capture's live status (e.g. it just cracked) in sync
        if (crackSel) {
          var still = rows.filter(function (x) { return x.key === crackSel.key; })[0];
          if (!still) crackSelect(null);
        }
        return { captures: rows, note: note };
      }).catch(function () {
        body.innerHTML = '<tr><td class="er" colspan="7">captures unavailable</td></tr>';
        return null;
      });
    }
    window.__ccRefreshCaptures = load;   // the rail handler re-pulls this when CRACK is opened
    // The CSV contains display fields only. Secrets must stay out of the export.
    // A same-origin download uses the session cookie without navigating away.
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

  // A selection alone never grants consent.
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
    if (ctx.socket) {
      ctx.socket.on("crack_log", function (m) { if (m) logLine(m.line || ""); });
      ctx.socket.on("crack_done", function (m) {
        var listed = window.__ccRefreshCaptures ? window.__ccRefreshCaptures() : Promise.resolve(null);
        if (m && m.cracked) {
          if (m.password || m.password_hex) logLine(recoveredLine(m, null), "ok");
          else listed.then(function (d) { logLine(recoveredLine(m, d), "ok"); });
          // Only the network name belongs in a desktop notice. Never include a password.
          notifyDesktop("Key recovered", (m.ssid || m.key || "handshake") + " cracked");
        } else if (m) {
          logLine("[done] " + (m.detail || "key not in wordlist"), "wa");
          notifyDesktop("Crack finished", m.detail || "key not in wordlist");
        }
        running(false);
      });
    }
    runBtn.addEventListener("click", function () {
      if (!crackSel || !consent || !consent.checked) return;
      var wl = document.getElementById("wl-select");
      var wordlist = wl && wl.value ? wl.value : "";
      if (logEl) { logEl.innerHTML = ""; if (logEl._ccPane) logEl._ccPane.clearEvicted(); }   // a cleared pane has no missing history to report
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
  return function () {
    initWordlists();
    initCaptures();
    initCrackRun();
  };
};
