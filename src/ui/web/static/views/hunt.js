window.CCViews = window.CCViews || {};
window.CCViews["hunt"] = function (ctx) {
  "use strict";
  const esc = ctx.esc;
  const { activateNav, ageOf } = ctx;

  var huntSelection = window.CCTargetSelection.mount({
    host: document.querySelector('.view[data-view="hunt"]'),
    onDraftChange: function (state) { if (window.__opSyncDraft) window.__opSyncDraft(state); },
    openOperate: function (draft) {
      if (!draft || !window.__opOpenDraft) return;
      window.__opOpenDraft(draft);
      activateNav(document.querySelector('.navitem[data-view="operate"]'), false);
      document.querySelector('.view[data-view="operate"] .subtabs [data-sub="console"]').click();
      document.getElementById("op-device").focus();
    },
  });
  var targetSnapshots = window.CCTargetSnapshots.create({
    onStatus: function (state) {
      var message = state === "error" ? "Targets could not refresh. Any rows shown are from the last successful refresh." :
        state === "unauthorized" ? "Sign in again to load targets." :
        state === "loading" ? "Refreshing targets…" : "";
      document.querySelectorAll("[data-target-status]").forEach(function (el) {
        el.textContent = message;
        el.hidden = !message;
      });
      huntSelection.checkGeometry();
    },
    onSnapshot: function (ts, event) {
      huntSelection.beforeRender();
      if (event && event.kind === "auth-loss") huntSelection.authLoss();
      else huntSelection.control.snapshot(ts);
      var body = document.getElementById("dash-pool");
      if (body) {
        var TLABELS = { ap: "AP", client: "Client", ble: "BLE", subghz: "SubGHz", nfc: "NFC", rfid: "RFID", alpr: "ALPR" };
        body.innerHTML = ts.length ? ts.map(function (t) {
          return "<tr><td>" + esc(TLABELS[t.target_type] || t.target_type || "—") + "</td><td>" + esc(t.ssid || t.mac || "—") +
            '</td><td class="r">' + targetSignalText(t) + '</td><td class="r">' +
            (t.channel != null ? esc(t.channel) : "—") + "</td></tr>";
        }).join("") : '<tr><td class="off" colspan="4">pool empty — targets appear as devices discover them</td></tr>';
      }
      var xc = document.getElementById("xc-count");
      if (xc) xc.textContent = ts.length;
      var poolCount = document.getElementById("sel-pool-count");
      if (poolCount) poolCount.textContent = event && event.kind === "auth-loss" ? "Shared pool unavailable" :
        "Shared pool: " + ts.length + " targets at last refresh";
      renderHunt(ts);
      huntSelection.afterRender();
      if (window.__ccRefreshTails) window.__ccRefreshTails();
    },
  });
  function refreshTargets(replace) {
    return targetSnapshots.refresh(replace);
  }
  window.addEventListener("pagehide", function () { targetSnapshots.suspend(); });
  window.addEventListener("pageshow", function (event) {
    if (event.persisted) targetSnapshots.resume();
  });

  // Address-bearing targets keep their existing shared-pool identity.
  function tile(cls, n, label) {
    return '<div class="tile ' + esc(cls) + '"><div class="n">' + esc(n) + '</div><div class="l">' + esc(label) + "</div></div>";
  }
  function targetSignalText(target) {
    var signal = target.target_type === "ble" ? window.CCTargetSnapshots.bleSignal(target.rssi) : target.rssi;
    return signal != null ? esc(signal) : "—";
  }
  function targetRowStart(target) {
    var key = window.CCTargetSelection.key(target);
    return '<tr' + (key ? ' data-target-key="' + esc(key) + '" data-target-label="' +
      esc((target.ssid || target.mac) + ' (' + target.target_type + ')') + '"' : '') + '>' + (key ? '' : '<td></td>') + '<td>';
  }
  function renderHunt(ts) {
    var wifi = ts.filter(function (t) { return t.target_type === "ap" || t.target_type === "client"; });
    var aps = ts.filter(function (t) { return t.target_type === "ap"; });
    var clients = ts.filter(function (t) { return t.target_type === "client"; });
    var open = aps.filter(function (t) { return (t.encryption || "").toUpperCase() === "OPEN"; });
    var ble = ts.filter(function (t) { return t.target_type === "ble"; });

    var wt = document.getElementById("hunt-wifi-tiles");
    if (wt) wt.innerHTML = tile("green", aps.length, "APs") + tile("", clients.length, "Clients") +
      tile("orange", open.length, "Open");
    var wr = document.getElementById("hunt-wifi-rows");
    if (wr) wr.innerHTML = wifi.length ? wifi.map(function (t) {
      var name = t.extra && t.extra.name_incomplete ? "(name incomplete)" : (t.ssid || "(hidden)");
      return targetRowStart(t) + esc(name) + '</td><td class="mono dim">' + esc(t.mac || "—") +
        '</td><td class="dim">' + esc(t.vendor || "—") + '</td><td class="r">' + (t.channel != null ? esc(t.channel) : "—") + '</td><td class="r">' +
        (t.rssi != null ? esc(t.rssi) : "—") + "</td><td>" + esc(t.encryption || "—") + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="7">no Wi-Fi targets yet — scan from a connected device</td></tr>';

    var strongest = ble.reduce(function (m, t) {
      var signal = window.CCTargetSnapshots.bleSignal(t.rssi);
      return signal !== null && (m === null || signal > m) ? signal : m;
    }, null);
    var named = ble.filter(function (t) { return t.ssid; });
    var bt = document.getElementById("hunt-ble-tiles");
    if (bt) bt.innerHTML = tile("green", ble.length, "Addresses") + tile("", named.length, "Named") +
      tile("green", strongest !== null ? strongest : "—", "Strongest");
    // signal sparkline: one bar per BLE device, height scaled from RSSI (~-100..-30 dBm → 0..100%)
    var spark = document.querySelector("#hunt-ble-spark .bars");
    if (spark) {
      spark.parentElement.hidden = !ble.length;
      spark.innerHTML = ble.length ? ble.map(function (t) {
        var signal = window.CCTargetSnapshots.bleSignal(t.rssi);
        var h = signal === null ? 0 : Math.max(5, Math.min(100, Math.round((signal + 100) / 70 * 100)));
        var label = (t.ssid || t.mac || "BLE device") + ": " + (signal === null ? "signal unknown" : signal + " dBm");
        return '<i role="img" aria-label="' + esc(label) + '" title="' + esc(label) + '" style="height:' + h + '%"></i>';
      }).join("") : "";
    }
    var br = document.getElementById("hunt-ble-rows");
    if (br) br.innerHTML = ble.length ? ble.map(function (t) {
      return targetRowStart(t) + esc(t.ssid || "(unnamed)") + '</td><td class="mono dim">' + esc(t.mac || "—") +
        "</td><td>" + esc(t.vendor || "—") + '</td><td class="r">' + targetSignalText(t) +
        '</td><td class="r dim">' + esc(ageOf(t.last_seen)) + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="6">no BLE targets yet — scan BLE from a connected device</td></tr>';

    var TL = { ap: "AP", client: "Client", ble: "BLE", subghz: "SubGHz", nfc: "NFC", rfid: "RFID", alpr: "ALPR" };
    var tc = document.getElementById("hunt-tgt-count");
    if (tc) tc.textContent = ts.length;
    var tr = document.getElementById("hunt-targets-rows");
    if (tr) tr.innerHTML = ts.length ? ts.map(function (t) {
      return targetRowStart(t) + esc(TL[t.target_type] || t.target_type || "—") + "</td><td>" + esc(t.ssid || "—") +
        '</td><td class="mono dim">' + esc(t.mac || "—") + '</td><td class="dim">' + esc(t.vendor || "—") + '</td><td class="r">' + targetSignalText(t) +
        '</td><td class="r">' + (t.channel != null ? esc(t.channel) : "—") + "</td><td class=\"mono\">" + esc(t.device_source || "—") + "</td></tr>";
    }).join("") : '<tr><td class="off" colspan="8">pool empty</td></tr>';
  }

  Object.assign(ctx, { huntSelection, refreshTargets });
};
