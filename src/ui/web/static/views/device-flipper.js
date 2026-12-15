window.CCViews = window.CCViews || {};
window.CCViews["device-flipper"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { getJSON, postJSON } = ctx;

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
};
