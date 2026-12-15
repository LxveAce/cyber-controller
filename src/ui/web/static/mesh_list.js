(function () {
  "use strict";

  var MESSAGES = {
    loading: "Reading channels and peers…",
    unavailable: "No matching channel and peer report is available. Check the owned node and refresh.",
    failed: "Could not read channels and peers. Try Refresh.",
  };

  function append(parent, tag, text) {
    var child = document.createElement(tag);
    if (text != null) child.textContent = text;
    parent.appendChild(child);
    return child;
  }

  function label(value) {
    return typeof value === "string" && value.trim() ? value : "unknown";
  }

  function peerRow(table, peer) {
    var row = append(table, "tr");
    var name = append(row, "th", label(peer.long_name) + " (" + label(peer.short_name) + ")");
    name.scope = "row";
    append(name, "div", label(peer.node_id) + " · " + peer.num).className = "field-state";
    append(row, "td", label(peer.hardware) + " · " + label(peer.role));
    append(row, "td", window.CCMeshStatus.batteryLabel(peer.battery));
    var mqtt = peer.via_mqtt === true ? "yes" : peer.via_mqtt === false ? "no" : "unknown";
    append(row, "td", "Hops: " + (peer.hops_away ?? "unknown") + " · MQTT: " + mqtt);
    append(row, "td", Number.isFinite(peer.snr_db) ? peer.snr_db + " dB" : "unknown");
    append(row, "td", peer.last_heard_epoch > 0 ? window.CCMeshStatus.timestamp(peer.last_heard_epoch) : "unknown");
  }

  function paint(state, data) {
    var body = document.getElementById("mesh-list-body");
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    if (state !== "ready") {
      append(body, "p", MESSAGES[state]);
      return;
    }

    var channels = data.channels.map(function (channel) {
      return "#" + channel.index + " " + label(channel.name) + " (" + label(channel.role) + ")";
    });
    append(body, "p", "Active channels: " + (channels.join(" · ") || "none reported"));
    var local = data.nodes.find(function (node) { return node.num === data.my_node_num; });
    if (local) append(body, "p", "Owned node: " + label(local.long_name) + " (" + label(local.short_name) +
                     ") · Role: " + label(local.role));

    var peers = data.nodes.filter(function (node) { return node.num !== data.my_node_num && !node.is_local; });
    if (!peers.length) {
      append(body, "p", "No other nodes reported.");
      return;
    }
    var table = append(body, "table");
    table.className = "field-table";
    var header = append(append(table, "thead"), "tr");
    ["Peer", "Hardware · Role", "Power", "Path", "Last-hop SNR", "Last heard (node clock)"].forEach(function (title) {
      append(header, "th", title).scope = "col";
    });
    var rows = append(table, "tbody");
    peers.forEach(function (peer) { peerRow(rows, peer); });
  }

  window.CCMeshList = { paint: paint };
})();
