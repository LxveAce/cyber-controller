(function (global) {
  "use strict";

  const catalog = {
    pages: ["inventory"], roles: ["operator", "viewer"], capabilities: [],
    contexts: ["filePath", "folderPath", "savePath", "tray"],
    handlers: ["host.pick", "host.pickFolder", "host.pickSave", "host.show"],
  };
  const hostNames = { webview: "pywebview", qtwebengine: "QtWebEngine", browser: "Browser" };
  function isDesktop(host) {
    return host === "qtwebengine" || host === "webview";
  }

  const slots = { file: "pick", folder: "pickFolder", save: "pickSave" };
  const titles = new Map([
    ["firmware", "Select firmware image"], ["wordlist", "Select wordlist"],
    ["os_image", "Select OS image"], ["capture", "Select capture"], ["wardrive", "Select WiGLE CSV"],
  ]);

  function pickerTitle(mode, kind) {
    if (mode === "folder") return kind === "firmware_vault" ? "Select firmware vault folder" : "Select folder";
    if (mode === "save") return "Save file";
    return titles.get(kind) || "Select file";
  }

  // Unlike pickFolder, the native save slot hands the suggestion straight to the OS.
  function suggestedName(name) {
    if (typeof name !== "string" || !/^[\w-][\w. -]*$/.test(name) || /[. ]$/.test(name) ||
        /^(con|prn|aux|nul|com\d|lpt\d) *(?:\.|$)/i.test(name)) return "";
    return name;
  }

  function createAdapter(win, context, changed = () => {}) {
    let current = context;
    let pending;
    let destroyed = false;

    function reason(id, area) {
      if (destroyed || current.connected !== true) return "Host disconnected. Reconnect to continue.";
      return current.registry.reason(id, { ...current, context: area });
    }

    function resolve(id, area) {
      const { registry, documentId, revision } = current;
      return registry.resolve({ id, documentId, revision, registryRevision: registry.revision,
        request: {} }, { ...current, context: area });
    }

    function field() {
      if (!current.picker) return { reason: "Select a path field.", busy: false };
      const { mode, kind } = current.picker;
      if (!Object.hasOwn(slots, mode)) throw new TypeError("Unknown picker mode");
      const slot = slots[mode];
      const blocked = reason("host." + slot, mode + "Path") ||
        (typeof win.ccbridge?.[slot] !== "function" ? "Native dialog unavailable." : null);
      return { title: pickerTitle(mode, kind), slot, reason: blocked, busy: !!pending };
    }

    function choose(draft = current.picker?.current || "") {
      const { documentId, revision, picker } = current;
      const result = (state, path) => Object.freeze({ documentId, revision, state,
        ...(state === "selected" ? { path } : {}) });
      const { slot, title, reason: blocked } = field();
      if (blocked || pending) return Promise.resolve(result(blocked ? "unavailable" : "busy"));
      const command = resolve("host." + slot, picker.mode + "Path");
      if (command.handler !== "host." + slot || command.confirmation !== "none") {
        return Promise.resolve(result("unavailable"));
      }
      const bridge = win.ccbridge;
      const kind = picker.kind || "";
      const args = slot === "pickSave" ? [title, suggestedName(picker.suggested)] :
        slot === "pickFolder" ? [kind, draft] : [kind];
      return new Promise(done => {
        function finish(state, path) {
          if (pending?.finish !== finish) return;
          pending = undefined;
          done(result(bridge === win.ccbridge ? state : "stale", path));
        }
        pending = { bridge, finish };
        try {
          bridge[slot](...args, path => {
            if (typeof path !== "string" || /[\0\r\n]/.test(path)) finish("failed");
            else finish(path ? "selected" : "cancelled", path);
          });
        } catch {
          finish("failed");
        }
      });
    }

    function ready() {
      if (current.host !== "qtwebengine") return;
      if (pending && pending.bridge !== win.ccbridge) pending.finish("stale");
      changed(current);
    }

    function quitReason() {
      return reason("window.quit", "global") ||
        (typeof current.windowView?.invoke !== "function" ? "Desktop close unavailable." : null);
    }

    function quit() {
      if (!quitReason()) return current.windowView.invoke(resolve("window.quit", "global").id);
    }

    function tray(action) {
      if (current.host !== "qtwebengine" || current.tray !== true) return;
      if (action === "Quit") return quit();
      if ((action === "Show" || action === "click") && !reason("host.show", "tray")) {
        return current.showWindow?.(resolve("host.show", "tray").id);
      }
    }

    function notify(title, body) {
      if (destroyed || current.connected !== true || current.host !== "qtwebengine" ||
          !catalog.roles.includes(current.role) || current.tray === false ||
          typeof win.ccbridge?.notify !== "function") return "unavailable";
      try {
        win.ccbridge.notify(title || "Cyber Controller", body || "");
        return "requested";
      } catch {
        return "failed";
      }
    }

    win.addEventListener("ccbridge-ready", ready);
    return {
      field, choose, quit, quitReason, tray, notify,
      update(next) {
        const sameDocument = (next.documentId ?? current.documentId) === current.documentId;
        if (destroyed || !Number.isSafeInteger(next.revision) || next.revision < 0 ||
            (sameDocument && next.revision <= current.revision)) return;
        pending?.finish("stale");
        const sameHost = (next.host ?? current.host) === current.host;
        const keepField = sameDocument && sameHost && (next.role ?? current.role) === current.role;
        current = Object.freeze({ ...current, picker: keepField ? current.picker : undefined,
          tray: sameHost ? current.tray : undefined, ...next });
        changed(current);
      },
      destroy() {
        destroyed = true;
        pending?.finish("stale");
        win.removeEventListener("ccbridge-ready", ready);
      },
    };
  }

  const qtKeys = [
    ["Quit", "Ctrl+Q"], ["Zoom in", "Ctrl++", "Ctrl+="], ["Zoom out", "Ctrl+-"],
    ["Reset zoom", "Ctrl+0"], ["Reload", "F5"], ["Toggle full screen", "F11"],
  ];

  function mount(root, context) {
    const doc = root.ownerDocument;
    let current;
    const adapter = createAdapter(doc.defaultView, context, render);

    function element(tag, text, className) {
      const node = doc.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    const panel = element("section", "", "ws-host");
    panel.setAttribute("aria-label", "Workspace host");
    const bar = element("div", "", "ws-host-line");
    const name = element("h2");
    const link = element("span", "", "ws-status");
    const quit = element("button");
    quit.type = "button";
    quit.addEventListener("click", adapter.quit);
    bar.append(name, link, quit);

    const selection = element("div", "", "ws-host-picker");
    const row = element("div", "", "ws-host-line");
    const label = element("label");
    const input = element("input");
    input.autocomplete = "off";
    input.spellcheck = false;
    input.id = "host-path";
    label.htmlFor = input.id;
    const browse = element("button");
    browse.type = "button";
    const status = element("div", "", "ws-status");
    status.setAttribute("role", "status");
    status.id = "host-selection";
    input.setAttribute("aria-describedby", status.id);
    browse.setAttribute("aria-describedby", status.id);
    row.append(label, input, browse);
    selection.append(row, status);

    const details = element("div", "", "ws-host-details");
    panel.append(bar, selection, details);
    root.append(panel);

    function group(title, rows, tag = "span") {
      const section = element("section");
      const list = element("dl");
      for (const [term, ...values] of rows) {
        const line = element("div");
        const value = element("dd");
        for (const text of values) value.append(element(tag, text));
        line.append(element("dt", term), value);
        list.append(line);
      }
      section.append(element("h3", title), list);
      details.append(section);
    }

    function command(id) {
      return current.registry.commands.find(item => item.id === id &&
        item.roles.includes(current.role) && item.hosts.includes(current.host));
    }

    function render(next) {
      const { host, role, picker, tray, connected } = next;
      const qt = host === "qtwebengine";
      const sameField = current && next.documentId === current.documentId && role === current.role &&
        host === current.host && picker === current.picker;
      current = next;
      name.textContent = hostNames[host] || "Unknown host";
      const close = command("window.quit");
      quit.hidden = !close;
      quit.textContent = close?.label || "";
      const blocked = adapter.quitReason();
      quit.disabled = !!blocked;
      quit.title = blocked || "";
      link.textContent = connected !== true ? "Host disconnected. Reconnect to continue." :
        close && blocked ? blocked : "Connected";
      link.className = connected === true && !(close && blocked) ? "ws-status" : "ws-status ws-warning";

      selection.hidden = !picker || role !== "operator" || !Object.hasOwn(hostNames, host);
      if (selection.hidden) input.value = "";
      else {
        const field = adapter.field();
        const action = command("host." + field.slot);
        if (!sameField) input.value = picker.current || "";
        label.textContent = field.title;
        input.disabled = connected !== true;
        input.readOnly = field.busy;
        browse.hidden = !action;
        browse.textContent = action?.label || "";
        browse.disabled = !!field.reason;
        browse.setAttribute("aria-disabled", String(field.busy || !!field.reason));
        if (field.busy) status.textContent = "Waiting for the dialog…";
        else if (input.disabled) status.textContent = "Path entry unavailable.";
        else if (action && field.reason) status.textContent = field.reason + " Enter the path here.";
        else if (picker.mode === "save") status.textContent = "Choose a destination. Saving is a separate step.";
        else status.textContent = action ? "Enter a local path or browse." : "Enter a local path.";
      }

      details.replaceChildren();
      if (!isDesktop(host)) return;
      const rows = [["Close", "The app checks for running work before it closes."],
        ["Downloads", qt ? "Choose a destination in Save file." : "The system webview handles downloads."]];
      if (qt) {
        rows.push(["Window position", "Qt restores the saved size and position when available."],
          ["System tray", tray === true ? "Click the icon or choose Show to restore the window. Quit requests a close." :
            tray === false ? "Unavailable" : "Unknown"]);
      }
      group("Window", rows);
      if (qt) group("Qt shortcuts", qtKeys, "kbd");
    }

    input.addEventListener("input", () => {
      status.textContent = "Review the path before continuing.";
    });
    input.addEventListener("change", () => {
      if (selection.hidden || input.disabled || input.readOnly) return;
      current.picker.onSelect?.(Object.freeze({ documentId: current.documentId,
        revision: current.revision, state: "draft", path: input.value }));
    });

    async function choose() {
      if (selection.hidden || browse.hidden || browse.disabled || adapter.field().busy) return;
      const source = current;
      const reply = adapter.choose(input.value);
      input.readOnly = true;
      browse.setAttribute("aria-disabled", "true");
      status.textContent = "Waiting for the dialog…";
      const result = await reply;
      if (current !== source || !panel.isConnected) return;
      render(current);
      if (result.state === "selected") {
        input.value = result.path;
        status.textContent = "Path selected. Review it before continuing.";
        current.picker.onSelect?.(result);
      } else if (result.state === "cancelled") {
        status.textContent = "Selection cancelled. The path is unchanged.";
      } else if (result.state === "failed") {
        status.textContent = "Could not read the selection. Enter the path or try again.";
      }
    }
    browse.addEventListener("click", choose);
    render(context);
    return {
      choose, tray: adapter.tray, notify: adapter.notify, quit: adapter.quit, update: adapter.update,
      destroy() {
        adapter.destroy();
        panel.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, catalog, isDesktop, createAdapter, mount });
  if (typeof module === "object" && module.exports) module.exports = api;
  else global.CCHostAdapters = api;
})(globalThis);
