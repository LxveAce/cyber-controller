(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"));
  } else {
    root.CCHelp = factory(root.CCCommandRegistry);
  }
})(globalThis, function (commands) {
  "use strict";

  const groups = {
    "Offline guides": ["guide", "howto", "recon", "parity", "terms"],
    "Workspace": ["user", "shortcuts", "launch", "layout"],
    "Support": ["credits", "about"]
  };
  const chapters = [
    ["Layout", "Choose a stage on the left, then a page. Settings stays below the list. Open documents have their own tabs. The bottom dock holds Log, Tasks, Alerts and Terminal."],
    ["Flash", "In Devices / Firmware, check the selected board and image. Read the backup and erase notices before writing. A finished job alone does not verify the board."],
    ["Device Control", "Choose the device in Inventory. Use Operate / Console for command forms or Terminal for serial text. Check the selected device before sending."],
    ["Health Monitor", "Open device details in Inventory. Check the time of the latest reading. Unknown means there is no current measurement."],
    ["Targets", "In Scan / Targets, select a row to inspect it. Filtering changes what you see. Clear the filter to find a hidden selection."],
    ["Cross-Comm", "Open Operate / Messages to review messages between devices. Check the sender, destination and delivery status separately."],
    ["Macros", "Open Operate / Macros to inspect a sequence. Review each step and its destination before replay. Past approval does not carry over."],
    ["Dead Man's Switch", "Review access requirements in Settings / Access. Keep recovery information private. Check the warnings before changing protection or attempting to unlock a device."],
    ["Settings", "Appearance controls colours and density. Preferences holds equipment choices. Open Notifications for alert policy and Updates for version information."]
  ];
  const regions = [
    ["Menu bar", "Top line", "File, Edit, View, Go, Run, Statistics, Tools and Help."],
    ["Toolbar", "Below the menus", "STOP ALL, then Open, Save, Start, Stop, Restart, Find, Export and Detach. A greyed button names why it is off."],
    ["Instruments", "Toolbar, right", "The device picker, SAFE, ARMED or NOT SURE, and the TX count."],
    ["Workspace tree", "Left", "The stages Devices, Scan, Capture, Analyze, Operate and Reports with their pages."],
    ["Session", "Left, below the tree", "Devices, Targets and Files known in this session."],
    ["Tabs", "Above the document", "Open pages. Ctrl+Page Up and Ctrl+Page Down switch them."],
    ["Dock", "Below the document", "Log, Tasks, Alerts and Terminal."],
    ["Status bar", "Bottom line", "The document counts, live activity and warnings."]
  ];
  const shortcuts = [
    ["Workspace", "Ctrl+Shift+F12", "Request STOP ALL immediately. Check each receipt."],
    ["Workspace", "F6 / Shift+F6", "Move forward or back between regions."],
    ["Menu", "F10", "Focus the application menu."],
    ["Commands", "Ctrl+K", "Open the command palette."],
    ["Selection", "Shift+F10", "Open available actions."],
    ["Documents", "Ctrl+Page Up / Down", "Switch documents where supported."],
    ["Table", "Ctrl+G", "Go to a row."],
    ["Table", "Ctrl+C", "Copy the selection."],
    ["Filter", "/", "Focus the filter from outside an editor."],
    ["Filter", "Enter / Esc", "Apply or restore the expression."],
    ["Run bar", "F5 / Shift+F5", "Start or stop the selected job."],
    ["Run bar", "Ctrl+Enter", "Run the current request."],
    ["Help", "Esc", "Close the topic or cancel a review."]
  ];
  const modes = {
    desktop: ["Desktop", "--ui desktop", "Open the workspace in a native window. A browser may open if the desktop host is unavailable."],
    web: ["Browser", "--ui web", "Start the web server and open the workspace in a browser."],
    server: ["Server only", "--ui web --no-browser", "Start the web server without opening a browser. Sign in from a browser to use the workspace."],
    terminal: ["Terminal", "--ui terminal", "Use the standalone serial console in an available terminal. The Terminal dock is part of the graphical workspace."]
  };

  function createRegistry(manifest, shared) {
    if (manifest.slug !== "help") throw Error("Invalid Help page.");
    const guide = shared.commands.find(item => item.id === "help.guide");
    const handlers = [...Object.values(groups).flat().filter(key => key !== "guide"),
      "open"].map(key => "help." + key);
    return commands.createRegistry({
      version: manifest.version, revision: "help-v1", commands: [guide, ...manifest.commands], disabled: {}
    }, { pages: ["help"], handlers, roles: ["operator", "viewer"], contexts: ["document", "help"],
      capabilities: ["local"] });
  }

  function comparison(text) {
    const section = text.split(/^## Recon beside Nmap\s*$/m)[1]?.split(/^## /m)[0];
    if (!section) return null;
    const lines = section.trim().split(/\r?\n/);
    const first = lines.findIndex(line => line.startsWith("|"));
    if (first < 0) return null;
    const rows = [];
    let end = first;
    while (lines[end]?.startsWith("|")) {
      const line = lines[end++].trim();
      if (!line.endsWith("|")) return null;
      const cells = line.slice(1, -1).split("|").map(cell => cell.trim());
      if (rows.length && cells.length !== rows[0].length) return null;
      rows.push(cells);
    }
    if (rows.length < 3 || !rows[1].every(cell => /^:?-+:?$/.test(cell))) return null;
    return { before: lines.slice(0, first).join("\n"), rows: [rows[0], ...rows.slice(2)],
      after: lines.slice(end).join("\n") };
  }

  function add(parent, tag, text = "", className = "") {
    const node = parent.ownerDocument.createElement(tag);
    node.className = className;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, label, click) {
    const node = add(parent, "button", label);
    node.type = "button";
    node.onclick = click;
    return node;
  }

  function table(parent, label, rows) {
    const node = add(parent, "table");
    node.setAttribute("aria-label", label);
    const head = add(node, "thead");
    const body = add(node, "tbody");
    rows.forEach((cells, i) => {
      const row = add(i ? body : head, "tr");
      cells.forEach((text, column) => {
        if (i && column) add(row, "td", text);
        else add(row, "th", text).scope = i ? "row" : "col";
      });
    });
  }

  function userGuide(parent) {
    const bar = add(parent, "div", "", "help-line");
    bar.setAttribute("role", "tablist");
    bar.setAttribute("aria-label", "User Guide");
    const panels = chapters.map(([name, text], i) => {
      const tab = button(bar, name, () => select(i));
      tab.id = "help-tab-" + i;
      tab.setAttribute("role", "tab");
      const pane = add(parent, "section", text);
      pane.id = "help-chapter-" + i;
      pane.tabIndex = 0;
      pane.setAttribute("role", "tabpanel");
      pane.setAttribute("aria-labelledby", tab.id);
      tab.setAttribute("aria-controls", pane.id);
      tab.onkeydown = event => {
        if (event.altKey || event.metaKey || event.ctrlKey) return;
        const count = chapters.length;
        const keys = { ArrowRight: (i + 1) % count, ArrowLeft: (i + count - 1) % count,
          Home: 0, End: count - 1 };
        if (!Object.hasOwn(keys, event.key)) return;
        event.preventDefault();
        select(keys[event.key]);
        panels[keys[event.key]].tab.focus();
      };
      return { tab, pane };
    });
    function select(index) {
      panels.forEach(({ tab, pane }, i) => {
        pane.hidden = index !== i;
        tab.tabIndex = pane.hidden ? -1 : 0;
        tab.setAttribute("aria-selected", String(!pane.hidden));
      });
    }
    select(0);
  }

  function launch(parent, host) {
    const current = { browser: "Browser", webview: "Desktop · system webview", qtwebengine: "Desktop · QtWebEngine" };
    add(parent, "p", "Current window · " + current[host]);
    const label = add(parent, "label", "Preview a launch mode", "help-line");
    const picker = add(label, "select");
    for (const [key, [name]] of Object.entries(modes)) add(picker, "option", name).value = key;
    picker.value = host === "browser" ? "web" : "desktop";
    const example = add(parent, "code");
    const summary = add(parent, "p");
    summary.setAttribute("aria-live", "polite");
    picker.onchange = () => {
      const [, flag, text] = modes[picker.value];
      example.textContent = "cyber-controller " + flag;
      summary.textContent = text;
    };
    picker.onchange();
    add(parent, "p", "Preview only. This leaves your session and startup choices unchanged.", "ws-secondary");
  }

  const local = { mode: "same-origin", credentials: "same-origin", redirect: "error", cache: "no-store" };
  const project = "https://github.com/LxveAce/cyber-controller";
  const type = response => response.headers.get("Content-Type")?.split(";")[0].trim();

  async function readDocument(parent, status, key, context, signal) {
    const kind = key === "parity" ? "recon" : key;
    status.textContent = "Loading…";
    try {
      const response = await context.fetch("/api/help/" + kind, { ...local, method: "GET", signal });
      if (signal.aborted) return;
      if ([401, 403].includes(response.status)) {
        status.textContent = "Access denied. Sign in and reopen this guide.";
        return;
      }
      if (!response.ok || type(response) !== "text/plain") throw Error();
      const text = await response.text();
      if (signal.aborted) return;
      if (!text.trim()) throw Error();
      if (key === "parity") {
        const data = comparison(text);
        if (!data) throw Error();
        add(parent, "p", data.before);
        table(parent, "Recon parity table", data.rows);
        add(parent, "p", data.after);
      } else {
        const reader = add(parent, "div", text, "help-text");
        reader.tabIndex = 0;
        reader.setAttribute("role", "region");
        reader.setAttribute("aria-labelledby", "help-title");
      }
      status.textContent = "";
    } catch {
      if (!signal.aborted) status.textContent = "This document is unavailable. Reopen it to try again.";
    }
  }

  async function about(parent, context, signal) {
    const version = add(parent, "p", "Version unknown");
    add(parent, "p", "Cyber Controller brings device management, firmware updates and field surveys into one workspace. LxveAce built it for LxveLabs under the MIT License.");
    add(parent, "h4", "Project links (online)");
    const links = add(parent, "div", "", "help-line");
    for (const [name, path] of [["GitHub", ""], ["Releases", "/releases"], ["Report a bug", "/issues"]]) {
      const link = add(links, "a", name);
      link.href = project + path;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
    }
    try {
      const response = await context.fetch("/api/version", { ...local, method: "GET", signal });
      if (!response.ok || type(response) !== "application/json") return;
      const data = await response.json();
      if (!signal.aborted && typeof data.version === "string" && data.version.trim()) {
        version.textContent = "Cyber Controller v" + data.version;
      }
    } catch {
      version.textContent = "Version unavailable. Reopen About to try again.";
    }
  }

  function render(host, context) {
    const { registry, documentId, revision } = context;
    const access = { ...context, context: context.context || "document", capabilities: context.capabilities || {} };
    const page = add(host, "section", "", "ws-help");
    page.setAttribute("aria-label", "Help");
    page.dataset.workspace = "";
    page.dataset.theme = context.theme || host.closest("[data-theme]")?.dataset.theme || "dark";
    page.dataset.density = context.density || host.closest("[data-density]")?.dataset.density || "default";
    const nav = add(page, "nav");
    nav.setAttribute("aria-label", "Help topics");
    const article = add(page, "article");
    article.setAttribute("aria-labelledby", "help-title");
    const header = add(article, "div", "", "help-line help-heading");
    const title = add(header, "h2");
    title.id = "help-title";
    title.tabIndex = -1;
    const close = button(header, "Close", () => {
      const previous = selected;
      clear();
      previous.focus();
      home();
    });
    const status = add(article, "p", "", "ws-status ws-secondary");
    status.setAttribute("role", "status");
    const content = add(article, "div", "", "help-content");
    let selected;
    let life;

    function action(key) {
      const id = "help." + key;
      const item = registry.commands.find(command => command.id === id);
      return {
        label: item?.label || id,
        reason: registry.reason(id, access),
        resolve(request = {}) {
          const command = registry.resolve({ id, documentId, revision,
            registryRevision: registry.revision, request }, access);
          if (command.page !== "help" || command.handler !== (key === "guide" ? "help.open" : id) ||
              command.dangerClass.join() !== "READ") {
            throw Error("Wrong Help command.");
          }
          return command;
        }
      };
    }

    function clear() {
      life?.abort();
      selected?.removeAttribute("aria-current");
      selected = null;
      content.replaceChildren();
      status.textContent = "";
    }

    function home() {
      close.hidden = true;
      title.textContent = "Help";
      status.textContent = "Choose a topic to read offline. Project links require an internet connection.";
    }

    function open(key, node, item, focus = true) {
      item.resolve();
      clear();
      life = new AbortController();
      const { signal } = life;
      selected = node;
      node.setAttribute("aria-current", "page");
      title.textContent = key === "user" ? "Cyber Controller User Guide" : node.textContent;
      close.hidden = false;
      if (focus) title.focus();
      switch (key) {
        case "user": return userGuide(content);
        case "launch": return launch(content, context.host);
        case "layout":
          add(content, "p", "Every page uses the same frame. Only the document area changes.", "ws-secondary");
          return table(content, "Workspace regions", [["Region", "Where", "What it holds"], ...regions]);
        case "shortcuts":
          add(content, "p", "Shortcuts depend on the active page and focus. Your host may reserve some keys.", "ws-secondary");
          return table(content, "Keyboard shortcuts", [["Where", "Keys", "Action"], ...shortcuts]);
        case "about": return about(content, context, signal);
        case "credits":
          add(content, "p", "Cyber Controller by LxveAce for LxveLabs · MIT License.");
          add(content, "h3", "Workspace");
          add(content, "p", "Pallets maintains Flask and Jinja. The Socket.IO contributors provide the live update client. The desktop hosts use pywebview or QtWebEngine.");
          add(content, "h3", "Third-party projects");
          add(content, "p", "Firmware, tools and libraries retain their own licences. Their authors do not sponsor or endorse Cyber Controller. See CREDITS.md for acknowledgments and licence details.");
          return;
        default: return readDocument(content, status, key, context, signal);
      }
    }

    home();
    for (const [group, keys] of Object.entries(groups)) {
      add(nav, "h3", group.toUpperCase(), "ws-caption");
      for (const key of keys) {
        const item = action(key);
        const node = button(nav, key === "guide" ? "Workspace guide" : item.label, () => open(key, node, item));
        if (item.reason) {
          node.disabled = true;
          const reason = add(nav, "p", item.reason, "ws-status ws-warning");
          node.setAttribute("aria-describedby", reason.id = "help-reason-" + key);
        } else if (key === "guide") open(key, node, item, false);
      }
    }
    article.onkeydown = event => {
      if (event.key === "Escape" && selected &&
          !event.target.closest("select, textarea")) {
        event.preventDefault();
        close.click();
      }
    };
    return () => { clear(); page.remove(); };
  }

  function mount(host, context) {
    let destroy = render(host, context);
    const doc = host.ownerDocument;
    const win = doc.defaultView;
    // Consume the in-page address before the tab router restores the document.
    const fromDock = win.location.hash === "#report-history";
    if (fromDock) win.history.replaceState(win.history.state, "", win.location.pathname + win.location.search);
    const focusHistory = () => {
      const scope = doc.querySelector('[data-family="terminal.exclude"] input');
      scope?.focus();
      scope?.scrollIntoView({block: "center"});
    };
    const history = () => { if (win.location.hash === "#report-history") focusHistory(); };
    // The shell mounts the described form after the reference topics.
    const mounted = new MutationObserver(() => {
      const first = doc.querySelector('[data-family="help.report"] [value="none"]');
      if (!first) return;
      mounted.disconnect();
      const note = doc.querySelector('[data-family="help.report"] [data-field="note"]');
      note.spellcheck = false;
      note.autocomplete = "off";
      first.checked = true;
      first.dispatchEvent(new Event("change", {bubbles: true}));
      if (fromDock) focusHistory();
    });
    mounted.observe(host.parentElement, {childList: true, subtree: true});
    doc.defaultView.addEventListener("hashchange", history);
    return {
      beside: true,
      update(next) {
        if (!destroy || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return false;
        doc.querySelector('[data-family="help.report"] [data-field="note"]')?.dispatchEvent(new Event("input", {bubbles: true}));
        destroy();
        context = { ...context, ...next };
        destroy = render(host, context);
        return true;
      },
      destroy() {
        mounted.disconnect();
        doc.defaultView.removeEventListener("hashchange", history);
        destroy?.();
        destroy = null;
      }
    };
  }

  return Object.freeze({ version: 1, createRegistry, comparison, mount });
});
