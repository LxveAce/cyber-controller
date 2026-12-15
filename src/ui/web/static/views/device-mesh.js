window.CCViews = window.CCViews || {};
window.CCViews["device-mesh"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { getJSON, postJSON } = ctx;

  function showReadiness(status) {
    var notice = document.getElementById("mesh-nodes-readiness");
    if (!notice) return;
    if (status.usable === true) {
      notice.className = "field-note";
      notice.textContent = "Wireless node support is available.";
      return;
    }
    notice.className = "notebar warnbar";
    notice.textContent = status.usable === false
      ? status.why || "Wireless nodes are unavailable."
      : "Wireless node availability could not be confirmed.";
  }

  function initNodes() {
    var body = document.getElementById("mesh-nodes-body");
    var state = document.getElementById("mesh-nodes-state");
    if (!body) return;
    getJSON("/api/nodes-status").then(function (d) {
      showReadiness(d);
      var unlocked = d.unlocked === true;
      if (state) state.textContent = unlocked ? "vault unlocked" : "vault locked";
      if (!unlocked) {
        body.innerHTML = '<div class="card2">Unlock the access gate to manage nodes.</div>';
        return;
      }
      renderNodes(body, d.rows || [], d.gateways || []);
    }).catch(function () {
      showReadiness({});
      if (state) state.textContent = "vault status unknown";
      body.textContent = "Node status unavailable.";
    });
  }
  function renderNodes(body, rows, gateways) {
    var options = gateways.filter(function (g) {
      return g && typeof g.port === "string" && g.port.trim();
    });
    var tableRows = rows.length ? rows.map(function (r) {
      var id = r.node_id != null ? r.node_id : "—";
      var attached = !!r.attached;
      var stateTxt = attached ? "attached locally" : "detached";
      var gw = attached ? esc(r.port || "—") : "—";
      var attachBtn = attached
        ? '<button class="btn sm" data-act="detach" data-id="' + esc(id) + '">Detach</button>'
        : '<button class="btn sm" data-act="attach" data-id="' + esc(id) + '"' + (options.length ? '' : ' disabled title="open a gateway in Devices first"') + '>Attach locally</button>';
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
        '<label class="dim" for="mesh-gw" style="font-size:11px">Gateway</label>' +
        '<select class="field" id="mesh-gw" style="width:auto"></select>' +
        '<span class="dim" style="font-size:11px">Attaching a node in the app does not confirm wireless contact.</span>' +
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
    gwSel.disabled = !options.length;
    if (!options.length) gwSel.innerHTML = '<option value="">Open a gateway in Devices first</option>';
    options.forEach(function (g) {
      var option = document.createElement("option");
      option.value = g.port;
      var name = typeof g.name === "string" && g.name.trim();
      option.textContent = name && name !== g.port ? name + " (" + g.port + ")" : g.port;
      gwSel.appendChild(option);
    });
    function act(path, payload) {
      if (msg) { msg.style.color = "var(--dim)"; msg.textContent = "working…"; }
      postJSON(path, payload).then(function (status) {
        showReadiness(status);
        if (msg) msg.textContent = "Refreshing node status…";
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
};
