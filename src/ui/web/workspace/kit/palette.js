(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("./tokens.js"), require("./tickets.js"));
  } else root.CCWorkspacePalette = factory(root.CCWorkspaceTokens, root.CCTickets);
})(globalThis, function (tokens, tickets) {
  "use strict";

  function visible(command, current) {
    return command.roles.includes(current.role) && command.hosts.includes(current.host);
  }

  function reason(id, current) {
    return current.registry.reason(id, current) || current.inputHint?.(id) || null;
  }

  function lookup(current, query, destinations = []) {
    const { registry, router } = current;
    const text = query.trim().toLowerCase().replace(/\s+/g, " ");
    const words = text.split(" ");
    let page;
    if (/^[#/]/.test(text)) {
      if (!router || !/^[#/][\w-]+$/.test(text)) return [];
      try {
        const route = router.resolve(text.startsWith("#") ? "/" + text : text);
        if (!route.slug || route.notice || route.dock || route.refs.pane || route.subtab) return [];
        page = route.slug;
      } catch {
        return [];
      }
    }
    const matches = [];
    for (const command of registry.commands) {
      if (command.id === "palette" || !visible(command, current)) continue;
      const names = [command.label, command.id, ...command.menuPath, command.shortcut || ""]
        .map(name => name.toLowerCase());
      if (command.menuPath[0] === "Go") names.push(command.page.toLowerCase());
      if (page) {
        if (command.menuPath[0] !== "Go" || command.page !== page || command.dangerClass[0] !== "READ") continue;
      } else if (!words.every(word => names.some(name => name.includes(word)))) continue;
      matches.push({
        command, reason: reason(command.id, current),
        risk: [...command.dangerClass, ...command.qualifiers].join(" · "),
        exact: !!text && names.includes(text)
      });
    }
    // Legacy aliases keep their command-only resolution. Page names open the rail destination.
    if (!page) for (const destination of destinations) {
      const {label, stage, slug} = destination;
      const names = [label, slug, stage + " " + label].map(name => name.toLowerCase());
      if (!words.every(word => names.some(name => name.includes(word)))) continue;
      matches.push({destination, risk: "Page", exact: !!text && names.includes(text)});
    }
    const rank = match => match.exact ? (match.destination ? 2 : 1) : 0;
    return matches.sort((a, b) => rank(b) - rank(a));
  }

  function mount(root, context, destinations = []) {
    const doc = root.ownerDocument;
    let current = context;
    let opener;
    let matches = [];
    let selected = -1;
    const prefix = "palette-" + doc.querySelectorAll(".ws-palette").length + "-";

    function add(parent, tag, text, style) {
      const node = doc.createElement(tag);
      if (tag === "button") node.type = "button";
      if (style) node.className = style;
      if (text) node.textContent = text;
      parent.append(node);
      return node;
    }

    const trigger = add(root, "button", "", "palette-trigger");
    trigger.setAttribute("aria-haspopup", "dialog");
    const dialog = add(root, "dialog", "", "ws-palette");
    const header = add(dialog, "div", "", "palette-line");
    const title = add(header, "h2");
    title.id = prefix + "title";
    dialog.setAttribute("aria-labelledby", title.id);
    const stop = add(header, "button", "", "ws-danger");
    const input = add(dialog, "input");
    input.placeholder = "Find a page or command";
    input.autofocus = true;
    input.autocomplete = "off";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-label", input.placeholder);
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-expanded", "true");
    const hint = add(dialog, "div", "↑ ↓ Select  ·  Enter Choose  ·  Esc Cancel", "ws-status ws-secondary");
    hint.id = prefix + "hint";
    input.setAttribute("aria-describedby", hint.id);
    const list = add(dialog, "div", "", "palette-list");
    list.id = prefix + "list";
    list.setAttribute("role", "listbox");
    list.setAttribute("aria-label", "Matching pages and commands");
    input.setAttribute("aria-controls", list.id);
    const footer = add(dialog, "div", "", "palette-line");
    const status = add(footer, "span", "", "ws-status");
    status.setAttribute("role", "status");
    const cancel = add(footer, "button", "Cancel");
    const accept = add(footer, "button", "Open");

    function sync() {
      const commands = current.registry.commands.filter(item => visible(item, current));
      opener = commands.find(item => item.id === "palette" && item.handler === "palette.open" &&
        item.dangerClass[0] === "READ");
      trigger.hidden = !opener;
      trigger.removeAttribute("aria-keyshortcuts");
      if (!opener) return;
      title.textContent = opener.label;
      trigger.textContent = [opener.label, opener.shortcut].filter(Boolean).join(" · ");
      if (opener.shortcut) trigger.setAttribute("aria-keyshortcuts", opener.shortcut.replace("Ctrl+", "Control+"));
      trigger.title = current.registry.reason(opener.id, current) || "";
      trigger.disabled = !!trigger.title;
      const emergency = commands.find(item => item.shortcut === "Ctrl+Shift+F12");
      stop.hidden = !emergency;
      if (emergency) {
        stop.textContent = emergency.label;
        stop.prepend(tokens.symbol("stop-all", { document: doc }));
        stop.onclick = () => invoke(emergency);
      }
    }

    function resolve(command) {
      const { registry, documentId, revision, requests = {} } = current;
      const request = Object.hasOwn(requests, command.id) ? requests[command.id] : {};
      const event = { id: command.id, documentId, revision, registryRevision: registry.revision,
        request: structuredClone(request) };
      registry.resolve(event, current);
      return event;
    }

    function invoke(command) {
      if (!dialog.open) return;
      let event;
      try {
        event = resolve(command);
      } catch {
        status.textContent = reason(command.id, current) ||
          "Command unavailable. Check the selection and reopen the palette.";
        return;
      }
      dialog.close();
      context.emit("invoke", event);
    }

    function select(index) {
      list.children[selected]?.setAttribute("aria-selected", "false");
      selected = index;
      const match = matches[index];
      accept.disabled = !match || !!match.reason;
      accept.textContent = "Open";
      if (match?.command?.confirmation === "required") {
        accept.textContent = (tickets.asks(match.command, current.capabilities) ? "Review · " : "Send · ") + match.risk;
      }
      if (match?.risk === "STOP") accept.textContent = match.command.label;
      if (!match) {
        input.removeAttribute("aria-activedescendant");
        status.textContent = input.value ? "No matches. Try another name." : "No commands available.";
        return;
      }
      const option = list.children[index];
      option.setAttribute("aria-selected", "true");
      input.setAttribute("aria-activedescendant", option.id);
      option.scrollIntoView({ block: "nearest" });
      status.textContent = (index + 1) + " of " + matches.length + (match.reason ? " · " + match.reason : "");
    }

    function filter() {
      matches = lookup(current, input.value, destinations);
      list.replaceChildren();
      matches.forEach(({ command, destination, reason, risk }, index) => {
        const option = add(list, "div", "", "palette-option");
        option.id = prefix + index;
        option.setAttribute("role", "option");
        option.setAttribute("aria-selected", "false");
        option.setAttribute("aria-disabled", String(!!reason));
        const name = add(option, "div");
        const label = (destination || command).label;
        add(name, "div", label, "palette-name");
        const path = destination ? [destination.stage] : command.menuPath;
        const parts = !destination && path.at(-1) === label ? path.slice(0, -1) : path;
        add(name, "div", parts.join(" › "), "ws-status ws-secondary");
        if (command?.shortcut) add(option, "kbd", command.shortcut, "ws-data ws-secondary");
        add(option, "span", risk, command?.confirmation === "required" ? "ws-danger" : "ws-secondary");
        if (reason) add(option, "div", reason, "palette-reason ws-warning");
        option.onclick = () => {
          input.focus();
          select(index);
        };
      });
      select(matches.length ? 0 : -1);
    }

    function open() {
      if (!opener || trigger.disabled || !trigger.isConnected) return;
      resolve(opener);
      if (!dialog.open) {
        input.value = "";
        dialog.showModal();
        filter();
      }
      input.focus();
      input.select();
    }

    function shortcut(event) {
      if (!opener?.shortcut || trigger.disabled || event.defaultPrevented || event.isComposing ||
          event.altKey || event.metaKey || event.shiftKey || !event.ctrlKey ||
          "Ctrl+" + event.key.toUpperCase() !== opener.shortcut) return;
      if (!dialog.open && (event.target.isContentEditable ||
          event.target.closest?.("input, textarea, select, [role=textbox], [data-terminal], dialog"))) return;
      event.preventDefault();
      if (!event.repeat) open();
    }

    trigger.onclick = open;
    input.oninput = filter;
    input.onkeydown = event => {
      if (event.isComposing || event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
      if (event.key === "Enter") {
        event.preventDefault();
        if (!event.repeat) accept.click();
      } else if (matches.length && ["ArrowUp", "ArrowDown"].includes(event.key)) {
        event.preventDefault();
        const step = event.key === "ArrowUp" ? -1 : 1;
        select((selected + step + matches.length) % matches.length);
      }
    };
    dialog.onkeydown = event => {
      if (!stop.hidden && event.ctrlKey && event.shiftKey && event.key === "F12" &&
          !event.altKey && !event.metaKey && !event.defaultPrevented) {
        event.preventDefault();
        if (!event.repeat) stop.click();
        return;
      }
      if (event.key !== "Tab") return;
      const first = stop.hidden ? input : stop;
      const last = accept.disabled ? cancel : accept;
      if (event.shiftKey ? event.target === first : event.target === last) {
        event.preventDefault();
        (event.shiftKey ? last : first).focus();
      }
    };
    accept.onclick = () => {
      const {command, destination} = matches[selected];
      if (command) return invoke(command);
      dialog.close();
      destination.open();
    };
    cancel.onclick = () => dialog.close();
    dialog.onclose = () => {
      if (dialog.open) return;
      matches = [];
      list.replaceChildren();
    };
    sync();
    doc.addEventListener("keydown", shortcut);
    return {
      open,
      update(snapshot) {
        if (snapshot.documentId !== current.documentId || !Number.isSafeInteger(snapshot.revision) ||
            snapshot.revision <= current.revision) return;
        if (dialog.open) dialog.close();
        current = { ...current, requests: {}, ...snapshot };
        sync();
      },
      destroy() {
        doc.removeEventListener("keydown", shortcut);
        if (dialog.open) dialog.close();
        dialog.remove();
        trigger.remove();
      }
    };
  }

  return Object.freeze({ version: 1, lookup, mount });
});
