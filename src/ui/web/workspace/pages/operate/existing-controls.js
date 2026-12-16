(function (root) {
  "use strict";

  const modes = ["Bluetooth", "BLE", "WiFi", "RC/Drone"];
  const confirmation = "Confirm arm — illegal outside an authorized RF-shielded lab";
  const mapTitle = "Load BlueJammer control map (JSON)";

  function availability(snapshot) {
    const device = snapshot.devices?.find(item => item.id === snapshot.currentDevice);
    if (!device?.id || device.protocol !== "bluejammer") {
      return { reason: "Select a BlueJammer-V2 device in Inventory." };
    }
    if (snapshot.capabilities?.fixture !== true) {
      return { reason: "These controls are available only in the offline preview." };
    }
    if (snapshot.role !== "operator" || snapshot.readOnly || snapshot.document?.readOnly) {
      return { reason: "The control preview requires operator access." };
    }
    if (snapshot.connected === false || device.connected === false || device.gate || device.port_state === "gated") {
      return { reason: "Check the simulated device connection and access in Inventory." };
    }
    return { device, reason: "" };
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    let revision = -1;
    let device;

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }

    function button(parent, text, click, style) {
      const node = add(parent, "button", text, style);
      node.type = "button";
      node.addEventListener("click", click);
      return node;
    }

    const section = add(root, "section", "", "existing-controls");
    section.setAttribute("aria-label", "Retained controls");
    const unavailable = add(section, "p", "", "ws-secondary");
    unavailable.setAttribute("role", "status");
    const panel = add(section, "div");
    add(panel, "h2", "⚠ BlueJammer-V2 — remote control", "ws-warning");
    add(panel, "p", "Operating an RF jammer is illegal outside an authorized RF-shielded enclosure " +
      "(47 U.S.C. §333) — use only on hardware you own, in a lawful, shielded lab.", "ws-danger");
    const preview = "Preview only. These controls cannot stop or arm a device, load files or open links.";
    add(panel, "p", preview);
    button(panel, "■  STOP  (set Idle)", () => {
      feedback.textContent = "Preview only. No stop was sent. Device state unknown.";
    }, "ws-danger");
    const label = add(panel, "label", "", "ws-warning");
    const attest = add(label, "input");
    attest.type = "checkbox";
    attest.autocomplete = "off";
    add(label, "span", "I confirm an authorized, RF-shielded enclosure on hardware I own (enables arming)");
    attest.addEventListener("change", refresh);
    const row = add(panel, "div", "", "ec-row");
    const arms = modes.map(mode => button(row, "Arm " + mode, () => {
      show(confirmation, "Arm " + mode + " · TX · illegal-tx");
    }, "ws-danger"));
    const reason = add(panel, "p", "", "ws-secondary");
    add(panel, "p", "No validated control map loaded — STOP/arm will guide you; " +
      "the web UI / button / power work meanwhile.", "ws-secondary");
    const tools = add(panel, "div", "", "ec-row");
    button(tools, "Load control map…", () => show(mapTitle, ""));
    button(tools, "Open control web UI (set Idle to STOP)", () => {
      feedback.textContent = "Preview only. No link was opened.";
    });
    const feedback = add(panel, "p", "", "ws-warning");
    feedback.setAttribute("role", "status");

    const dialog = add(panel, "dialog");
    const emergency = button(dialog, "STOP ALL", () => {
      dialog.close();
      context.requestStop();
    }, "emergency ws-danger");
    emergency.hidden = typeof context.requestStop !== "function";
    const title = add(dialog, "h2");
    const action = add(dialog, "p", "", "ws-danger");
    add(dialog, "p", preview);
    const cancel = button(dialog, "Cancel", () => dialog.close());
    cancel.autofocus = true;
    function dismissOnStop(event) {
      if (dialog.open && event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey &&
          event.key === "F12") dialog.close();
    }
    doc.defaultView?.addEventListener("keydown", dismissOnStop, true);
    dialog.onkeydown = event => {
      if (event.key === "Tab") {
        event.preventDefault();
        (doc.activeElement === cancel && !emergency.hidden ? emergency : cancel).focus();
      }
    };

    function show(name, command) {
      title.textContent = name;
      action.textContent = command;
      dialog.setAttribute("aria-label", name);
      dialog.showModal();
    }

    function refresh() {
      const why = device?.busy ? "A control operation is pending." :
        attest.checked ? "" : "Arming requires the RF-shielded-enclosure confirmation above.";
      reason.textContent = why;
      for (const arm of arms) {
        arm.disabled = Boolean(why);
        arm.setAttribute("aria-description", why);
      }
    }

    function update(next) {
      if (!section.parentNode || next.documentId !== context.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision <= revision) return false;
      revision = next.revision;
      if (dialog.open) dialog.close();
      const state = availability(next);
      if (!state.device || state.device.id !== device?.id || state.device.port !== device?.port) {
        attest.checked = false;
        feedback.textContent = "";
      }
      device = state.device;
      unavailable.textContent = state.reason;
      unavailable.hidden = Boolean(device);
      panel.hidden = !device;
      refresh();
      return true;
    }

    update(context);
    return {
      update,
      destroy() {
        doc.defaultView?.removeEventListener("keydown", dismissOnStop, true);
        if (dialog.open) dialog.close();
        section.remove();
      },
    };
  }

  const api = { version: 1, mount, availability };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCExistingControls = api;
})(globalThis);
