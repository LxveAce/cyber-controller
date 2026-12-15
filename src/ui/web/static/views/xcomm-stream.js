window.CCViews = window.CCViews || {};
window.CCViews["xcomm-stream"] = function (ctx) {
  "use strict";
  const { ensureSocket, appendLine } = ctx;

  // The event stream is read-only. Target discoveries and connection
  // changes already arrive on the bus. Observing them grants no consent
  // to arm a routing rule or send a command.
  function initCrossCommStream() {
    var el = document.getElementById("xc-stream");
    if (!el) return;
    var s = ensureSocket();
    if (!s) return;
    var first = true;
    function line(cls, text) {
      if (first) { el.innerHTML = ""; first = false; }
      appendLine(el, cls, text);
    }
    s.on("target_discovered", function (t) {
      t = t || {};
      line("rx", "[target] " + (t.target_type || "?") + " " + (t.ssid || t.mac || "?") +
        (t.rssi != null ? " rssi=" + t.rssi : ""));
    });
    s.on("device_connected", function (d) { line("ok", "[device] connected " + ((d || {}).port || "?")); });
    s.on("device_disconnected", function (d) { line("wa", "[device] disconnected " + ((d || {}).port || "?")); });
  }
  initCrossCommStream();
};
