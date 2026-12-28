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

  // At a Dead Man's Switch prompt, any line can count as a wrong password.
  // Too many attempts wipe the board. The server blocks every write except
  // the user's unlock. At erase_asked even that password would erase the
  // board. Send nothing and show how to return to the prompt without
  // offering a password field. If sure is false, the app cannot confirm
  // that it saw the prompt. The server still blocks writes. Show the
  // reason from safetyState.gates without claiming that the board is
  // waiting for a password.
  var safetyRequest = 0;
  var gatePanel = document.getElementById("gate-panel");
  var gateShown = "";   // the board and the state the panel last showed
  function gateFor(port) {
    return safetyState.gates.filter(function (g) { return g.port === port; })[0] || null;
  }
  function renderAppWork() {
    var selected = ctx.selectedPort;
    var device = (ctx.lastDevices || []).filter(function (d) { return d.port === selected; })[0];
    var work = device && device.connected && Array.isArray(safetyState.app_work) ?
      safetyState.app_work.filter(function (item) { return item.port === selected; })[0] : null;
    [["sel-app-work", "sel-app-work-aside", true],
      ["gate-app-work", "gate-app-work-aside", !!gateFor(selected)]].forEach(function (ids) {
      var line = document.getElementById(ids[0]);
      var button = document.getElementById(ids[1]);
      if (!line || !button) return;
      var visible = !!(work && typeof work.words === "string" && ids[2]);
      line.hidden = button.hidden = !visible;
      line.textContent = visible ? work.words : "";
    });
  }
  function attemptsText(gate) {
    return Number.isSafeInteger(gate.attempts_left) ?
      (gate.relay ? "The port printed " : "The firmware reports ") + gate.attempts_left +
      (gate.attempts_left === 1 ? " attempt" : " attempts") + " left." : "";
  }
  function renderGatePanel() {
    if (!gatePanel) return;
    var gate = ctx.selectedPort ? gateFor(ctx.selectedPort) : null;
    gatePanel.hidden = !gate;
    renderAppWork();
    var asked = !!gate && gate.erase_asked === true;
    var possible = !!gate && !gate.relay && !asked && gate.sure === false;
    // An unlock result belongs to one board in one gate state.
    var showing = gate ? ctx.selectedPort + (asked ? " asking" : possible ? " possible" : " waiting") : "";
    if (showing !== gateShown) document.getElementById("gate-status").textContent = "";
    gateShown = showing;
    if (!gate) return;
    document.getElementById("gate-title-text").textContent = gate.relay ?
      "This node's port printed a Dead Man's Switch gate line." : asked ?
      "This board is asking for its password to confirm an erase." : possible ?
      "This board may be at its Dead Man's Switch gate. The app has not seen a prompt it can be sure of." :
      "This board is waiting at its Dead Man's Switch prompt.";
    document.getElementById("gate-lead").textContent = gate.relay ?
      gate.why + " The port printed:" : asked ?
      "The password would erase it now, so nothing is sent to it. The board printed:" : possible ?
      (typeof gate.why === "string" && gate.why ? gate.why + " " : "") +
        "Nothing is sent to it while the app cannot tell. The board printed:" :
      "Nothing is sent to it until it is unlocked. The board printed:";
    document.getElementById("gate-entry").hidden = asked;
    document.getElementById("gate-erase").hidden = !asked;
    if (asked) document.getElementById("gate-password").value = "";
    document.getElementById("gate-prompt").textContent =
      [gate.prompt, gate.notice].filter(Boolean).join("\n") || "(the board printed no prompt text)";
    document.getElementById("gate-attempts").textContent = attemptsText(gate);
  }
  // The device list only flags the port. Use the safety state for
  // the connection text because a possible gate or one still missing
  // from the safety state is insufficient evidence of a prompt.
  var AT_PROMPT = "Connected. Waiting at its Dead Man's Switch prompt.";
  function connectionLine(dev) {
    var text = ctx.connectionText(dev);
    if (!dev.connected || dev.port_state !== "gated" || text.indexOf(AT_PROMPT) !== 0) return text;
    var gate = gateFor(dev.port);
    var known = !gate ? "Connected. A Dead Man's Switch gate is up. The app has not read what it knows of it yet." :
      gate.erase_asked === true && !gate.relay ? "Connected. Asking for its password to confirm an erase." :
      gate.sure === false ? "Connected. It may be at its Dead Man's Switch gate. The app has not seen a prompt it can be sure of." :
      AT_PROMPT;
    return known + text.slice(AT_PROMPT.length);
  }
  // A broken write may still count as an unlock attempt. A disconnect
  // before the board replies also leaves the outcome unknown. The gate
  // panel disappears on disconnect, so keep the server's warning visible
  // by port across selections, alongside the last known connection state.
  // Only the unanswered attempt can be dismissed, and only after the user
  // checks the board and the server allows dismissal through can_dismiss.
  var unlockNotKnown = document.getElementById("unlock-not-known");
  var unlockDismiss = document.getElementById("unlock-dismiss");
  var dismissShown = "";   // the ports whose buttons are drawn, so a poll does not take the focus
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
      return n.port + " · " + (dev ? connectionLine(dev) : "Not in the device list at last read") +
        "\n" + n.words;
    }).join("\n\n");
    var ports = said.filter(function (n) { return n.can_dismiss === true; }).map(function (n) { return n.port; });
    if (!unlockDismiss || JSON.stringify(ports) === dismissShown) return;
    dismissShown = JSON.stringify(ports);
    unlockDismiss.hidden = !ports.length;
    unlockDismiss.textContent = "";
    ports.forEach(function (port) {
      var button = document.createElement("button");
      button.type = "button";
      button.className = "btn sm";
      button.textContent = "I checked " + port + " at the board. Dismiss its note.";
      button.addEventListener("click", function () { dismissUnlock(port, button); });
      unlockDismiss.appendChild(button);
    });
  }
  // Dismissing writes to no board and lifts no gate. It only takes the note away.
  function dismissUnlock(port, button) {
    button.disabled = true;
    ctx.postForAnswer("/api/device/gate-unlock/dismiss", { port: port }).then(function (res) {
      if (!res.ok) throw new Error("refused");
      return refreshSafetyState();
    }).catch(function () {
      button.disabled = false;
      ctx.setDevMsg("The note for " + port + " could not be dismissed. It is still shown.", true);
    });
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
      safetyState.app_work = state ? (Array.isArray(state.app_work) ? state.app_work : []) : safetyState.app_work;
      renderGatePanel();
      renderUnlocksNotKnown();
      if (ctx.renderConnection) ctx.renderConnection();
      refreshArmed();
    });
  }
  ["sel-app-work-aside", "gate-app-work-aside"].forEach(function (id) {
    var button = document.getElementById(id);
    if (!button) return;
    button.addEventListener("click", function () {
      var port = ctx.selectedPort;
      if (!port || !window.confirm("This only removes the note. It sends nothing to the board and does not stop anything.")) return;
      button.disabled = true;
      ctx.postForAnswer("/api/arm/remove-warning", { port: port }).then(function (res) {
        if (!res.ok) throw new Error("refused");
        return refreshSafetyState().then(function () {
          ctx.setDevMsg("The note for " + port + " was put aside by you. Nothing was sent to the board.");
        });
      }).catch(function () {
        ctx.setDevMsg("The note for " + port + " could not be put aside. It is still shown.", true);
      }).finally(function () { button.disabled = false; });
    });
  });
  if (gatePanel) gatePanel.addEventListener("submit", function (e) {
    e.preventDefault();
    var field = document.getElementById("gate-password");
    var status = document.getElementById("gate-status");
    var port = ctx.selectedPort, password = field.value;
    field.value = "";
    if (!port || !password) { status.textContent = "Type the board's password first."; return; }
    // The server sends a password only to the gate as it stood in this review. Any page's
    // unlock, a new prompt or another connection ends it.
    var gate = gateFor(port), reviewed = (safetyState.standings || {})[port];
    if (!gate || !reviewed) {
      status.textContent = "The app has not read how this gate stands. Nothing was sent. Try again.";
      refreshSafetyState();
      return;
    }
    if (!window.confirm("Send this password once to " + port + "?\n\n" +
        (attemptsText(gate) || "The board has not said how many attempts are left. This may be the last.") +
        " Wrong attempts can make the firmware wipe the board." + (gate.why ? "\n\n" + gate.why : ""))) {
      status.textContent = "Cancelled. Nothing was sent.";
      return;
    }
    status.textContent = "Sending the unlock to " + port + "…";
    ctx.postForAnswer("/api/device/gate-unlock", { port: port, password: password, reviewed: reviewed }).then(function (res) {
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
        // Once the safety state carries a warning, it stays visible outside
        // the panel. Keep a local warning if that read failed, including an
        // unanswered unlock whose gate disappeared on disconnect. A lost
        // connection cannot tell us whether the attempt counted.
        var shown = unlocksNotKnown().some(function (n) { return n.port === port; });
        var kept = answer.status === "unknown" || (answer.status === "no-answer" && !gateFor(port));
        status.textContent = kept && shown ? "" : outcome;
        if (unlocked) ctx.refreshDevices();
      });
    }).catch(function () { status.textContent = "The unlock request failed. Nothing is known about what the board received."; });
  });

  Object.assign(ctx, { gateFor, renderGatePanel, refreshArmed, refreshSafetyState, connectionLine });

  // A rule armed, disarmed or removed in any tab moves the SAFE lamp here at once.
  return function () {
    var s = ensureSocket();
    if (s) s.on("safety_changed", refreshSafetyState);
  };
};
