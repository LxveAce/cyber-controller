window.CCViews = window.CCViews || {};
window.CCViews["terminal"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { ensureSocket, replacePickerRows, sendCommand, bindTerminal, getJSON, postJSON } = ctx;

  function clearButton(term) {
    var button = document.createElement("button");
    button.type = "button";
    button.className = "btn sm";
    button.textContent = "Clear";
    button.title = "Clear only this display";
    button.addEventListener("click", function () { term.textContent = ""; });
    return button;
  }

  function reportHistory() {
    var section = document.createElement("div");
    var note = document.createElement("p");
    note.className = "dim";
    note.textContent = "Clear empties only this pane. The app keeps up to 500 recent serial lines " +
      "(128 KiB total across all ports) in memory for diagnostic reports from this run.";
    var exclude = document.createElement("button");
    exclude.type = "button";
    exclude.className = "btn sm";
    exclude.textContent = "Exclude earlier serial lines";
    var status = document.createElement("span");
    status.setAttribute("role", "status");
    exclude.addEventListener("click", function () {
      if (!window.confirm("Exclude all serial lines received so far on every port from future reports? " +
        "You can’t undo this. Displays, logs and existing reports stay unchanged.")) return;
      exclude.disabled = true;
      status.textContent = "Updating report history…";
      postJSON("/api/diagnostics/terminal-history", { scope: "all_ports" }).then(function (data) {
        if (!data || data.ok !== true) throw new Error();
        status.textContent = "Future reports will use only new serial lines from all ports.";
      }).catch(function (error) {
        status.textContent = error === "not_here" ? "Use the app on this computer in local-only mode." :
          "Could not confirm the change. Check the report before sharing it.";
      }).finally(function () { exclude.disabled = false; });
    });
    var row = document.createElement("div");
    row.className = "row";
    row.appendChild(exclude);
    row.appendChild(status);
    section.appendChild(note);
    section.appendChild(row);
    return section;
  }

  // Each port keeps its own terminal across changes of selection.
  function initTerminal() {
    var listEl = document.getElementById("reform-termlist");
    var panesEl = document.getElementById("reform-termpanes");
    if (!listEl || !panesEl) return;
    panesEl.appendChild(reportHistory());
    var built = {};   // port -> true (pane already built)
    var activePort = null;
    var lastConnected = null;   // last device list seen (null = not synced yet)
    // The host shell needs explicit permission from /api/host-shell.
    var HOST = "__hostshell__";
    var hostShellEnabled = false;
    var activateHost = null;

    function selectPort(port) {
      activePort = port;
      var empty = document.getElementById("reform-term-empty");
      if (empty) empty.hidden = port !== null;
      listEl.querySelectorAll(".termrow").forEach(function (r) {
        r.classList.toggle("on", r.dataset.term === port);
        r.setAttribute("aria-pressed", String(r.dataset.term === port));
      });
      panesEl.querySelectorAll(".rterm-pane").forEach(function (p) { p.style.display = p.dataset.term === port ? "block" : "none"; });
      if (port === HOST && activateHost) activateHost();
    }
    function buildHostPane() {
      if (built[HOST]) return;
      built[HOST] = true;
      var pane = document.createElement("div");
      pane.className = "rterm-pane"; pane.dataset.term = HOST; pane.style.display = "none";
      var head = document.createElement("div"); head.className = "between";
      head.innerHTML = '<h3 style="margin:0 0 8px"><span class="t">Local — host shell</span> <span class="dim">· this machine</span></h3>';
      var term = document.createElement("div"); term.className = "term termbig"; term.style.whiteSpace = "pre-wrap"; term.tabIndex = 0; term.setAttribute("aria-label", "Host shell output");
      head.appendChild(clearButton(term));
      var inp = document.createElement("div"); inp.className = "terminput"; inp.style.marginTop = "8px";
      inp.innerHTML = '<span class="pr">$</span>';
      var field = document.createElement("input");
      field.className = "field mono"; field.setAttribute("aria-label", "Host command"); field.placeholder = "run a host command on this machine…";
      var btn = document.createElement("button"); btn.className = "btn"; btn.textContent = "Run";
      var row = document.createElement("div");
      row.className = "row";
      var status = document.createElement("span");
      status.setAttribute("role", "status");
      var reopen = document.createElement("button");
      reopen.type = "button";
      reopen.className = "btn sm";
      reopen.textContent = "Reopen shell";
      row.appendChild(status);
      row.appendChild(reopen);
      var socket = ctx.socket;
      var state = "initial";

      function renderHost() {
        var connected = socket && socket.connected;
        field.disabled = btn.disabled = state !== "open" || !connected;
        reopen.hidden = state !== "ended" && state !== "refused";
        reopen.disabled = reopen.hidden || !connected;
        if (state === "ended") {
          status.textContent = connected ? "Local shell session ended. Reopen to start a new session." :
            "Local shell session ended. Waiting for the connection to return…";
        } else if (state === "refused") {
          status.textContent = "The local shell did not open.";
        } else if (state === "opening") {
          status.textContent = "Opening local shell…";
        } else {
          status.textContent = connected ? "" : "Waiting for a connection…";
        }
      }
      function openHostShell() {
        if (!socket || !socket.connected || state === "opening" || state === "open") return;
        state = "opening";
        renderHost();
        socket.emit("host_shell_open", { csrf: window.CSRF_TOKEN || "" });
      }
      activateHost = function () {
        if (activePort === HOST && state === "initial") openHostShell();
        else renderHost();
      };
      reopen.addEventListener("click", openHostShell);
      if (socket) {
        socket.on("disconnect", function () {
          if (state === "open" || state === "opening") state = "ended";
          renderHost();
        });
        socket.on("connect", activateHost);
        socket.on("host_shell_status", function (msg) {
          if (!socket.connected || !msg) return;
          if (state === "opening") state = msg.open === true ? "open" : "refused";
          else if (state === "open" && msg.open === false) state = "ended";
          renderHost();
        });
        socket.on("host_shell_output", function (msg) {
          if (!msg) return;
          term.textContent += msg.text || "";
          if (term.textContent.length > 20000) term.textContent = term.textContent.slice(-20000);
          term.scrollTop = term.scrollHeight;
        });
      }
      renderHost();
      function doRun() {
        var cmd = field.value || "";
        if (state !== "open" || !socket.connected || !cmd.trim()) return;
        socket.emit("host_shell_input", { data: cmd + "\n", csrf: window.CSRF_TOKEN || "" });
        field.value = "";
      }
      btn.addEventListener("click", doRun);
      field.addEventListener("keydown", function (e) { if (e.key === "Enter") doRun(); });
      inp.appendChild(field); inp.appendChild(btn);
      pane.appendChild(head); pane.appendChild(term);
      pane.appendChild(row); pane.appendChild(inp);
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
      head.appendChild(clearButton(term));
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
      ensureSocket();
      buildHostPane();
      renderList(lastConnected || []);            // the host shell is independent of device discovery
      if (!activePort) selectPort(HOST);           // preserve any active serial tab
    }).catch(function () { /* probe unavailable -> no Local tab, serial terminals unaffected */ });
  }
  initTerminal();
};
