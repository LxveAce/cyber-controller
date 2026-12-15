window.CCViews = window.CCViews || {};
window.CCViews["terminal"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { ensureSocket, replacePickerRows, sendCommand, bindTerminal, getJSON } = ctx;

  // Each port keeps its own terminal across changes of selection.
  function initTerminal() {
    var listEl = document.getElementById("reform-termlist");
    var panesEl = document.getElementById("reform-termpanes");
    if (!listEl || !panesEl) return;
    var built = {};   // port -> true (pane already built)
    var activePort = null;
    var lastConnected = null;   // last device list seen (null = not synced yet)
    // The host shell needs explicit permission from /api/host-shell.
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
      if (ctx.socket) ctx.socket.emit("host_shell_open", { csrf: window.CSRF_TOKEN || "" });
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
        if (ctx.socket) ctx.socket.emit("host_shell_input", { data: cmd + "\n", csrf: window.CSRF_TOKEN || "" });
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
      // Prefer the current selection. The host shell is the fallback only when no port remains.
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

    // Only an opted-in loopback session can offer the Local tab.
    getJSON("/api/host-shell").then(function (d) {
      if (!d || !d.enabled) return;
      hostShellEnabled = true;
      buildHostPane();
      ensureSocket();
      if (ctx.socket) {
        ctx.socket.on("host_shell_output", function (msg) {
          if (!msg || !hostOutEl) return;
          hostOutEl.textContent += msg.text || "";
          if (hostOutEl.textContent.length > 20000) hostOutEl.textContent = hostOutEl.textContent.slice(-20000);
          hostOutEl.scrollTop = hostOutEl.scrollHeight;
        });
      }
      renderList(lastConnected || []);            // the host shell is independent of device discovery
      if (!activePort) selectPort(HOST);           // preserve any active serial tab
    }).catch(function () { /* probe unavailable -> no Local tab, serial terminals unaffected */ });
  }
  initTerminal();
};
