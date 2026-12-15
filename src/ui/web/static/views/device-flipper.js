window.CCViews = window.CCViews || {};
window.CCViews["device-flipper"] = function (ctx) {
  "use strict";
  const { getJSON, postJSON } = ctx;

  function addText(parent, className, value) {
    var element = document.createElement("div");
    element.className = className;
    element.textContent = value;
    parent.appendChild(element);
    return element;
  }

  function flipperLog(text, isErr) {
    var pre = document.getElementById("flipper-log");
    if (!pre) return;
    pre.style.display = "block";
    pre.textContent = text || "";
    pre.style.color = isErr ? "var(--red)" : "";
  }

  function runFlipperOp(entry) {
    var op = entry.op;
    var reqBody = { op: op };
    if (op === "backup" || op === "restore") {
      var p = window.prompt(op === "backup" ?
        "Backup the Flipper's internal storage to which folder on this PC?" :
        "Restore from which folder on this PC?", "");
      if (!p) return;
      reqBody.path = p;
    }
    if (entry.destructive || op === "update") {
      if (!window.confirm((entry.help || "This affects the Flipper.") + "\n\nProceed?")) return;
      reqBody.confirm = true;
    }
    flipperLog("Running " + op + " ... (watch the Flipper screen for prompts)");
    postJSON("/api/qflipper/control", reqBody).then(function (d) {
      flipperLog((d.log || []).join("\n") + "\n" +
        (d.ok ? (op + " complete.") : (op + " failed (rc " + d.rc + ").")), !d.ok);
    }).catch(function (err) {
      flipperLog(op + " failed: " + (typeof err === "string" ? err : JSON.stringify(err)), true);
    });
  }

  function renderFlipper(d) {
    var body = document.getElementById("flipper-body");
    var status = document.getElementById("flipper-status");
    if (!body) return;
    var hasCli = Boolean(d.cli);
    if (status) status.textContent = hasCli ? "qFlipper-cli found" :
      (d.gui ? "qFlipper GUI only" : "qFlipper not installed");
    body.replaceChildren();
    if (!hasCli) {
      addText(body, "card2", d.gui ?
        "The qFlipper app with a window is installed, but qFlipper-cli was not found. CC needs the CLI to flash firmware or manage the Flipper from this card. The app with a window can install a package by hand." :
        "CC needs qFlipper-cli to flash Flipper firmware and manage the device. Install it once to use these controls.");
      if (d.can_provision) {
        var install = document.createElement("button");
        install.className = "btn acc";
        install.style.marginTop = "8px";
        install.setAttribute("data-flip", "install");
        install.textContent = "Get qFlipper-cli";
        body.appendChild(install);
      } else {
        addText(body, "card2", "Install qFlipper-cli from flipperzero.one/update and make it available on PATH, then reopen this card.").style.marginTop = "8px";
      }
      return;
    }
    addText(body, "kv mono muted", "qFlipper-cli found (" + (d.source || "local") + ")");
    var row = document.createElement("div");
    row.className = "row";
    row.style.marginTop = "8px";
    row.style.gap = "6px";
    row.style.flexWrap = "wrap";
    (d.control_ops || []).forEach(function (op) {
      if (!["update", "backup", "restore", "erase", "wipe"].includes(op.op)) return;
      var button = document.createElement("button");
      button.className = op.destructive ? "btn danger" : "btn";
      button.textContent = op.label;
      button.addEventListener("click", function () { runFlipperOp(op); });
      row.appendChild(button);
    });
    body.appendChild(row);
    addText(body, "card2", "qFlipper-cli finds the Flipper over USB; no COM port is needed. Live serial control is under Operate & Terminal.").style.marginTop = "6px";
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
      if (!btn || btn.getAttribute("data-flip") !== "install") return;
      e.preventDefault();
      btn.disabled = true;
      btn.textContent = "Downloading qFlipper...";
      flipperLog("Downloading and verifying qFlipper (~65 MB)...");
      postJSON("/api/qflipper/install", {}).then(function (d) {
        flipperLog((d.log || []).join("\n") + "\nqFlipper ready.");
        initFlipper();
      }).catch(function (err) {
        flipperLog("Install failed: " + (typeof err === "string" ? err : JSON.stringify(err)), true);
        btn.disabled = false;
        btn.textContent = "Get qFlipper-cli";
      });
    });
    initFlipper();
  })();
};
