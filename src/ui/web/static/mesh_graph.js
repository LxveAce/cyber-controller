(function () {
  "use strict";

  var list = window.CCMeshList;
  if (!list) return;

  function appendTag(parent, tag, text) {
    var child = document.createElement(tag);
    if (text != null) child.textContent = text;
    parent.appendChild(child);
    return child;
  }

  function nodeLabel(parent, node) {
    var name = node.long_name?.trim() || node.short_name?.trim() || node.node_id?.trim() || "Node";
    appendTag(parent, "bdi", name);
    appendTag(parent, "span", " (" + node.num + ")");
  }

  function peerGroup(body, title, peers, receiver) {
    appendTag(body, "h4", title + " (" + peers.length + ")");
    peers.forEach(function (peer) {
      var details = appendTag(body, "details");
      var summary = appendTag(details, "summary");
      nodeLabel(summary, peer);
      if (receiver) {
        appendTag(summary, "span", " → ");
        nodeLabel(summary, receiver);
      }
      var hops = peer.hops_away;
      var mqtt = peer.via_mqtt === true ? "yes" : peer.via_mqtt === false ? "no" : "unknown";
      var evidence = "Hops: " + (hops ?? "unknown") + " · MQTT: " + mqtt;
      if (hops > 0) evidence += " · Relay identities unknown";
      appendTag(details, "p", evidence).className = "field-note";
    });
  }

  function paintTopology(state, data) {
    var body = document.getElementById("mesh-graph-body");
    if (!body) return;
    while (body.firstChild) body.removeChild(body.firstChild);
    if (state === "loading") {
      appendTag(body, "p", "Reading mesh topology…");
      return;
    }
    if (state === "failed") {
      appendTag(body, "p", "Could not read mesh topology. Try Refresh.");
      return;
    }
    var local = state === "ready" && data.nodes.find(function (node) { return node.num === data.my_node_num; });
    if (!local) {
      appendTag(body, "p", "Topology unavailable. Check the reporting node and refresh.");
      return;
    }

    nodeLabel(appendTag(body, "p", "Reporting node: "), local);
    var direct = [];
    var unknown = [];
    data.nodes.forEach(function (node) {
      if (node.num === local.num || node.is_local) return;
      if (node.hops_away === 0 && node.via_mqtt === false) direct.push(node);
      else unknown.push(node);
    });
    if (!direct.length && !unknown.length) {
      appendTag(body, "p", "No other nodes reported.");
      return;
    }
    peerGroup(body, "Heard directly", direct, local);
    peerGroup(body, "Direct link unknown", unknown);
  }

  var paintPeerList = list.paint;
  list.paint = function (state, data) {
    paintPeerList(state, data);
    paintTopology(state, data);
  };
})();
