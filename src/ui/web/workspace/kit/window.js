(function (global) {
  "use strict";

  const shortcuts = {
    "window.quit": "Ctrl+Q",
    "window.larger": "Ctrl+=",
    "window.smaller": "Ctrl+-",
    "palette": "Ctrl+Shift+P",
    "detach": "Ctrl+Shift+D",
  };

  function decision(value) {
    if (!value || !["requested", "waiting", "may_close"].every(k => typeof value[k] === "boolean") ||
        typeof value.error !== "string" || !Array.isArray(value.work)) {
      throw new TypeError("Invalid close status");
    }
    const work = value.work.map(item => {
      const { kind, target, phase, consequence, stoppable, relation = "on", job = "" } = item;
      if (![kind, target, phase, consequence, relation, job].every(v => typeof v === "string") ||
          typeof stoppable !== "boolean") throw new TypeError("Invalid work record");
      return Object.freeze({ kind, target, phase, consequence, stoppable, relation, job });
    });
    return Object.freeze({ requested: value.requested, waiting: value.waiting,
      may_close: value.may_close, error: value.error, work: Object.freeze(work) });
  }

  function workText(item, review) {
    let text = item.consequence;
    if (!review || item.phase === "stopped") return text;
    if (item.kind === "OS image") {
      if (["writing", "read-back"].includes(item.phase)) {
        text += " This raw write has no stop in the app. It may continue in the background until it ends or the 15-minute close ceiling is reached.";
      }
      return text;
    }
    if (!["erase", "qFlipper backup"].includes(item.kind) && ["writing", "unknown"].includes(item.phase)) {
      text += " The board may not start until it is flashed again, and it can be flashed again.";
    }
    return text + " The app will ask it to stop. If its tool cannot stop, it may continue in the background until it ends or the 15-minute close ceiling is reached.";
  }

  function changed(previous, next) {
    if (next.error && next.error !== previous.error) return true;
    // Only a job that has a port has an ID. Match each row at most once, independent of display order.
    const key = row => JSON.stringify([row.job, row.kind, row.relation, row.target, row.phase, row.consequence]);
    const remaining = previous.work.map(key);
    return next.work.some(row => {
      const index = remaining.indexOf(key(row));
      if (index < 0) return true;
      remaining.splice(index, 1);
      return false;
    });
  }

  const running = answer => answer.work.some(item => item.phase !== "stopped");
  const canEnd = answer => running(answer) || !!answer.error;
  const changedWarning = "Work changed. Check status before ending it.";

  function desktop(host) {
    return host === "webview" || host === "qtwebengine";
  }

  async function postClose(context, action, event, reviewed) {
    const url = "/api/desktop-close/" + action;
    const body = action === "end-now" ? { confirm: "end-this-work", work: reviewed } : {};
    if (context.post) return decision(await context.post(url, body, event));
    const response = await context.fetch(url, {
      method: "POST", credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": context.csrf() },
      body: JSON.stringify(body),
    });
    if (!response.ok) throw new Error("Desktop close unavailable");
    return decision(await response.json());
  }

  const sizes = Object.freeze(["normal", "large", "largest"]);
  const steps = new Map([["window.larger", 1], ["window.smaller", -1]]);

  function display(doc, storage) {
    const shell = doc.body;
    const status = () => doc.querySelector("[data-display-status]") || doc.getElementById("command-announcement");
    const store = () => storage || doc.defaultView.localStorage;
    const read = () => JSON.parse(store().getItem("cc.display") || "{}");
    function show(choice) {
      const size = sizes.includes(choice?.size) ? choice.size : sizes[0];
      if (size === sizes[0]) delete shell.dataset.textSize;
      else shell.dataset.textSize = size;
      const selector = doc.querySelector("[data-text-choice]");
      if (selector) selector.value = size;
    }
    function load() {
      try {
        const choice = read();
        show(choice);
        return choice;
      } catch {
        status().textContent = "Could not read browser display choices.";
      }
    }
    function save(change) {
      let next;
      try {
        next = {...read(), ...change};
        store().setItem("cc.display", JSON.stringify(next));
      } catch {
        show({size: shell.dataset.textSize});
        status().textContent = change.size ? "Text size was not saved." : "Display settings were not saved.";
        return false;
      }
      show(next);
      status().textContent = "Display settings saved in this browser.";
      return true;
    }
    function step(id) {
      return sizes[Math.max(0, sizes.indexOf(shell.dataset.textSize)) + steps.get(id)];
    }
    function reason(id) {
      if (steps.has(id) && !step(id)) {
        return steps.get(id) > 0 ? "Text is at its largest." : "Text is at its smallest.";
      }
    }
    function move(id) {
      const size = step(id);
      if (size) return save({size});
    }
    return {load, save, reason, move};
  }

  function textChoice(select, context, status) {
    const doc = select.ownerDocument;
    const choices = display(doc, context.storage);
    select.dataset.textChoice = "";
    status.dataset.displayStatus = "";
    for (const value of sizes) {
      const option = doc.createElement("option");
      option.value = value;
      option.textContent = value[0].toUpperCase() + value.slice(1);
      select.append(option);
    }
    select.onchange = () => choices.save({size: select.value});
    return choices;
  }

  // The live shell mounts the menu and palette independently of the desktop close dialog.
  function withTextSize(component, keys) {
    return Object.freeze({...component, mount(root, initial, ...args) {
      const doc = root.ownerDocument;
      const choices = display(doc, initial.storage);
      let current = initial;
      function adapt(snapshot) {
        const registry = snapshot.registry;
        // End is a choice in the close question, never a separate menu or palette action.
        const commands = registry?.commands.filter(item => item.id !== "window.end" &&
          (item.id !== "window.quit" || desktop(snapshot.host) || snapshot.capabilities?.canQuitFallback));
        return {...snapshot,
          registry: registry && {...registry, commands},
          inputHint: id => choices.reason(id) || snapshot.inputHint?.(id),
          emit(name, event, ...rest) {
            if (name === "invoke" && steps.has(event.id)) return choices.move(event.id);
            return snapshot.emit(name, event, ...rest);
          }
        };
      }
      function keydown(event) {
        if (current.host !== "webview" || doc.querySelector("dialog[open]")) return;
        const id = shortcut(event, current.host);
        if (!steps.has(id) || !current.registry || current.registry.reason(id, current)) return;
        event.preventDefault();
        if (!event.repeat) choices.move(id);
      }
      const view = component.mount(root, adapt(initial), ...args);
      if (keys) {
        choices.load();
        doc.addEventListener("keydown", keydown);
      }
      return {...view, update(next) {
        const result = view.update(adapt(next));
        if (result !== false) current = next;
        return result;
      }, destroy() {
        if (keys) doc.removeEventListener("keydown", keydown);
        view.destroy();
      }};
    }});
  }

  function shortcut(event, host, bindings = shortcuts) {
    if (!desktop(host) || event.defaultPrevented || event.isComposing || event.metaKey || event.altKey ||
        event.key === "F12" || event.target.isContentEditable ||
        !event.ctrlKey || event.target.closest(
          'input,textarea,select,[contenteditable]:not([contenteditable=false]),[role=textbox],[data-terminal],#terminal'
        )) return;
    if (host === "webview" && event.key === "+" && bindings["window.larger"] === "Ctrl+=") return "window.larger";
    const key = "Ctrl+" + (event.shiftKey ? "Shift+" : "") + event.key.toUpperCase();
    return Object.keys(shortcuts).find(id => bindings[id] === key && (host === "webview" || !steps.has(id)));
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const win = doc.defaultView;
    const listeners = new AbortController();
    const { signal } = listeners;
    const closeOnly = context.closeOnly;
    const choices = display(doc, context.storage);
    if (!closeOnly) choices.load();
    const menus = doc.querySelector("#menus");
    const popup = doc.querySelector("#popup");
    const originalTitle = doc.title;
    let current = context;
    let answer, review, opener, notice, pending, timer, generation = 0;
    let warning = "";
    let bindings = { ...shortcuts, ...context.windowKeys };

    function element(tag, text, className) {
      const node = doc.createElement(tag);
      if (text) node.textContent = text;
      if (className) node.className = className;
      return node;
    }

    function button(label, action, danger = false) {
      const node = element("button", label, danger ? "ws-danger" : "");
      node.type = "button";
      node.addEventListener("click", action);
      return node;
    }

    const status = element("div", "", "ws-window-status ws-status");
    status.setAttribute("role", "status");
    const summary = element("div", "", "ws-window-summary ws-status");
    const dialog = element("dialog", "", "ws-window");
    const title = element("h2");
    title.id = "window-title";
    dialog.setAttribute("aria-labelledby", title.id);
    const bar = element("div", "", "ws-window-bar");
    const stop = button("STOP ALL", () => {
      cancelReview();
      doc.querySelector("#stop-all").click();
    }, true);
    stop.setAttribute("aria-keyshortcuts", "Control+Shift+F12");
    stop.prepend(win.CCWorkspaceTokens.symbol("stop-all"));
    bar.append(title, stop);
    const content = element("div", "", "ws-window-content");
    content.tabIndex = 0;
    content.setAttribute("role", "region");
    content.setAttribute("aria-labelledby", title.id);
    const feedback = element("p", "", "ws-warning");
    feedback.setAttribute("role", "status");
    const actions = element("div", "", "ws-window-actions");
    dialog.append(bar, content, feedback, actions);
    if (closeOnly) {
      root.append(status);
      doc.body.append(dialog);
    } else root.append(summary, status, dialog);

    function allowed() {
      return desktop(current.host) || current.host === "browser" && current.capabilities?.canQuitFallback === true;
    }

    function schedule() {
      win.clearTimeout(timer);
      if (closeOnly && !signal.aborted && allowed() && !answer?.may_close) {
        timer = win.setTimeout(refresh, 500);
      }
    }

    function command(id) {
      return current.registry.commands.find(item => item.id === id);
    }

    function access(area) {
      return { ...current, context: area, capabilities: current.capabilities || {} };
    }

    function reason(id, area = "global") {
      const closeCommand = id === "window.quit" || id === "window.end";
      if (closeCommand ? !allowed() : closeOnly || !desktop(current.host)) return "Command unavailable.";
      if (steps.has(id)) return current.registry.reason(id, access(area)) || choices.reason(id);
      return current.registry.reason(id, access(area)) ||
        (closeCommand
          ? !current.post && !(current.fetch && current.csrf) && "Desktop close unavailable."
          : typeof current.invoke !== "function" && "Command handler unavailable.");
    }

    function resolve(id, area) {
      const event = { id, documentId: current.documentId, revision: current.revision,
        registryRevision: current.registry.revision, request: {} };
      current.registry.resolve(event, access(area));
      Object.freeze(event.request);
      return Object.freeze(event);
    }

    function close() {
      review = notice = undefined;
      if (dialog.open) {
        dialog.close();
        if (opener?.isConnected) opener.focus();
        if (doc.activeElement === doc.body) menus?.firstElementChild?.focus();
        opener = undefined;
      }
    }

    function show(focus) {
      if (!dialog.open) {
        opener = doc.activeElement;
        dialog.showModal();
      }
      focus.focus();
    }

    function cancelReview() {
      if (!review) return;
      if (pending === "end-now") {
        ++generation;
        pending = undefined;
        schedule();
      }
      review = undefined;
      if (notice) drawNotice();
      else draw();
    }

    function closeStatus() {
      if (answer.error) return [warning, "Close did not finish.", answer.error, "The app is still open."].filter(Boolean).join(" ");
      if (warning) return warning;
      if (answer.waiting) return "The app will close when this work is safe to leave.";
      return running(answer) ? "" : "Work has ended.";
    }

    function draw(keepReview = false) {
      if (!answer?.requested || answer.may_close) {
        if (!notice) close();
        status.textContent = warning || (answer?.may_close ? "Closing Cyber Controller." +
          (answer.error ? " " + answer.error : "") : answer?.error ? "Close reported an error. " + answer.error : "");
        return;
      }
      if (!dialog.open && doc.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)')) return;
      notice = undefined;
      status.textContent = "";
      const onStop = doc.activeElement === stop;
      const { work, waiting, error } = answer;
      const active = running(answer);
      title.textContent = active ? "Work is still running" : "Close requested";
      content.replaceChildren();
      if (review) {
        content.append(element("strong", "Ending now can leave this work incomplete.", "ws-danger"));
      }
      for (const item of work) {
        const row = element("div", "", "ws-window-work");
        row.append(element("strong", item.kind + " " + (item.relation || "on") + " " + item.target),
          element("span", item.phase || "Unknown", "ws-warning"),
          element("p", workText(item, review)));
        content.append(row);
      }
      if (review) {
        content.append(element("p", "The app will not be there to show how it ends."));
      } else if (active && !waiting) {
        content.append(element("strong", "If you choose to close when safe"));
        content.append(element("p", "Work that does not write is stopped now. A write goes on to its end. You cannot go back to work in between."));
      }
      feedback.textContent = closeStatus();
      if (keepReview) return;
      actions.replaceChildren();
      if (review) {
        const confirm = button("Yes, end this work and close now · WRITES", () => send("end-now"), true);
        confirm.addEventListener("keydown", event => {
          if (event.key === "Enter") event.preventDefault();
        });
        actions.append(button("Go back", cancelReview), confirm);
      } else {
        const keep = button("Keep the app open", () => send("dismiss"));
        const wait = button(error ? "Keep waiting" : active ? "Close when this work is safe to leave" : "Close now",
          () => send("when-safe"));
        keep.disabled = wait.disabled = waiting;
        actions.append(keep, wait);
        const blocked = reason("window.end", "close");
        if (canEnd(answer) && !blocked && (!warning || warning === changedWarning)) {
          actions.append(button(command("window.end").label + " · WRITES", () => {
            warning = "";
            review = answer;
            draw();
          }, true));
        }
        if (blocked && command("window.end")?.roles.includes(current.role)) {
          feedback.append(" " + blocked);
        }
        actions.append(button("Check status", refresh));
      }
      show(onStop ? stop : actions.querySelector("button:enabled:not(.ws-danger)"));
    }

    const errors = {
      request: "Could not confirm the close request. Try Quit again.",
      dismiss: "Could not dismiss the close request. Keep the app open.",
      "when-safe": "Could not ask the app to close. Keep the app open.",
      "end-now": "Could not confirm the request to end work. Check status before trying again.",
      status: "Could not check the work. Keep the app open.",
    };

    async function send(action) {
      if (signal.aborted || !allowed() || reason("window.quit") || pending && pending !== "status") return;
      if (action === "status" && pending) return;
      if (action === "end-now" && (!review || review !== answer || reason("window.end", "close"))) return;
      if (action === "request" && (dialog.open || answer?.may_close)) return;
      if (action === "dismiss" && (!answer?.requested || answer.waiting)) return;
      const ending = action === "end-now";
      const event = ending ? resolve("window.end", "close") : resolve("window.quit", "global");
      const confirmation = WorkspaceRoutes.confirmationSignal(doc);
      const id = ++generation;
      win.clearTimeout(timer);
      pending = action;
      if (action !== "status") {
        if (!ending) review = undefined;
        if (dialog.open) {
          feedback.textContent = "Checking close status…";
          for (const node of actions.children) node.disabled = true;
        }
      }
      try {
        let reviewed;
        if (ending) {
          const latest = await postClose(current, "status", resolve("window.quit", "global"));
          if (id !== generation) return;
          if (!latest.requested || latest.may_close || !canEnd(latest) || changed(review, latest)) {
            review = undefined;
            answer = latest;
            warning = latest.requested && !latest.may_close && canEnd(latest) ? changedWarning : "";
            draw();
            return;
          }
          review = undefined;
          reviewed = latest.work;
        }
        const next = await postClose(current, action, event, reviewed);
        if (id !== generation) return;
        if (action === "status" && (!warning || warning === changedWarning) && (dialog.open || !next.requested) &&
            JSON.stringify(next) === JSON.stringify(answer)) return;
        if (notice && !next.requested && !next.may_close) return;
        const more = review && next.requested && !next.may_close && canEnd(next);
        warning = more && changed(review, next) ? changedWarning : "";
        review = more && !warning ? next : undefined;
        answer = next;
      } catch {
        if (id !== generation) return;
        if (action === "status" && warning === errors.status) return;
        if (!notice) review = undefined;
        warning = errors[action];
      } finally {
        if (id === generation) {
          pending = undefined;
          schedule();
        }
      }
      if (confirmation.aborted && !dialog.open && answer?.requested && !answer.may_close) {
        status.textContent = closeStatus() || "Close requested. Use Quit to check the current work.";
        return;
      }
      draw(!!review);
    }

    function refresh() {
      return send("status");
    }

    function drawNotice() {
      title.textContent = {
        configuration: "Existing configuration is from a newer version",
        fresh: "Fresh start", authorized: "Authorized Use Only", update: "Update didn't finish",
        confirm: "Confirm dangerous command", failed: "Send Error", offline: "No Connection",
      }[notice.kind];
      content.replaceChildren(element("p", notice.text));
      feedback.textContent = "";
      actions.replaceChildren();
      if (notice.kind === "configuration") {
        actions.append(button("Keep & Continue", () => acknowledge("keep")));
      } else {
        actions.append(button(notice.kind === "authorized" ? "I Understand" : "Close", () => acknowledge("close")));
      }
      show(actions.firstChild);
    }

    function acknowledge(choice) {
      const kind = notice.kind;
      close();
      current.emit?.({ type: "windowNotice", kind, choice, documentId: current.documentId, revision: current.revision });
    }

    async function invokePeer(event) {
      const source = current;
      try {
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        const result = await source.invoke(event);
        if (signal.aborted || source !== current || !result?.notice) return;
        if (confirmation.aborted) {
          status.textContent = result.notice.kind === "confirm" ? "Cancelled." : result.notice.text;
        } else showNotice(result.notice);
      } catch {
        if (!signal.aborted && source === current) status.textContent = "Command failed. Try again.";
      }
    }

    function showNotice(value) {
      if (signal.aborted || dialog.open || pending && pending !== "status" || !desktop(current.host) ||
          !["configuration", "fresh", "authorized", "update", "confirm", "failed", "offline"].includes(value.kind)) return;
      notice = Object.freeze({ kind: value.kind, text: value.text });
      drawNotice();
    }

    function invoke(id) {
      if (signal.aborted || doc.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)')) return;
      if (!allowed() || (!Object.hasOwn(shortcuts, id) && id !== "inventory.scan")) return;
      const area = id === "inventory.scan" ? "document" : "global";
      if (reason(id, area)) return;
      if (id === "window.quit") {
        const owner = menus?.querySelector('[aria-expanded="true"]');
        owner?.click();
        owner?.focus();
        return send("request");
      }
      const event = resolve(id, area);
      return steps.has(id) ? choices.move(id) : invokePeer(event);
    }

    function extendMenu() {
      if (!popup || popup.hidden || !desktop(current.host)) return;
      const name = popup.getAttribute("aria-label");
      for (const item of current.registry.commands) {
        if (item.menuPath[0] !== name || !item.hosts.includes(current.host) || !item.roles.includes(current.role) ||
            !(item.id.startsWith("window.") && item.context.includes("global") || item.id === "inventory.scan") ||
            [...popup.children].some(child => child.dataset.command === item.id ||
              child.firstChild?.textContent === item.label)) continue;
        const blocked = reason(item.id, item.id === "inventory.scan" ? "document" : "global");
        const entry = button(item.label, () => {
          if (blocked) return;
          const owner = menus.querySelector('[aria-expanded="true"]');
          owner?.click();
          owner?.focus();
          invoke(item.id);
        });
        entry.dataset.command = item.id;
        entry.dataset.windowItem = "";
        entry.setAttribute("role", "menuitem");
        entry.tabIndex = -1;
        if (blocked) {
          entry.setAttribute("aria-disabled", "true");
          entry.setAttribute("aria-description", blocked);
        }
        const hint = blocked || bindings[item.id];
        if (hint) entry.append(element("span", hint));
        popup.append(entry);
      }
    }

    function keys(event) {
      if (event.defaultPrevented || event.isComposing) return;
      const { key, target } = event;
      if (dialog.open) {
        if (shortcut(event, current.host, bindings) === "window.quit") event.preventDefault();
        if (key === "Tab") {
          const nodes = [...dialog.querySelectorAll("button:enabled, .ws-window-content")];
          const index = nodes.indexOf(target);
          nodes[(index + (event.shiftKey ? -1 : 1) + nodes.length) % nodes.length].focus();
          event.preventDefault();
        }
        if (key === "Escape") {
          event.preventDefault();
          if (review) cancelReview();
          else if (notice) acknowledge("cancel");
          else if (!answer.waiting) send("dismiss");
        }
        if (key === "F6" || key === "F10" || key === "Escape") {
          event.preventDefault();
          event.stopPropagation();
        }
        return;
      }
      if (doc.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)')) return;
      let id = shortcut(event, current.host, bindings);
      if (desktop(current.host) && key === "F5" && !target.matches("input,textarea,select") &&
          !target.isContentEditable && !event.ctrlKey && !event.altKey && !event.metaKey &&
          !event.shiftKey && target.closest("#rail") && current.documentId === "inventory") id = "inventory.scan";
      if (!id || reason(id, id === "inventory.scan" ? "document" : "global")) return;
      event.preventDefault();
      if (!event.repeat) invoke(id);
    }

    function navigate(event) {
      if (event.defaultPrevented || event.isComposing || dialog.open || event.ctrlKey || event.metaKey ||
          event.altKey || event.shiftKey) return;
      const { key, target } = event;
      const group = target.closest('#navigation, [role="tablist"], #toolbar');
      const compact = win.matchMedia("(max-width: 980px)").matches;
      const editing = target.matches("input,textarea,select") || target.isContentEditable;
      if (target.closest('[role=grid],[role=tree],[role=menu],[data-terminal],dialog')) return;
      if (compact && key === "Escape" && target.closest("main,#toolbar")) {
        const edit = editing && [...doc.querySelectorAll("[data-window-edit]")].find(
          button => button.dataset.windowEdit === target.id);
        if (editing && !edit) return;
        (edit || doc.getElementById("drawer"))?.focus();
        event.preventDefault();
        return;
      }
      if (editing) return;
      if (group?.id === "navigation" && [" ", "Enter"].includes(key)) {
        event.preventDefault();
        if (!event.repeat) target.click();
        return;
      }
      if (compact && key === "Enter" && target.matches("[data-window-edit]")) {
        doc.getElementById(target.dataset.windowEdit)?.focus();
        event.preventDefault();
        return;
      }
      let scope = group;
      const vertical = ["ArrowUp", "ArrowDown"].includes(key);
      if (compact && vertical && target.closest("main,#toolbar") && !group?.matches('[role=tablist]')) {
        scope = doc.querySelector("main");
      } else if (!group || group.id === "toolbar" && (!compact || vertical)) return;
      if (!["Home", "End", "ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(key)) return;
      const items = [...scope.querySelectorAll('button:enabled,a[href],[role=tab],input:enabled,select:enabled,textarea:enabled')]
        .filter(item => item.getClientRects().length && !item.disabled);
      if (!items.length) return;
      const index = items.indexOf(target);
      const delta = ["ArrowLeft", "ArrowUp"].includes(key) ? -1 : 1;
      const next = key === "Home" ? items[0] : key === "End" ? items.at(-1) :
        items[(index + delta + items.length) % items.length];
      event.preventDefault();
      if (scope === group && group.id !== "toolbar") {
        for (const item of items) item.tabIndex = item === next ? 0 : -1;
      }
      next.focus();
    }

    function render() {
      doc.title = "Cyber Controller" + (current.version ? " v" + current.version : "");
      const devices = current.devices;
      summary.textContent = current.systemHealth ? [
        current.systemHealth, Array.isArray(devices) ? devices.length + " devices" : "Devices unknown",
        devices?.length === 0 ? "No device connected" : "",
        "Targets " + (current.targets ?? "Unknown"), "Mode Full",
      ].filter(Boolean).join(" · ") : "";
      popup?.querySelectorAll("[data-window-item]").forEach(item => item.remove());
      extendMenu();
    }

    const observer = new MutationObserver(extendMenu);
    if (!closeOnly && popup) observer.observe(popup, { childList: true });
    win.addEventListener("keydown", keys, { capture: true, signal });
    if (!closeOnly) doc.addEventListener("keydown", navigate, { signal });
    doc.addEventListener("cancelConfirmation", cancelReview, { signal });
    dialog.addEventListener("cancel", event => event.preventDefault(), { signal });
    if (!closeOnly) win.addEventListener("beforeunload", event => {
      if (current.host === "browser" && (current.drive?.active || current.drive?.counts?.pending > 0 ||
          current.uploads?.waiting > 0 || current.unsaved)) {
        event.preventDefault();
        event.returnValue = true;
      }
    }, { signal });
    if (!closeOnly) win.addEventListener("focus", refresh, { signal });
    const unsubscribe = context.subscribeClose?.(refresh);
    if (!closeOnly) render();
    return {
      ready: refresh(), refresh, invoke, showNotice,
      update(next) {
        if (signal.aborted || next.documentId === current.documentId && next.revision < current.revision) return;
        if (next.documentId === current.documentId && (closeOnly || next.revision === current.revision) &&
            next.host === current.host && next.role === current.role &&
            next.capabilities?.canQuitFallback === current.capabilities?.canQuitFallback &&
            next.registry?.revision === current.registry.revision) {
          current = { ...current, ...next };
          return;
        }
        ++generation;
        win.clearTimeout(timer);
        pending = undefined;
        close();
        answer = undefined;
        warning = "";
        status.textContent = "";
        current = { ...current, ...next };
        bindings = { ...shortcuts, ...current.windowKeys };
        if (!closeOnly) render();
        return refresh();
      },
      destroy() {
        ++generation;
        win.clearTimeout(timer);
        listeners.abort();
        unsubscribe?.();
        observer.disconnect();
        if (!closeOnly) popup?.querySelectorAll("[data-window-item]").forEach(item => item.remove());
        close();
        status.remove();
        summary.remove();
        dialog.remove();
        if (!closeOnly) doc.title = originalTitle;
      },
    };
  }

  const api = Object.freeze({ version: 1, decision, workText, shortcut, mount, textChoice });
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    global.CCWindow = api;
    if (global.document?.getElementById("workspace-config") && global.CCMenus && global.CCWorkspacePalette) {
      global.CCMenus = withTextSize(global.CCMenus, true);
      global.CCWorkspacePalette = withTextSize(global.CCWorkspacePalette, false);
    }
  }
})(globalThis);
