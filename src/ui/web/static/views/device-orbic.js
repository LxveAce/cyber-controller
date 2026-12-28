window.CCViews = window.CCViews || {};
window.CCViews["device-orbic"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { getJSON, postJSON } = ctx;

  // Rayhunter reports possible cell-site simulators on the Orbic.
  function orbicLog(text, isErr) {
    var p = document.getElementById("orbic-log");
    if (!p) return;
    p.style.display = "block";
    p.textContent = text || "";
    p.style.color = isErr ? "var(--red)" : "";
  }
  // postJSON gives up the body of a refusal, and the review comes in one. No password is sent for it.
  function installReview() {
    return fetch("/api/rayhunter/install", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      credentials: "same-origin",
      body: "{}",
    }).then(function (r) { return r.json(); });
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
          if (!x || typeof x.html !== "string" || !x.html.trim()) {
            orbicLog("No HTML report available.", true);
            return;
          }
          var a = document.createElement("a");
          var url = URL.createObjectURL(new Blob([x.html], { type: "text/html;charset=utf-8" }));
          setTimeout(function () { URL.revokeObjectURL(url); }, 30000);
          a.href = url;
          a.download = "rayhunter-report.html";
          a.click();
        }).catch(function () { orbicLog("Could not start the report download.", true); });
        return;
      }
      var btn = e.target.closest("#orbic-install");
      if (!btn) return;
      e.preventDefault();
      var pwEl = document.getElementById("orbic-pw");
      var pw = pwEl ? pwEl.value : "";
      if (!pw) { orbicLog("Enter the Orbic's admin / WiFi password first.", true); return; }
      btn.disabled = true;
      orbicLog("Checking the network and the device…");
      installReview().then(function (asked) {
        if (!asked.confirm) return Promise.reject(asked.message || asked.error);
        if (!window.confirm(asked.review)) {
          orbicLog("");
          btn.disabled = false;
          return null;
        }
        btn.textContent = "Installing…";
        orbicLog("Installing rayhunter over the network… (~1 min, the Orbic reboots at the end)");
        return postJSON("/api/rayhunter/install", { admin_password: pw, confirm: asked.confirm });
      }).then(function (r) {
        if (!r) return;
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
};
