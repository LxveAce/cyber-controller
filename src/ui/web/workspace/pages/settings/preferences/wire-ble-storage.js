WorkspaceRoutes.registerExtension("preferences", "wire-ble-storage", (host, initial) => {
  "use strict";
  const read = "preferences.bleStorage";
  const write = "preferences.bleSave";
  const doc = host.ownerDocument;
  let context = initial;
  let generation = 0;
  let busy = false;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(host, "div", "", "preferences");
  panel.dataset.workspace = "";
  const section = add(panel, "section");
  add(section, "h2", "BLE session history");
  const fields = add(section, "div", "", "pref-fields");
  const status = add(fields, "p", "", "ws-status");
  status.setAttribute("role", "status");
  const label = add(fields, "label", "History storage", "pref-row");
  const mode = add(label, "select");
  label.htmlFor = mode.id = "ble-storage-mode";
  for (const [value, name] of [["", "Choose storage"], ["disabled", "Off"],
    ["memory", "Memory"], ["persistent", "Persistent disk"]]) {
    add(mode, "option", name).value = value;
  }
  add(fields, "p", "Memory keeps up to 4,096 reports and refuses more until cleared or restarted. " +
    "Disk keeps up to four 16 MiB segments. Old segments stay until you delete them by name. " +
    "When full, new reports are refused.");
  const consent = add(fields, "label", "", "pref-row");
  const ack = add(consent, "input");
  ack.type = "checkbox";
  ack.id = "ble-ack";
  consent.append(" I understand persistent BLE reports are stored as plaintext.");
  add(fields, "p", "Storage changes take effect after restarting CC.");
  const save = add(fields, "button", "Save storage choice · WRITES");
  const message = add(fields, "p", "", "ws-status");
  message.setAttribute("role", "status");
  if (context.registry.reason("preferences.save", context)?.includes("No installed handler")) {
    add(panel, "p", "Other Preferences settings are not connected in this build.", "ws-status");
  }

  function draw() {
    const reason = context.registry.reason(write, context);
    mode.disabled = busy || !!reason;
    ack.disabled = mode.disabled || mode.value !== "persistent";
    const missing = mode.value === "persistent" && !ack.checked;
    save.disabled = mode.disabled || !mode.value || missing;
    message.textContent = reason || (missing
      ? "Acknowledge plaintext storage before saving persistent history." : "");
  }

  async function load() {
    const ticket = ++generation;
    mode.value = "";
    ack.checked = false;
    busy = true;
    draw();
    status.textContent = "Checking storage policy.";
    const blocked = context.registry.reason(read, context);
    const result = blocked ? null : (await context.attempt(read)).result;
    if (ticket !== generation) return;
    busy = false;
    mode.value = result?.selected || "";
    status.textContent = blocked || (!result ? "Storage policy could not be loaded." :
      result.full ? "History storage is full." : result.active === "disabled" ? "History is off." :
      !result.available ? "History storage is unavailable." : result.active === "persistent"
        ? "Persistent history is active." : "Memory history is active.");
    draw();
  }

  mode.onchange = () => { ack.checked = false; draw(); };
  ack.onchange = draw;
  save.onclick = async () => {
    if (save.disabled) return;
    const ticket = ++generation;
    busy = true;
    draw();
    const outcome = await context.attempt(write, {mode: mode.value, plaintext_ack: ack.checked});
    if (ticket !== generation) return;
    busy = false;
    ack.checked = false;
    draw();
    message.textContent = outcome.state === "unknown" ? "Storage choice uncertain. Check Preferences again." :
      outcome.state !== "done" ? "Storage choice was not saved." :
      outcome.result.written ? "Storage choice saved. Restart CC to apply it." :
        "Storage choice holds for this run only. Settings could not be written.";
  };

  void load();
  return {
    update(next) { context = next; void load(); },
    unmount() { ++generation; panel.remove(); }
  };
});
