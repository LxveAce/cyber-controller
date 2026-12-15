window.CCViews = window.CCViews || {};
window.CCViews["operate-console"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const {
    appendLine, refreshSafetyState, unbindTerminalEl, bindTerminal, getJSON, huntSelection
  } = ctx;

  // Keep the response body and HTTP status together. A 403 can ask
  // for confirmation, while a 409 can mean the board is at its gate.
  // Showing the wrong action here could cause an unintended write.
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
      // Category controls styling. The server supplies the danger label separately.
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
      unbindTerminalEl(termEl);   // detach the old port before its output can appear under another device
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

    // Disconnected ports cannot remain available for new commands.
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
      localDraft = draft; grid.dataset.loaded = ""; window.__opSyncDevices(ctx.lastDevices);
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

  Object.assign(ctx, { postForAnswer, sendCommand });
};
