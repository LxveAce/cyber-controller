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
    "Support": ["support", "credits", "about"]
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
      "open", "report", "save", "copy", "issue"].map(key => "help." + key);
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
  const issue = project + "/issues/new";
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

  function support(parent, status, context, signal, action) {
    const doc = parent.ownerDocument;
    const preview = action("report");
    if (preview.reason || !context.csrf) {
      status.textContent = preview.reason || "Sign in again to prepare a report.";
      return;
    }
    const label = add(parent, "label", "Describe what went wrong. What did you do, what did you expect and what happened?");
    const note = add(parent, "textarea");
    label.htmlFor = note.id = "help-note";
    note.rows = 4;
    note.placeholder = "Leave out private details.";
    const make = button(parent, preview.label, prepare);
    add(parent, "h4", "Included diagnostics");
    add(parent, "p", "The local app redacts the report and excludes logs. Check the full text for private details before sharing. GitHub issues are public.", "ws-secondary");
    const output = add(parent, "div", "", "help-text ws-data");
    output.tabIndex = 0;
    output.setAttribute("role", "region");
    output.setAttribute("aria-label", "Included diagnostics");
    output.hidden = true;
    const check = add(parent, "label", "", "help-line");
    const reviewed = add(check, "input");
    reviewed.type = "checkbox";
    add(check, "span", "I reviewed this report for private information.");
    const bar = add(parent, "div", "", "help-line");
    let report;
    let ticket = 0;
    let dialog;
    const operations = ["save", "copy", "issue"].map(key => {
      const item = action(key);
      const control = button(bar, item.label, () => {
        if (signal.aborted || control.disabled || !report || !reviewed.checked) return;
        const request = key === "issue" ? {} : { id: report.id };
        item.resolve(request);
        if (key === "copy") deliver(key);
        else confirm(key, item, request, control);
      });
      if (item.reason) control.title = item.reason;
      return { control, reason: item.reason };
    });
    if (operations.some(item => item.reason)) {
      add(parent, "p", "Unavailable actions · " + operations.filter(item => item.reason)
        .map(item => item.control.textContent + " (" + item.reason + ")").join(", "), "ws-secondary");
    }

    function lock(busy) {
      make.disabled = busy;
      reviewed.disabled = busy || !report;
      for (const { control, reason } of operations) {
        control.disabled = Boolean(reason || reviewed.disabled || !reviewed.checked);
      }
    }
    function dismiss() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }
    function reset() {
      ++ticket;
      dismiss();
      report = null;
      output.textContent = "";
      output.hidden = true;
      reviewed.checked = false;
      lock(false);
      status.textContent = "Preview the report before saving or copying it.";
    }
    reset();
    note.oninput = reset;
    reviewed.onchange = () => lock(false);
    signal.addEventListener("abort", () => { ++ticket; dismiss(); }, { once: true });
    // The frame consumes the stop shortcut during document capture.
    doc.defaultView.addEventListener("keydown", event => {
      if (event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey && event.key === "F12") dismiss();
    }, { signal, capture: true });

    async function prepare() {
      if (signal.aborted) return;
      reset();
      const request = { logs: "none", note: note.value };
      if (Array.from(request.note).length > 4000) {
        status.textContent = "Shorten the description to 4,000 characters.";
        return;
      }
      preview.resolve(request);
      const current = ticket;
      lock(true);
      status.textContent = "Preparing report…";
      try {
        const response = await context.fetch("/api/diagnostics", {
          ...local, method: "POST", signal, body: JSON.stringify(request),
          headers: { "Content-Type": "application/json", "X-CSRF-Token": context.csrf }
        });
        if (current !== ticket) return;
        if (!response.ok) {
          status.textContent = ({ 401: "Sign in again to use diagnostics.",
            403: "Access denied. Use local-only mode on this computer.",
            429: "Too many requests. Try again later." })[response.status] || "Diagnostics unavailable. Try again.";
          return;
        }
        if (type(response) !== "application/json") throw Error();
        const data = await response.json();
        if (current !== ticket) return;
        if (data.logs !== "none" || typeof data.id !== "string" || !/^[a-f0-9]{32}$/.test(data.id) ||
            typeof data.text !== "string" || !data.text.trim()) throw Error();
        report = { id: data.id, text: data.text };
        output.textContent = report.text;
        output.hidden = false;
        status.textContent = "Review the report below. Nothing has been sent to GitHub.";
      } catch {
        if (current === ticket) status.textContent = "Could not verify the report. Try again.";
      } finally {
        if (current === ticket) lock(false);
      }
    }

    function confirm(key, item, request, opener) {
      const panel = dialog = add(parent, "dialog");
      const saving = key === "save";
      const title = saving ? "Save bug report" : "Open GitHub Issue";
      panel.setAttribute("aria-label", title);
      const top = add(panel, "div", "", "help-line");
      button(top, "STOP ALL", () => {
        dismiss();
        context.stopAll();
      }).className = "emergency";
      add(top, "h3", title);
      add(panel, "p", saving ? "WRITES · Save the reviewed report as cyber-controller-bugreport.txt." :
        "SHARES · Contact GitHub to open a blank public issue form. No report text is included.");
      if (saving) add(panel, "div", report.text, "help-text ws-data");
      else add(panel, "p", issue);
      add(panel, "p", "Document revision " + context.revision, "ws-secondary");
      const row = add(panel, "div", "", "help-line");
      const cancel = button(row, "Cancel", () => { dismiss(); opener.focus(); });
      cancel.autofocus = true;
      panel.oncancel = event => { event.preventDefault(); cancel.click(); };
      button(row, item.label, () => {
        if (dialog !== panel || !panel.open || !reviewed.checked) return;
        item.resolve(request);
        dismiss();
        deliver(key);
      });
      panel.showModal();
      cancel.focus();
    }

    async function save(snapshot, current) {
      const response = await context.fetch("/api/diagnostics/" + snapshot.id, { ...local, method: "GET", signal });
      if (current !== ticket) return;
      if (response.status === 404) {
        reset();
        status.textContent = "This report expired. Preview a new report.";
        return;
      }
      if (!response.ok || type(response) !== "text/plain") throw Error();
      const bytes = new Uint8Array(await response.arrayBuffer());
      if (current !== ticket) return;
      const expected = new TextEncoder().encode(snapshot.text);
      if (bytes.length !== expected.length || bytes.some((byte, i) => byte !== expected[i])) {
        return "Save failed. The download did not match the preview.";
      }
      const filename = "cyber-controller-bugreport.txt";
      if (context.save) {
        const saved = await context.save(filename, snapshot.text);
        return saved ? "Saved." : "Save cancelled.";
      }
      const link = doc.createElement("a");
      link.download = filename;
      link.href = URL.createObjectURL(new Blob([bytes], { type: "text/plain;charset=utf-8" }));
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      return "Download requested. Check your downloads for the report.";
    }

    async function deliver(key) {
      const current = ticket;
      lock(true);
      status.textContent = { save: "Checking download…", copy: "Copying…", issue: "Opening GitHub…" }[key];
      let result;
      try {
        if (key === "save") result = await save(report, current);
        if (key === "copy") {
          if (context.copy) await context.copy(report.text);
          else await doc.defaultView.navigator.clipboard.writeText(report.text);
          result = "Copied to the clipboard.";
        }
        if (key === "issue") {
          if (context.openExternal) {
            if (!await context.openExternal(issue)) throw Error();
          } else {
            doc.defaultView.open(issue, "_blank", "noopener,noreferrer");
          }
          result = "Requested a blank issue form. No report was sent.";
        }
      } catch {
        result = { save: "Save failed. Check the destination and try again.",
          copy: "Clipboard unavailable. Select the report and copy it manually.",
          issue: "Could not open browser. Visit the project links in About." }[key];
      }
      if (current !== ticket) return;
      status.textContent = result;
      lock(false);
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
      const label = item?.confirmation === "required" ? item.menuPath.at(-1) : item?.label;
      return {
        label: label || id,
        reason: registry.reason(id, access),
        resolve(request = {}) {
          const command = registry.resolve({ id, documentId, revision,
            registryRevision: registry.revision, request }, access);
          const risk = { save: "WRITES", issue: "SHARES" }[key] || "READ";
          if (command.page !== "help" || command.handler !== (key === "guide" ? "help.open" : id) ||
              command.dangerClass.join() !== risk) {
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
        case "support": return support(content, status, context, signal, action);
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
      if (event.key === "Escape" && selected && !article.querySelector("dialog[open]") &&
          !event.target.closest("select, textarea")) {
        event.preventDefault();
        close.click();
      }
    };
    return () => { clear(); page.remove(); };
  }

  function mount(host, context) {
    let destroy = render(host, context);
    return {
      update(next) {
        if (!destroy || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return false;
        destroy();
        context = { ...context, ...next };
        destroy = render(host, context);
        return true;
      },
      destroy() {
        destroy?.();
        destroy = null;
      }
    };
  }

  return Object.freeze({ version: 1, createRegistry, comparison, mount });
});
