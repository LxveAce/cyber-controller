window.CCViews = window.CCViews || {};
window.CCViews["device-identify"] = function (ctx) {
  "use strict";
  const { gateFor, refreshSafetyState } = ctx;

  // A board can print its Dead Man's Switch prompt before the port opens
  // and then look idle. Probing writes to the board, so probing on connect
  // requires an explicit setting. Until identification succeeds, routing
  // rules must wait and the app must not send commands on its own.
  function connectionText(dev) {
    if (!dev.connected) return "Disconnected at last read";
    var text = dev.port_state === "gated" ? "Connected. Waiting at its Dead Man's Switch prompt." :
      dev.port_state === "unknown" ? "Connected. Not identified yet." : "Connected at last read";
    var probe = dev.health === "alive" ? "responded" : dev.health === "no-reply" ? "no reply" :
      dev.health === "no-cli" ? "no CLI" : "";
    return probe ? text + " · Last probe: " + probe : text;
  }
  // Only an opted-in probe on connect supplies reply.probe and its count
  // of writes. A board may remain unidentified or turn out to be gated
  // after those writes. Claim nothing was sent only when the reply
  // establishes that no command went out.
  function connectMessage(port, reply) {
    var probe = reply && reply.probe;
    var asked = !!(probe && probe.sent > 0);
    // A probe that failed part way leaves what it wrote unknown. Then nothing is claimed.
    var unknown = !!(probe && typeof probe.sent !== "number");
    var notKnown = " Whether connecting sent it a command is not known.";
    var note = probe && probe.note ? " " + probe.note : "";
    var contested = probe && probe.not_sure === "two" ? " The app cannot tell which firmware answered." : "";
    var overtaken = probe && probe.overtaken ? " Another action overtook Identify. You may press Identify again." : "";
    if (reply && reply.gate) {
      if (unknown) return "connected " + port + ". It is waiting at its Dead Man's Switch prompt." + notKnown;
      return "connected " + port + (asked ?
        ". It answered from its Dead Man's Switch prompt when it was asked what it runs. That command may have counted as a failed attempt." :
        ". It is waiting at its Dead Man's Switch prompt, so nothing was sent to it.");
    }
    if (probe && probe.stale && (asked || probe.overtaken)) {
      var current = reply.identified ? " The current connection is identified as " + reply.firmware + "." :
        " It is not identified.";
      return "connected " + port + (asked ?
        ". It was asked what it runs, and the answer was dropped because the connection or the firmware choice changed meanwhile." :
        ". Identify was overtaken before it sent a command.") + current + note + overtaken;
    }
    if (reply && reply.identified) return "connected " + port + ". Identified as " + reply.firmware + "." + note;
    if (unknown) return "connected " + port + ". It is not identified." + notKnown + note;
    if (!asked) return "connected " + port + ". Not identified yet. Connecting sent it nothing." + note;
    return "connected " + port + (probe.alive ?
      ". It was asked what it runs and its answer did not say. It is not identified." :
      ". It was asked what it runs and did not answer. It is not identified.") + note + contested;
  }
  var identifyPanel = document.getElementById("identify-panel");
  var identifyButton = /** @type {HTMLButtonElement} */ (document.getElementById("identify-run"));
  var identifyShown = "";
  function renderIdentifyPanel(dev) {
    if (!identifyPanel) return;
    var show = !!(dev && dev.connected && dev.port_state === "unknown" && !gateFor(dev.port));
    identifyPanel.hidden = !show;
    var port = show ? dev.port : "";
    if (port !== identifyShown) document.getElementById("identify-status").textContent = "";
    identifyShown = port;
  }
  if (identifyButton) identifyButton.addEventListener("click", function () {
    var port = ctx.selectedPort;
    var status = document.getElementById("identify-status");
    if (!port || identifyButton.disabled) return;
    identifyButton.disabled = true;
    status.textContent = "Asking " + port + " what it runs…";
    ctx.postForAnswer("/api/device/identify", { port: port }).then(function (res) {
      var answer = res.data || {};
      if (res.status === 409 && answer.gated) {
        // The board is at its prompt. The unlock panel takes over, with what the server said.
        status.textContent = "";
        ctx.setDevMsg(answer.error || port + " is waiting at its Dead Man's Switch prompt.", true);
        return refreshSafetyState().then(ctx.refreshDevices);
      }
      if (!res.ok) {
        status.textContent = answer.overtaken ?
          (answer.note || "Another action overtook Identify.") + " You may press Identify again." :
          answer.error || "The board could not be asked.";
        return;
      }
      if (answer.identified) {
        ctx.setDevMsg("identified " + port + " as " + answer.firmware + (answer.note ? ". " + answer.note : ""));
        status.textContent = answer.note || "";
      }
      else {
        status.textContent = (answer.note || (answer.alive ?
          "The board answered, but not with anything that says what it runs. It is still not identified." :
          "The board did not answer. One command was sent and nothing more.")) +
          (answer.not_sure === "two" ? " The app cannot tell which firmware answered." : "");
      }
      return ctx.refreshDevices();
    }).catch(function () {
      status.textContent = "The request failed. Nothing is known about what the board received.";
    }).then(function () { identifyButton.disabled = false; });
  });

  Object.assign(ctx, { connectionText, connectMessage, renderIdentifyPanel });
};
