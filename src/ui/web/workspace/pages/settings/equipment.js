(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/persistence.js"), require("../../kit/startup.js"));
  } else {
    root.CCEquipment = factory(root.CCPersistence, root.CCStartup);
  }
})(globalThis, function (persistence, startup) {
  "use strict";

  const catalog = {
    pages: ["preferences", "access"], contexts: ["document", "startup"], roles: ["operator", "viewer"],
    capabilities: ["local", "picker"],
    handlers: ["reload", "choose", "full", "apply", "browse", "reset", "save", "touch", "token"]
      .map(name => "equipment." + name).concat("startup.accept")
  };
  const firmwares = {
    marauder: "ESP32 Marauder", ghostesp: "GhostESP", bruce: "Bruce", halehound: "HaleHound",
    esp32_div: "ESP32-DIV", flipper: "Flipper Zero", meshtastic: "Meshtastic",
    bw16: "BW16 / RTL8720", bluejammer: "BlueJammer (lab-only)"
  };
  const hardware = {
    esp32: "ESP32 boards", bw16: "BW16 / RTL8720DN", flipper: "Flipper Zero",
    raspberry_pi: "Raspberry Pi", android_adb: "Android / ADB device",
    gps: "GPS module (wardriving)", usb_os: "PC / USB OS flashing (Kali/Tails/Arch)"
  };
  const tools = ["hunt", "operate", "crack", "recon", "ruview", "drive", "scanners",
    "radio", "lora", "alerts", "map", "offline-data", "terminal"];

  function loadout(value) {
    const stored = value && typeof value === "object" && !Array.isArray(value)
      ? value : { firmwares: ["marauder"], hardware: ["esp32"] };
    const full = stored.full_stack === true;
    const configured = full || stored.configured === true;
    const selected = (choices, ids) => Object.keys(choices).filter(id =>
      full || (Array.isArray(ids) && ids.includes(id)));
    const list = stored.tools;
    const custom = configured && stored.full_stack === false && Array.isArray(list) && list.length &&
      new Set(list).size === list.length && list.every(id => tools.includes(id));
    return {
      configured, full_stack: full,
      firmwares: selected(firmwares, stored.firmwares), hardware: selected(hardware, stored.hardware),
      tools: custom ? tools.filter(id => list.includes(id)) : [...tools]
    };
  }

  function summary(selection) {
    const names = (ids, choices) => ids.map(id => choices[id]).join(", ") || "None selected";
    return ["Firmware · " + names(selection.firmwares, firmwares),
      "Hardware · " + names(selection.hardware, hardware)];
  }

  // Only the app knows where its own folder lies. It is not always in the home folder.
  function defaults(settings) {
    return { serial: { default_baud: 115200 }, flash: { flash_baud: null },
      vault: { dir: settings.vault.default_dir } };
  }

  function mount(host, context) {
    let current = context;
    let page = render(host, current, accepted);
    function accepted() {
      page.destroy();
      current = { ...current, first_run_due: false };
      page = render(host, current, accepted);
    }
    return {
      get ready() { return page.ready; },
      update(next) {
        if (!page || next.documentId !== current.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return false;
        page.destroy();
        current = { ...current, ...next };
        page = render(host, current, accepted, true);
        return true;
      },
      destroy() {
        page?.destroy();
        page = null;
      }
    };
  }

  function render(host, context, accepted, changed = false) {
    const doc = host.ownerDocument;
    const { documentId, revision, registry, devices, pickFolder } = context;
    const access = { ...context, context: "document", capabilities: { ...context.capabilities,
      picker: typeof pickFolder === "function" && context.capabilities?.picker !== false } };
    const lifetime = new AbortController();
    const { signal } = lifetime;
    const csrf = () => typeof context.csrf === "function" ? context.csrf() : context.csrf;
    let ready = Promise.resolve();
    let dialog, store, workspace, original, selection, notice;
    let picker = 0;

    function add(parent, tag, words = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = words;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "equipment");
    page.setAttribute("aria-label", "Equipment");
    if (!host.closest("[data-workspace]")) page.dataset.workspace = "";
    const lifecycle = {
      get ready() { return ready; },
      destroy() {
        lifetime.abort();
        close();
        store?.destroy();
        notice?.destroy();
        page.remove();
      }
    };
    const reason = name => registry.reason("equipment." + name, access);
    if (context.first_run_due) {
      notice = startup.mount(page, { ...context, csrf });
      page.querySelector("#first-run-accept").textContent = "I Understand · WRITES";
      page.addEventListener("firstRunAccepted", accepted, { once: true, signal });
      return lifecycle;
    }
    if (reason("reload") || context.document?.readOnly) {
      add(page, "p", context.role === "operator" ? reason("reload") || "Read-only document." :
        "Equipment preferences require operator access.", "ws-warning").role = "alert";
      return lifecycle;
    }

    function resolve(name, request = {}) {
      const id = "equipment." + name;
      const item = registry.resolve({ id, request, documentId, revision,
        registryRevision: registry.revision }, access);
      if (item.handler !== id || item.page !== "preferences") throw Error("Command unavailable.");
      return item;
    }

    function button(parent, label, action) {
      const control = add(parent, "button", label);
      control.type = "button";
      control.onclick = () => { if (!signal.aborted && !control.disabled) action(); };
      return control;
    }

    function command(parent, name, action, request = () => ({})) {
      const item = registry.commands.find(command => command.id === "equipment." + name);
      const blocked = reason(name);
      if (blocked) {
        add(parent, "span", blocked, "ws-secondary");
        return;
      }
      const control = button(parent, item.menuPath.at(-1), () => {
        const data = request();
        if (data) action(resolve(name, data), data);
      });
      if (name === "reset") control.className = "ws-danger";
      return control;
    }

    function row(parent) {
      return add(parent, "div", "", "eq-row");
    }

    function close() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }
    doc.addEventListener("cancelConfirmation", close, { signal });

    function modal(title, lines) {
      picker++;
      dialog = add(page, "dialog", "", "eq-dialog");
      dialog.setAttribute("aria-label", title);
      const bar = row(dialog);
      add(bar, "h2", title);
      button(bar, "STOP ALL", () => {
        close();
        if (context.stopAll) context.stopAll();
        else doc.getElementById("stop-all").click();
      }).className = "emergency";
      dialog.oncancel = event => { event.preventDefault(); close(); };
      const body = add(dialog, "div", "", "eq-body");
      for (const line of lines) add(body, "p", line);
      return body;
    }

    function review(item, request, title, lines, commit) {
      modal(title, [...lines, "Document revision " + revision + "."]);
      const frozen = dialog;
      const actions = row(dialog);
      button(actions, "Cancel", close).autofocus = true;
      button(actions, item.menuPath.at(-1), () => {
        if (dialog !== frozen) return;
        resolve(item.id.slice("equipment.".length), request);
        close();
        commit();
      });
      dialog.showModal();
    }

    const top = row(page);
    add(top, "h2", "Equipment");
    const status = add(top, "p", "", "ws-status");
    status.role = "status";
    const reload = command(top, "reload", () => { ready = load(); });
    const fields = add(page, "fieldset");
    const grid = add(fields, "div", "", "eq-grid");
    const left = add(grid, "div");
    const right = add(grid, "div");

    function section(parent, title) {
      const group = add(parent, "section");
      add(group, "h3", title);
      return add(group, "div", "", "eq-body");
    }

    function input(parent, name, choices) {
      const line = row(parent);
      const label = add(line, "label", name);
      const field = add(line, choices ? "select" : "input");
      field.id = "equipment-" + name.toLowerCase().replaceAll(" ", "-");
      label.htmlFor = field.id;
      if (choices) {
        for (const [value, words] of choices) add(field, "option", words).value = value;
      } else {
        field.autocomplete = "off";
        field.spellcheck = false;
      }
      return field;
    }

    const group = section(left, "Loadout");
    const mode = add(group, "strong");
    const description = add(group, "div", "", "eq-summary");
    const connected = devices?.filter(device => device.connected);
    add(group, "p", !connected ? "Connected devices · Unknown" : !connected.length ?
      "No device connected. You can still edit the loadout." :
      "Connected · " + connected.map(device => device.label || device.id).join(", "), "ws-secondary");
    command(row(group), "choose", choose);

    function showSelection(next) {
      selection = next;
      mode.textContent = next.full_stack ? "Full Stack (everything)" :
        next.configured ? "Custom selection" : "Startup defaults";
      description.replaceChildren();
      for (const line of summary(next)) add(description, "p", line);
      if (next.firmwares.includes("bluejammer")) description.className = "eq-summary ws-warning";
      else description.className = "eq-summary";
    }

    function choose() {
      const body = modal("Choose your loadout", [
        "Pick the firmware and hardware you use. Applying a selection keeps your startup tools. Full Stack includes every tool.",
        "Save Settings to keep your choices. Selecting hardware does not connect it."
      ]);
      const columns = add(body, "div", "", "eq-grid");
      function checklist(title, choices, ids) {
        const column = section(columns, title);
        const boxes = Object.entries(choices).map(([id, label]) => {
          const caption = add(column, "label", "", id === "bluejammer" ? "ws-danger" : "");
          const box = add(caption, "input");
          box.type = "checkbox";
          box.checked = ids.includes(id);
          box.value = id;
          caption.append(label);
          return box;
        });
        return () => boxes.filter(box => box.checked).map(box => box.value);
      }
      const firmwareIds = checklist("Firmwares", firmwares, selection.firmwares);
      const hardwareIds = checklist("Hardware", hardware, selection.hardware);
      const finish = next => {
        close();
        showSelection(next);
        edited();
      };
      const actions = row(dialog);
      command(actions, "full", () => finish(loadout({ full_stack: true })));
      button(actions, "Cancel", close).autofocus = true;
      command(actions, "apply", () => finish({ configured: true, full_stack: false,
        firmwares: firmwareIds(), hardware: hardwareIds(), tools: selection.tools }));
      dialog.showModal();
    }

    const options = rates => rates.map(rate => [rate, String(rate)]);
    const serial = input(section(left, "Serial Defaults"), "Default Baud Rate",
      options([9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]));
    const flash = input(section(left, "Flash Defaults"), "Flash Baud Rate",
      [["auto", "Auto (firmware default)"], ...options([9600, 115200, 230400, 460800, 921600])]);
    const vault = section(left, "Firmware Vault");
    const folder = input(vault, "Vault Directory");
    if (!reason("browse")) {
      const browse = command(folder.parentElement, "browse", () => {
        const ticket = ++picker;
        pickFolder("firmware_vault", folder.value, value => {
          if (signal.aborted || ticket !== picker || typeof value !== "string" || !value.trim()) return;
          folder.value = value;
          edited();
        });
      });
      browse.title = "Select Firmware Vault Directory";
    }
    add(vault, "p", "Enter a local folder for the older vault. Downloads stay in Kept downloads under Devices / Firmware.", "ws-secondary");

    function edited() {
      close();
      picker++;
      report("Unsaved equipment changes.");
    }
    for (const field of [serial, flash, folder]) field.oninput = edited;

    const display = section(right, "Interface");
    const touch = input(display, "Touch mode", [["auto", "Auto (detect a touchscreen)"],
      ["on", "On (touch-sized controls)"], ["off", "Off (pointer-sized controls)"]]);
    add(display, "p", "Auto checks this screen when you save. The workspace keeps the resulting density.", "ws-secondary");
    const saveTouch = command(row(display), "touch", (item, request) => {
      review(item, request, item.label, ["Set workspace density to " + request.density + "?"], () => {
        ready = changeDensity(request.density);
      });
    }, () => ({ density: touch.value === "on" || (touch.value === "auto" &&
      doc.defaultView.matchMedia("(any-pointer: coarse)").matches) ? "touch" : "default" }));
    store = persistence.mount(display, { ...context, csrf: csrf() });

    async function changeDensity(density) {
      fields.disabled = reload.disabled = true;
      try {
        workspace = await store.save({ ...workspace.state, density });
        if (!workspace || signal.aborted) return;
        const target = page.closest("[data-workspace]");
        target.dataset.density = workspace.state.density;
        doc.getElementById("workspace").dataset.density = workspace.state.density;
      } catch {
        saveTouch.disabled = true;
      } finally {
        fields.disabled = reload.disabled = false;
      }
    }

    const comm = section(right, "Cross-Communication");
    add(comm, "p", "Devices share one target pool. Discoveries with the same MAC address appear once. Sharing is always on.");
    add(comm, "p", "Ctrl+F · Search in Targets (listed shortcut only).", "ws-secondary");

    const uploads = section(right, "Wardrive uploads (WiGLE)");
    add(uploads, "p", "Tokens stay in local settings. Saving a token replaces the stored value. Uploads are separate.");
    if (reason("token")) add(uploads, "p", reason("token"), "ws-warning");
    else for (const [service, label] of [["wigle", "WiGLE"], ["wdgwars", "WDG Wars"]]) {
      const token = input(uploads, label + " token");
      token.type = "password";
      token.autocomplete = "new-password";
      token.maxLength = 1024;
      token.placeholder = "Leave blank to keep";
      command(token.parentElement, "token", (item, request) => {
        const value = token.value.trim();
        if (!value) return report("Enter a " + label + " token first.", "ws-warning");
        review(item, request, "Save " + label + " token", [
          "Replace the local " + label + " token? Keep a separate copy of the old value. No recording will be uploaded."
        ], () => {
          token.value = "";
          ready = exchange("/api/uploads/keys", { service, key: value });
        });
      }, () => ({ service }));
    }

    const actions = row(fields);
    command(actions, "reset", (item, request) => {
      review(item, request, "Reset Settings", [
        "Replace unsaved loadout, baud rates and vault folder with defaults?",
        "Save Settings to persist these changes. Touch mode, tokens and files stay unchanged."
      ], () => {
        hydrate(defaults(original));
        edited();
      });
    });

    function changes() {
      const patch = {};
      const rate = flash.value === "auto" ? null : Number(flash.value);
      if (Number(serial.value) !== original.serial.default_baud) patch.serial = { default_baud: Number(serial.value) };
      if (rate !== original.flash.flash_baud) patch.flash = { flash_baud: rate };
      if (folder.value.trim() !== original.vault.dir) patch.vault = { dir: folder.value.trim() };
      if (JSON.stringify(selection) !== JSON.stringify(loadout(original.interface?.loadout))) {
        patch.interface = { loadout: selection };
      }
      if (patch.vault && !patch.vault.dir) {
        report("Enter a vault directory.", "ws-warning");
        folder.focus();
        return;
      }
      if (!Object.keys(patch).length) {
        report("No equipment changes to save.");
        return;
      }
      return { changes: JSON.stringify(patch) };
    }

    command(actions, "save", (item, request) => {
      const patch = JSON.parse(request.changes);
      const lines = ["Save these equipment preferences on this computer?"];
      if (patch.interface) lines.push(mode.textContent, ...summary(selection), "Startup tools · " + selection.tools.join(", "));
      if (patch.serial) lines.push("Default Baud Rate · " + serial.value);
      if (patch.flash) lines.push("Flash Baud Rate · " + flash.value);
      if (patch.vault) lines.push("Check and create this vault folder if needed · " + patch.vault.dir);
      review(item, request, item.label, lines, () => { ready = exchange("/api/settings", patch); });
    }, changes);

    function report(words, tone = "ws-secondary") {
      status.textContent = words;
      status.className = "ws-status " + tone;
    }

    function hydrate(settings) {
      for (const [field, value] of [[serial, settings.serial.default_baud],
        [flash, settings.flash.flash_baud ?? "auto"]]) {
        field.value = String(value);
        if (!field.value) add(field, "option", String(value)).selected = true;
      }
      folder.value = settings.vault.dir;
      showSelection(loadout(settings.interface?.loadout));
    }

    function resultDialog(title, words) {
      modal(title, [words]);
      button(row(dialog), "Close", close).autofocus = true;
      dialog.showModal();
    }

    function failure(words) {
      report(words, "ws-danger");
      resultDialog("Error", words);
    }

    async function exchange(url, body) {
      const writing = !!body;
      picker++;
      fields.disabled = reload.disabled = true;
      report(writing ? "Saving…" : "Loading equipment…");
      let locked = true;
      try {
        const init = { method: writing ? "POST" : "GET", credentials: "same-origin",
          cache: "no-store", redirect: "error", signal };
        if (writing) {
          const token = csrf();
          if (!token) return failure("Session unavailable. Sign in again before saving.");
          init.headers = { "Content-Type": "application/json", "X-CSRF-Token": token };
          init.body = JSON.stringify(body);
        } else resolve("reload");
        const response = await context.fetch(url, init);
        if (signal.aborted) return;
        if (response.status === 401 || response.status === 403) {
          fields.replaceChildren();
          report("Access denied. Sign in and reopen Equipment.", "ws-danger");
          return;
        }
        if (writing && response.status === 400) {
          locked = false;
          return failure(body.service ? "Token rejected. Check the value and try again." :
            "Settings rejected. Check the rates, loadout and local folder permissions. Your edits are still here.");
        }
        const result = await response.json();
        if (signal.aborted) return;
        if (!response.ok || result.ok !== true) throw Error();
        if (body?.service) {
          if (result.service !== body.service || result.configured !== true) throw Error();
          locked = false;
          report("Upload token configured locally.", "ws-valid");
          return;
        }
        const settings = result.settings;
        if (!Number.isSafeInteger(settings?.serial?.default_baud) ||
            !(settings.flash?.flash_baud === null || Number.isSafeInteger(settings.flash?.flash_baud)) ||
            typeof settings.vault?.dir !== "string" ||
            typeof settings.vault.default_dir !== "string") throw Error();
        original = settings;
        hydrate(settings);
        locked = false;
        if (result.run_only) report("Settings applied for this session only. Check storage permissions.", "ws-warning");
        else if (result.problem) report("Check the settings warning in Preferences.", "ws-warning");
        else if (writing) report("Settings saved.", "ws-valid");
        else report(changed ? "Document changed. Review the reloaded preferences." : "Settings loaded.");
        if (writing) resultDialog("Settings", status.textContent);
      } catch {
        if (signal.aborted) return;
        if (writing) failure("Save status unknown. Reload equipment to check before trying again.");
        else report("Equipment unavailable. Reload equipment to try again.", "ws-warning");
      } finally {
        fields.disabled = locked;
        reload.disabled = !fields.childElementCount;
      }
    }

    async function load() {
      const [state] = await Promise.all([store.load().catch(() => null), exchange("/api/settings")]);
      if (signal.aborted) return;
      workspace = state;
      if (saveTouch) saveTouch.disabled = !state;
      touch.disabled = !state;
      if (state) touch.value = state.state.density === "touch" ? "on" : "off";
    }

    ready = load();
    return lifecycle;
  }

  return Object.freeze({ version: 1, mount, loadout, defaults, catalog });
});
