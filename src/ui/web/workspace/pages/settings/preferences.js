(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"));
  } else {
    root.CCPreferences = factory(root.CCCommandRegistry);
  }
})(globalThis, function (commands) {
  "use strict";

  const choices = {
    tools: {
      hunt: "Hunt", operate: "Operate", crack: "Crack", recon: "Recon", ruview: "RuView",
      drive: "Drive", scanners: "Scanner Nodes", radio: "Radio", lora: "LoRa", alerts: "Alerts",
      map: "Map", "offline-data": "Offline Data", terminal: "Terminal"
    },
    hardware: {
      esp32: "ESP32", bw16: "BW16", flipper: "Flipper", raspberry_pi: "Raspberry Pi",
      android_adb: "Android (ADB)", gps: "GPS", usb_os: "USB OS"
    },
    firmwares: {
      marauder: "Marauder", ghostesp: "GhostESP", bruce: "Bruce", halehound: "HaleHound",
      esp32_div: "ESP32 DIV", flipper: "Flipper", meshtastic: "Meshtastic", bw16: "BW16",
      bluejammer: "BlueJammer"
    }
  };
  const defaults = { tools: Object.keys(choices.tools), hardware: ["esp32"], firmwares: ["marauder"] };
  const warnings = {
    confirm_dangerous: ["Confirm dangerous commands", "Ask before running a dangerous command."],
    suppress_all_warnings: ["Suppress all safety warnings",
      "After the first-use notice, this turns off dangerous command confirmations."],
    connect_on_arrival: ["Connect boards when they arrive",
      "Opening the port can restart a board. Boards already present stay disconnected."],
    identify_on_connect: ["Identify boards as soon as they connect",
      "Unlock the board first. Identification sends commands that can count as failed password attempts at a Dead Man’s Switch prompt."]
  };

  function createRegistry({ slug, version, commands: items }) {
    if (slug !== "preferences") throw Error("Invalid Preferences page.");
    return commands.createRegistry({ version, commands: items, revision: "preferences-v1", disabled: {} }, {
      pages: [slug], contexts: ["document", slug], roles: ["operator", "viewer"],
      capabilities: ["localOnly", "madeHere", "picker"],
      handlers: ["load", "ports", "restore", "discard", "browse", "save", "reset"].map(id => slug + "." + id)
    });
  }

  function validReply(reply, reset) {
    const s = reply?.settings;
    if (reply?.ok !== true || !s || (reply.run_only !== undefined && typeof reply.run_only !== "boolean") ||
        !Number.isSafeInteger(s.serial?.default_baud) || typeof s.serial.default_port !== "string" ||
        !(s.flash?.flash_baud === null || Number.isSafeInteger(s.flash?.flash_baud)) ||
        s.interface?.theme !== "dark" || typeof s.uploads?.wigle_token_set !== "boolean" ||
        typeof s.security?.secure_container !== "boolean" || typeof s.vault?.dir !== "string" ||
        !s.vault.dir.trim() || !Object.keys(warnings).every(key => typeof s.safety?.[key] === "boolean")) {
      return false;
    }
    const saved = s.interface.loadout;
    if (saved !== undefined && (typeof saved?.configured !== "boolean" || typeof saved.full_stack !== "boolean" ||
        !Object.keys(choices).every(key => Array.isArray(saved[key]) &&
          saved[key].every(id => typeof id === "string" && Object.hasOwn(choices[key], id))))) return false;
    if (!reset) return reply.reset !== true;
    return reply.reset === true && Array.isArray(reply.removed) && reply.removed.length <= 64 &&
      reply.removed.every(name => typeof name === "string") &&
      Number.isSafeInteger(reply.removed_more) && reply.removed_more >= 0;
  }

  function confirmsChanges(settings, changes) {
    for (const [section, fields] of Object.entries(changes)) {
      for (const [name, value] of Object.entries(fields)) {
        if (name === "wigle_token") {
          if (!settings.uploads.wigle_token_set) return false;
        } else if (name === "loadout") {
          const saved = settings.interface.loadout;
          if (!saved?.configured || saved.full_stack !== value.full_stack) return false;
          for (const key of Object.keys(choices)) {
            const expected = key === "tools" && !value.tools.length ? defaults.tools : value[key];
            if (saved[key].length !== expected.length || !expected.every(id => saved[key].includes(id))) return false;
          }
        } else if (settings[section][name] !== value) return false;
      }
    }
    return true;
  }

  function mount(host, initial) {
    let context = initial;
    let view = render(host, context);
    return {
      get ready() { return view?.ready; },
      update(next) {
        if (!view || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return false;
        view.destroy();
        context = { ...context, ...next };
        view = render(host, context);
        return true;
      },
      destroy() {
        view?.destroy();
        view = null;
      }
    };
  }

  function render(host, context) {
    const { registry, documentId, revision } = context;
    const doc = host.ownerDocument;
    const access = { ...context, context: context.context || "document",
      capabilities: { ...context.capabilities, picker: typeof context.pickFolder === "function" } };
    const reason = key => registry.reason("preferences." + key, access);
    const life = new AbortController();
    const { signal } = life;
    function resolve(key, request = {}) {
      const id = "preferences." + key;
      const item = registry.resolve({ id, documentId, revision, registryRevision: registry.revision, request }, access);
      if (item.page !== "preferences" || item.handler !== id) throw Error("Wrong command.");
      return item;
    }

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "preferences");
    page.setAttribute("aria-label", "Preferences");
    page.dataset.workspace = "";
    const shell = doc.getElementById("workspace");
    page.dataset.theme = context.theme || shell?.dataset.theme || "dark";
    const status = add(page, "p", "", "ws-status");
    status.setAttribute("role", "status");
    let dialog;
    function dismiss() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }
    function destroy() {
      life.abort();
      dismiss();
      page.remove();
    }
    function deny() {
      life.abort();
      dismiss();
      page.replaceChildren(status);
      status.className = "ws-warning";
      status.textContent = "Access denied. Sign in as an operator on this computer and reopen Preferences.";
    }
    if (reason("load")) {
      deny();
      status.textContent += " " + reason("load");
      return { ready: Promise.resolve(), destroy };
    }
    doc.addEventListener("cancelConfirmation", dismiss, { signal });

    function group(parent, title) {
      const section = add(parent, "section");
      add(section, "h2", title);
      return add(section, "div", "", "pref-fields");
    }

    function note(parent, words, control) {
      const line = add(parent, "p", words, "ws-status ws-secondary");
      if (control) {
        line.id = control.id + "-note";
        control.setAttribute("aria-describedby", line.id);
      }
      return line;
    }

    function field(parent, name, label, kind = "select") {
      const row = add(parent, "div", "", "pref-row");
      const node = add(row, kind === "select" ? "select" : "input");
      node.id = "pref-" + name;
      if (kind !== "select") node.type = kind;
      const caption = add(row, "label", label);
      caption.htmlFor = node.id;
      if (kind !== "checkbox") row.prepend(caption);
      return node;
    }

    function check(parent, name, label) {
      const node = field(parent, name, label, "checkbox");
      node.onkeydown = event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        if (!event.repeat) node.click();
      };
      return node;
    }

    function option(control, value, label = String(value)) {
      add(control, "option", label).value = String(value);
    }

    function button(parent, label, click) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = () => {
        if (!signal.aborted && !node.disabled) click();
      };
      return node;
    }

    function action(parent, key, click) {
      const item = registry.commands.find(entry => entry.id === "preferences." + key);
      const node = button(parent, item?.menuPath.at(-1) || key, () => {
        if (!reason(key)) click();
      });
      if (reason(key)) {
        node.disabled = true;
        node.setAttribute("aria-description", reason(key));
      }
      return node;
    }

    const review = group(page, "Review saved choices");
    const toolbar = add(review, "div", "", "pref-actions");
    const save = action(toolbar, "save", () => confirmChange(false));
    const discard = action(toolbar, "discard", () => {
      resolve("discard");
      fill(saved);
      show("Edits discarded.");
    });
    const reset = action(toolbar, "reset", () => confirmChange(true));
    reset.className = "ws-danger";
    const retry = action(toolbar, "load", () => exchange("load"));
    toolbar.append(status);
    const recovery = note(review, "Check these values before saving. Defaults can replace choices from a damaged file.");
    const form = add(page, "fieldset", "", "pref-columns");
    form.setAttribute("aria-label", "Saved choices");
    const left = add(form, "div", "", "pref-column");
    const right = add(form, "div", "", "pref-column");
    const serial = group(left, "Serial Defaults");
    const port = field(serial, "port", "Default serial port");
    const portsRow = add(serial, "div", "", "pref-actions");
    const refresh = action(portsRow, "ports", refreshPorts);
    const portStatus = note(portsRow, "");
    portStatus.id = "pref-port-status";
    portStatus.setAttribute("role", "status");
    note(serial, "Saving a port does not connect it. Check the board before connecting.", port);
    port.setAttribute("aria-describedby", "pref-port-note pref-port-status");
    const baud = field(serial, "baud", "Default baud");
    const flash = field(group(left, "Flash Defaults"), "flash", "Flash baud");
    const display = group(left, "Display");
    const size = field(display, "size", "Text size");
    for (const label of ["Normal", "Large", "Largest"]) option(size, label.toLowerCase(), label);
    const touch = check(display, "touch", "Touch-friendly controls");
    const displayStatus = note(display, "Changes apply immediately and save in this browser.");
    displayStatus.setAttribute("role", "status");
    const theme = field(display, "theme", "Theme");
    option(theme, "dark", "Dark");
    theme.disabled = true;
    const themeNote = note(display, "The previous layout uses Dark. ", theme);
    const appearance = context.router.resolve("/work/settings/appearance");
    add(themeNote, "a", "Choose the workspace theme in Appearance").href = appearance.fallback || appearance.href;

    function applyDisplay() {
      page.dataset.size = size.value;
      page.dataset.density = touch.checked ? "touch" : (context.density || shell?.dataset.density || "default");
    }
    try {
      const stored = JSON.parse((context.storage || globalThis.localStorage).getItem("cc.display") || "null");
      if (["large", "largest"].includes(stored?.size)) size.value = stored.size;
      touch.checked = stored?.touch === true;
    } catch {
      displayStatus.textContent = "Could not read browser display choices.";
    }
    applyDisplay();
    size.onchange = touch.onchange = () => {
      applyDisplay();
      try {
        (context.storage || globalThis.localStorage).setItem("cc.display",
          JSON.stringify({ size: size.value, touch: touch.checked }));
        displayStatus.textContent = "Display settings saved in this browser.";
      } catch {
        displayStatus.textContent = "Display changed for this page only. Browser storage is unavailable.";
      }
    };

    let picker = 0;
    const folder = group(left, "Firmware vault");
    const path = field(folder, "folder", "Vault directory", "text");
    path.autocomplete = "off";
    path.spellcheck = false;
    const browse = action(folder, "browse", () => {
      resolve("browse");
      const ticket = ++picker;
      context.pickFolder("firmware_vault", path.value, value => {
        if (signal.aborted || ticket !== picker || typeof value !== "string" || !value.trim()) return;
        path.value = value;
        edited();
      });
    });
    if (browse.disabled) note(folder, "Type a folder path. Browse needs the desktop picker.", path);
    folder.onkeydown = event => {
      if (browse.disabled || !["ArrowDown", "ArrowUp"].includes(event.key)) return;
      event.preventDefault();
      (event.target === path ? browse : path).focus();
    };

    const safety = group(right, "Safety & Disclaimers");
    const switches = {};
    for (const [key, [label, help]] of Object.entries(warnings)) {
      switches[key] = check(safety, key, label);
      switches[key].setAttribute("role", "switch");
      note(safety, help, switches[key]).className = "ws-status ws-warning";
    }
    const container = group(right, "Secure Container");
    const secure = check(container, "secure", "Encrypt saved macros");
    secure.setAttribute("role", "switch");
    note(container, "Unlock the access gate first. Logs, captures and shared exports stay unencrypted.", secure);
    const uploads = group(right, "Wardrive Uploads");
    const token = field(uploads, "token", "WiGLE token", "password");
    token.autocomplete = "new-password";
    const tokenState = note(uploads, "", token);

    const layout = group(form, "Startup loadout");
    action(layout, "restore", () => {
      resolve("restore");
      for (const box of boxes.tools) box.checked = true;
      edited();
    });
    note(layout, "Save to change startup tools. An empty selection shows every tool. Device and Settings stay available.");
    const tools = add(layout, "div", "", "pref-grid");
    const more = add(layout, "details");
    add(more, "summary", "Hardware and firmware");
    const boxes = {};
    for (const [key, options] of Object.entries(choices)) {
      if (key !== "tools") add(more, "h3", key === "hardware" ? "Hardware" : "Firmware");
      const grid = key === "tools" ? tools : add(more, "div", "", "pref-grid");
      boxes[key] = Object.entries(options).map(([id, label]) => {
        const box = check(grid, key + "-" + id, label);
        box.value = id;
        box.name = key;
        return box;
      });
    }

    let saved;
    let runOnly = false;
    let phase;
    let live;
    let portTicket = 0;

    function show(text, warning = false) {
      status.className = warning || runOnly ? "ws-status ws-warning" : "ws-status";
      status.textContent = runOnly ? text + " Changes last only until the app closes." : text;
    }

    function lock(next) {
      phase = next;
      form.disabled = next !== "ready" || !!reason("save");
      save.disabled = form.disabled || !context.csrf || !context.stopAll;
      reset.disabled = next !== "ready" || !!reason("reset") || !context.csrf || !context.stopAll;
      discard.disabled = form.disabled || !!reason("discard");
      retry.hidden = !["unavailable", "uncertain"].includes(next);
      retry.textContent = next === "uncertain" ? "Reload saved settings" : "Retry loading";
      retry.disabled = retry.hidden;
      if (next === "ready") {
        for (const [node, key] of [[save, "save"], [reset, "reset"]]) {
          if (node.disabled) node.setAttribute("aria-description", reason(key) || "Reopen the workspace to make changes.");
        }
      }
    }

    function edited() {
      picker++;
      dismiss();
      if (phase === "ready") show("Unsaved changes.");
    }
    form.oninput = form.onchange = event => {
      if (event.target !== size && event.target !== touch) edited();
    };

    function listPorts(selected) {
      port.replaceChildren();
      option(port, "", "No preference");
      const names = new Set(live);
      names.add(saved.serial.default_port);
      names.add(selected);
      for (const name of names) {
        if (name) option(port, name, live && !live.has(name) ? name + " (not present)" : name);
      }
      port.value = selected;
      port.disabled = !live;
    }

    async function refreshPorts() {
      const ticket = ++portTicket;
      port.disabled = refresh.disabled = true;
      portStatus.textContent = reason("ports") || "Checking serial ports…";
      if (reason("ports")) return;
      try {
        resolve("ports");
        const response = await context.fetch("/api/devices?ports=live", {
          method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error", signal
        });
        if (signal.aborted || ticket !== portTicket) return;
        if ([401, 403].includes(response.status)) return deny();
        const rows = await response.json();
        if (signal.aborted || ticket !== portTicket) return;
        if (!response.ok || !Array.isArray(rows) ||
            !rows.every(row => typeof row?.port === "string" && row.port.trim())) throw Error();
        live = new Set(rows.map(row => row.port));
        const prior = saved.serial.default_port;
        portStatus.textContent = prior && !live.has(prior) ? "Saved port " + prior + " is not present." :
          live.size ? "Available ports · " + live.size : "No serial ports found.";
      } catch {
        if (signal.aborted || ticket !== portTicket) return;
        live = null;
        portStatus.textContent = "Could not check serial ports. Refresh ports to try again.";
      }
      listPorts(port.value);
      refresh.disabled = false;
    }

    function fill(s) {
      picker++;
      listPorts(s.serial.default_port);
      function speed(input, value, rates) {
        input.replaceChildren();
        if (input === flash) option(input, "auto", "Auto (firmware default)");
        for (const rate of rates) option(input, rate);
        if (value !== null && !rates.includes(value)) option(input, value, value + " (custom)");
        input.value = String(value ?? "auto");
      }
      speed(baud, s.serial.default_baud, [9600, 19200, 38400, 57600, 115200, 230400, 460800, 921600]);
      speed(flash, s.flash.flash_baud, [921600, 460800, 230400, 115200]);
      for (const [key, node] of Object.entries(switches)) node.checked = s.safety[key];
      secure.checked = s.security.secure_container;
      path.value = s.vault.dir;
      token.value = "";
      tokenState.textContent = (s.uploads.wigle_token_set ? "Token set." : "Token not set.") +
        " Leave blank to keep the saved choice.";
      for (const [key, group] of Object.entries(boxes)) {
        const selection = (s.interface.loadout || defaults)[key];
        for (const box of group) box.checked = selection.includes(box.value);
      }
    }

    function draft() {
      const body = {};
      const lines = [];
      function change(section, key, value, label, text = value) {
        if (value === saved[section][key]) return;
        (body[section] ||= {})[key] = value;
        lines.push(label + " · " + text);
      }
      change("serial", "default_port", port.value, "Default serial port", port.value || "No preference");
      change("serial", "default_baud", Number(baud.value), "Default baud");
      change("flash", "flash_baud", flash.value === "auto" ? null : Number(flash.value),
        "Flash baud", flash.selectedOptions[0].text);
      change("vault", "dir", path.value.trim(), "Vault directory", "Replace folder");
      for (const [key, node] of Object.entries(switches)) {
        change("safety", key, node.checked, warnings[key][0], node.checked ? "On" : "Off");
      }
      change("security", "secure_container", secure.checked, "Encrypt saved macros", secure.checked ? "On" : "Off");
      if (token.value.trim()) {
        body.uploads = { wigle_token: token.value.trim() };
        lines.push("WiGLE token · Replace stored value");
      }
      const loadout = { configured: true, full_stack: true };
      const prior = saved.interface.loadout || defaults;
      for (const [key, group] of Object.entries(boxes)) {
        loadout[key] = group.filter(box => box.checked).map(box => box.value);
        if (loadout[key].length !== group.length) loadout.full_stack = false;
        if (group.some(box => box.checked !== prior[key].includes(box.value))) {
          body.interface = { loadout };
          const labels = loadout[key].map(id => choices[key][id]);
          lines.push(({ tools: "Tools", hardware: "Hardware", firmwares: "Firmware" })[key] +
            " · " + (labels.join(", ") || (key === "tools" ? "All" : "None")));
        }
      }
      return { changes: JSON.stringify(body), lines };
    }

    function confirmChange(isReset) {
      if (phase !== "ready" || dialog) return;
      const key = isReset ? "reset" : "save";
      const { changes, lines } = draft();
      if (!isReset) {
        if (!lines.length) return show("No changes to save.");
        if (!path.value.trim()) {
          path.focus();
          return show("Enter a vault directory.", true);
        }
        if (port.value && port.value !== saved.serial.default_port && (port.disabled || !live?.has(port.value))) {
          return show("Refresh ports and choose an available port.", true);
        }
      }
      picker++;
      const request = isReset ? {} : { changes };
      const item = resolve(key, request);
      const title = isReset ? "Reset settings to defaults?" : "Save Settings?";
      const panel = dialog = add(page, "dialog");
      panel.setAttribute("aria-label", title);
      panel.oncancel = event => {
        event.preventDefault();
        dismiss();
      };
      const bar = add(panel, "div", "", "pref-actions");
      add(bar, "h2", title);
      button(bar, "STOP ALL", () => {
        dismiss();
        context.stopAll();
      }).className = "emergency";
      add(panel, "p", item.dangerClass.join(" · ") + " · This computer · Revision " + revision, "ws-danger");
      if (isReset) {
        add(panel, "p", "This clears the WiGLE token, WDG Wars token, Wardrift key, RuView address and RuView token. You may lose keys and tokens without a separate copy.");
        add(panel, "p", "It resets the GPS service address, Nmap path, tshark program selection, " +
          "SDR program paths, Aircraft decoder folder, handheld log import folder, custom vault " +
          "location and BlueJammer control-map path.");
        add(panel, "p", "Saved choices, extra settings and unsaved edits will be lost. Files and remote recordings remain.");
      } else {
        const list = add(panel, "ul");
        for (const line of lines) add(list, "li", line);
        for (const [id, node] of Object.entries(switches)) {
          if (node.checked !== saved.safety[id] && node.checked) add(panel, "p", warnings[id][1], "ws-warning");
        }
      }
      const buttons = add(panel, "div", "", "pref-actions");
      button(buttons, "Cancel", dismiss).autofocus = true;
      button(buttons, item.menuPath.at(-1), () => {
        if (dialog !== panel || !panel.open) return;
        dismiss();
        if (phase !== "ready" || draft().changes !== changes || reason(key)) {
          return show("Choices changed. Review them again.", true);
        }
        resolve(key, request);
        exchange(key, isReset ? JSON.stringify({ reset: true }) : changes);
      });
      panel.showModal();
    }

    async function exchange(key, body) {
      const resetRequest = key === "reset";
      if (!body) resolve("load");
      lock("busy");
      ++portTicket;
      ++picker;
      show(!body ? "Loading settings…" : resetRequest ? "Resetting settings…" : "Saving settings…");
      const init = { method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error", signal };
      if (body) {
        init.method = "POST";
        init.headers = { "Content-Type": "application/json", "X-CSRF-Token": context.csrf };
        init.body = body;
      }
      try {
        const response = await context.fetch("/api/settings", init);
        if (signal.aborted) return;
        if ([401, 403].includes(response.status)) return deny();
        if (response.status === 409) {
          lock("uncertain");
          return show("Settings changed elsewhere. Reload saved settings before editing.", true);
        }
        if (body && response.status === 400) {
          lock("ready");
          show("Changes refused. Check your choices and try again.", true);
          return refreshPorts();
        }
        const reply = await response.json();
        if (signal.aborted) return;
        if (!response.ok || !validReply(reply, resetRequest)) throw Error();
        if (key === "save" && !confirmsChanges(reply.settings, JSON.parse(body))) throw Error();
        saved = reply.settings;
        runOnly = reply.run_only === true || reply.recovery?.state === "run_only";
        live = null;
        fill(saved);
        lock("ready");
        let result = !body ? "Settings loaded." : resetRequest ? "Settings reset." : "Settings saved.";
        if (reply.run_only) result = resetRequest ? "Reset for this run only." : "Changes were not written to disk.";
        if (resetRequest) {
          const fields = reply.removed.map(name => name.endsWith(".folder") ? "Saved folder location" : name);
          result += fields.length ? " Fields reset or removed · " + fields.join(", ") :
            " No saved fields changed.";
          if (reply.removed_more) result += " Plus " + reply.removed_more + " more.";
        }
        recovery.textContent = reply.recovery?.message || reply.problem ||
          "Check these values before saving. Defaults can replace choices from a damaged file.";
        recovery.className = reply.problem || reply.recovery ? "ws-status ws-warning" : "ws-status ws-secondary";
        show(result, reply.run_only);
        return refreshPorts();
      } catch {
        if (signal.aborted) return;
        lock(saved ? "uncertain" : "unavailable");
        show(saved ? "Write status unknown. Your edits remain here. Reload saved settings to check." :
          "Could not load settings. Retry loading before editing.", true);
      }
    }

    return { ready: exchange("load"), destroy };
  }

  return Object.freeze({ version: 1, mount, createRegistry, validReply });
});
