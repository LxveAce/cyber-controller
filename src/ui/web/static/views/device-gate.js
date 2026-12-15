window.CCViews = window.CCViews || {};
window.CCViews["device-gate"] = function (ctx) {
  "use strict";
  const { getJSON, ensureSocket } = ctx;

  // The lamp reports state and cannot arm a device. Broadcast or macro
  // consent on this page means ARMED, as do an armed board, a rule that
  // can send a dangerous command on its own, or an attack with no observed
  // stop. SAFE requires an explicit, certain all-clear from /api/safety-state.
  // Without evidence of arming, a missing or failed read leaves the lamp
  // at NOT SURE, including before the first reply.
  var safetyState = { gates: [] };   // no answer yet
  var NOT_ANSWERED = "The app has not answered whether anything is armed.";
  var LAMP_TEXT = { safe: "SAFE", armed: "ARMED", unsure: "NOT SURE" };
  function setArmed(reading, why) {
    ["lamp-top", "armlamp-sel", "armlamp-op"].forEach(function (id) {
      var el = document.getElementById(id);
      if (!el) return;
      el.classList.toggle("armed", reading === "armed");
      el.classList.toggle("unsure", reading === "unsure");
      el.title = why;
      var t = el.querySelector(".lt");
      if (t) t.textContent = LAMP_TEXT[reading];
    });
  }
  function refreshArmed() {
    var bc = document.getElementById("bc-consent");
    var mc = document.getElementById("macro-consent");
    var rules = safetyState.armed_rules || [];
    var armed = [];
    if (rules.length) armed.push("A routing rule can send a dangerous command on its own: " + rules.join(", "));
    if ((bc && bc.checked) || (mc && mc.checked)) armed.push("Authorized use is ticked for broadcasts or macros.");
    (safetyState.armed_boards || []).forEach(function (b) {
      if (b.state === "armed") armed.push(b.port + " said it is armed.");
    });
    (safetyState.still_running || []).forEach(function (r) {
      armed.push("The app saw " + r.what.join(" and ") + " start on " + r.port + " and has not seen " +
        (r.what.length === 1 ? "it" : "them") + " stop.");
    });
    var unsure = (safetyState.not_known || []).map(function (n) { return n.words; });
    if (armed.length) setArmed("armed", armed.concat(unsure).join(" "));
    else if (safetyState.armed === false && safetyState.sure === true) setArmed("safe", "");
    else setArmed("unsure", (unsure.length ? unsure : [NOT_ANSWERED]).join(" "));
  }
  ["bc-consent", "macro-consent"].forEach(function (id) {
    var el = document.getElementById(id);
    if (el) el.addEventListener("change", refreshArmed);
  });

  // `safetyState.gates` lists the boards waiting at a Dead Man's Switch prompt. A line typed at
  // that prompt can count as a wrong password and the firmware wipes the board after too many,
  // so the server refuses every write to such a port except the unlock below. A board that asks
  // for its password to confirm an erase (`erase_asked`) gets nothing at all: the password would
  // erase it. The panel then shows no password field, only how to get the prompt back.
  var safetyRequest = 0;
  var gatePanel = document.getElementById("gate-panel");
  var gateShown = "";   // the board and the state the panel last showed
  function gateFor(port) {
    return safetyState.gates.filter(function (g) { return g.port === port; })[0] || null;
  }
  function renderGatePanel() {
    if (!gatePanel) return;
    var gate = ctx.selectedPort ? gateFor(ctx.selectedPort) : null;
    gatePanel.hidden = !gate;
    var asked = !!gate && gate.erase_asked === true;
    // An unlock result belongs to one board in one gate state.
    var showing = gate ? ctx.selectedPort + (asked ? " asking" : " waiting") : "";
    if (showing !== gateShown) document.getElementById("gate-status").textContent = "";
    gateShown = showing;
    if (!gate) return;
    document.getElementById("gate-title-text").textContent = gate.relay ?
      "This node's port printed a Dead Man's Switch gate line." : asked ?
      "This board is asking for its password to confirm an erase." :
      "This board is waiting at its Dead Man's Switch prompt.";
    document.getElementById("gate-lead").textContent = gate.relay ?
      gate.why + " The port printed:" : asked ?
      "The password would erase it now, so nothing is sent to it. The board printed:" :
      "Nothing is sent to it until it is unlocked. The board printed:";
    document.getElementById("gate-entry").hidden = asked;
    document.getElementById("gate-erase").hidden = !asked;
    if (asked) document.getElementById("gate-password").value = "";
    document.getElementById("gate-prompt").textContent =
      [gate.prompt, gate.notice].filter(Boolean).join("\n") || "(the board printed no prompt text)";
    document.getElementById("gate-attempts").textContent = Number.isSafeInteger(gate.attempts_left) ?
      (gate.relay ? "The port printed " : "The firmware reports ") + gate.attempts_left +
      (gate.attempts_left === 1 ? " attempt" : " attempts") + " left." : "";
  }
  // An unlock whose write broke may have reached the gate and counted. The server says so for the
  // port until the board answers an unlock of it, and the gate panel goes with the connection, so
  // the words are shown here, whichever board is selected, with the port's connection as the
  // device list last read it.
  var unlockNotKnown = document.getElementById("unlock-not-known");
  function unlocksNotKnown() {
    return safetyState.unlocks_not_known || [];
  }
  // Each entry needs a port and display text before it can replace a warning.
  function isUnlocksNotKnown(list) {
    return Array.isArray(list) && list.every(function (n) {
      return !!n && typeof n.port === "string" && typeof n.words === "string";
    });
  }
  function renderUnlocksNotKnown() {
    if (!unlockNotKnown) return;
    var said = unlocksNotKnown();
    unlockNotKnown.hidden = !said.length;
    unlockNotKnown.textContent = said.map(function (n) {
      var dev = ctx.lastDevices.filter(function (d) { return d.port === n.port; })[0];
      return n.port + " · " + (dev ? ctx.connectionText(dev) : "Not in the device list at last read") +
        "\n" + n.words;
    }).join("\n\n");
  }
  function refreshSafetyState() {
    var request = ++safetyRequest;
    return getJSON("/api/safety-state").catch(function () { return null; }).then(function (state) {
      if (request !== safetyRequest) return;
      // A failed or malformed read cannot clear a gate or settle an unlock.
      // Keep those warnings separately and leave the lamp uncertain until
      // the next device poll. A status read is no reply from the board.
      var kept = safetyState.unlocks_not_known;
      safetyState = state && Array.isArray(state.gates) ? state : { gates: safetyState.gates };
      safetyState.unlocks_not_known = state && isUnlocksNotKnown(state.unlocks_not_known) ?
        state.unlocks_not_known : kept;
      renderGatePanel();
      renderUnlocksNotKnown();
      refreshArmed();
    });
  }
  if (gatePanel) gatePanel.addEventListener("submit", function (e) {
    e.preventDefault();
    var field = document.getElementById("gate-password");
    var status = document.getElementById("gate-status");
    var port = ctx.selectedPort, password = field.value;
    field.value = "";
    if (!port || !password) { status.textContent = "Type the board's password first."; return; }
    status.textContent = "Sending the unlock to " + port + "…";
    ctx.postForAnswer("/api/device/gate-unlock", { port: port, password: password }).then(function (res) {
      var answer = res.data || {};
      var unlocked = res.ok && answer.unlocked === true;
      var outcome = !res.ok ? answer.error || "The unlock could not be sent." :
        unlocked ? "" :
        answer.status === "refused" ? "The board refused that password." :
        answer.status === "erase-asked" ? "The board took that line for a request to erase. Nothing more is sent to it." :
        answer.status === "not-sure" && answer.gate && answer.gate.erase_asked ?
          "The port printed an erase question. The password could erase the board behind the node. The app keeps the guard and sends no more unlocks. Check the board itself; disconnect and connect the node only after the board is safe. A returned guard is kept only while this app runs and the node returns on the same port name. After an app restart or on another port, check the board itself before sending." :
        answer.status === "not-sure" ?
          "The port printed an answer, but a nearby device could have written it. The app keeps the guard. Check the board itself; if it shows it is unlocked, disconnect the node and connect it again. A returned guard is kept only while this app runs and the node returns on the same port name. After an app restart or on another port, check the board itself before sending." :
        "The board did not answer. It may still be waiting at its prompt.";
      if (unlocked) ctx.setDevMsg("unlocked " + port + ". Press Identify to find out what it runs.");
      // Updating the gate panel clears the unlock message, so restore it
      // after the state change. Refresh the gate before the device list
      // because Identify must stay hidden on a gated port. The list also
      // supplies the connection text after an unlock.
      status.textContent = outcome;
      return refreshSafetyState().then(function () {
        // Words that the unlock may have counted are shown outside the panel once the server's
        // state holds them. They stay here only while it could not be read.
        var shown = unlocksNotKnown().some(function (n) { return n.port === port; });
        status.textContent = answer.status === "unknown" && shown ? "" : outcome;
        if (unlocked) ctx.refreshDevices();
      });
    }).catch(function () { status.textContent = "The unlock request failed. Nothing is known about what the board received."; });
  });

  Object.assign(ctx, { gateFor, renderGatePanel, refreshArmed, refreshSafetyState });

  // A rule armed, disarmed or removed in any tab moves the SAFE lamp here at once.
  return function () {
    var s = ensureSocket();
    if (s) s.on("safety_changed", refreshSafetyState);
  };
};
