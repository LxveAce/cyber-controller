window.CCViews = window.CCViews || {};
window.CCViews["device-fw"] = function (ctx) {
  "use strict";
  const {
    replacePickerRows, devicePickerRow, getJSON, appendLine, ensureSocket, postJSON,
    notifyDesktop
  } = ctx;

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

  // A flash may require a variant choice after the initial request.
  function initFirmware() {
    var portsBody = document.getElementById("fw-ports");
    var portMsg = document.getElementById("fw-port-msg");
    var logEl = document.getElementById("fw-log");
    var bar = document.getElementById("fw-bar");
    if (!portsBody) return;
    var fwPort = null;

    // Search and category filters only affect visibility. Opening a
    // matching group must leave the firmware selection alone.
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
        // A match inside a collapsed group would be invisible during a search.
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
    // Keep the raw esptool output in the log. Only phase changes belong in the status line.
    function phaseOf(msg) {
      var m = (msg || "").toLowerCase();
      if (m.indexOf("connecting") !== -1) return "Connecting to the board…";
      if (m.indexOf("chip is") !== -1 || m.indexOf("detecting chip") !== -1) return "Board detected — preparing…";
      if (m.indexOf("erasing") !== -1 || m.indexOf("erase") !== -1) return "Erasing flash…";
      if (m.indexOf("writing") !== -1 || m.indexOf("wrote ") !== -1) return "Writing firmware…";
      if (m.indexOf("hash of data verified") !== -1 || m.indexOf("verify") !== -1) return "Verifying…";
      if (m.indexOf("hard resetting") !== -1 || m.indexOf("leaving") !== -1) return "Finishing up…";
      return null;   // unrelated output leaves the current phase visible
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
    if (ctx.socket) ctx.socket.on("flash_progress", function (d) {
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
};
