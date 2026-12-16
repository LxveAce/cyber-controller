(function (global) {
  "use strict";

  const acceptId = "startup.accept";

  function screen({ starting, startupError, first_run_due: due, first_run_text: text }) {
    if (startupError) return "failed";
    if (starting === true) return "starting";
    if (due === false) return "ready";
    if (due === true && typeof text === "string" && text.trim()) return "notice";
    return "unavailable";
  }

  async function acknowledge(current, event, signal) {
    const command = current.registry.resolve(event, { ...current, context: "startup" });
    if (command.id !== acceptId || command.handler !== acceptId || command.confirmation !== "required" ||
        command.dangerClass.join() !== "WRITES" || screen(current) !== "notice") {
      throw new Error("Acceptance unavailable.");
    }
    const token = current.csrf();
    if (!token) throw new Error("Session unavailable.");
    const response = await current.fetch("/api/first-run", {
      method: "POST", credentials: "same-origin", mode: "same-origin", redirect: "error",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": token },
      body: "{}", signal,
    });
    if (!response.ok) throw new Error("Acceptance failed.");
    const result = await response.json();
    if (result?.due !== false || result.ok === false || result.error ||
        ("run_only" in result && typeof result.run_only !== "boolean")) {
      throw new Error("Acceptance unconfirmed.");
    }
    if (result.run_only) return "Accepted for this session only. You may need to accept again next time.";
    if (result.problem) return "Acceptance saved. Check the settings warning in Preferences.";
    return "Acceptance saved.";
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const win = doc.defaultView;
    let current = { ...context };
    let pending, opener;
    const lifetime = new AbortController();

    function add(parent, tag, id, words) {
      const node = doc.createElement(tag);
      node.id = id;
      if (words) node.textContent = words;
      parent.append(node);
      return node;
    }

    const outcome = add(root, "p", "startup-outcome");
    outcome.className = "ws-status";
    outcome.setAttribute("role", "status");
    const dialog = add(root, "dialog", "startup");
    dialog.setAttribute("aria-labelledby", "startup-title");
    dialog.setAttribute("aria-describedby", "first-run-text");
    dialog.oncancel = event => event.preventDefault();
    const bar = add(dialog, "section", "startup-bar");
    const title = add(bar, "h2", "startup-title");
    const stop = add(bar, "button", "startup-stop", "STOP ALL");
    stop.type = "button";
    stop.className = "ws-danger";
    stop.setAttribute("aria-keyshortcuts", "Control+Shift+F12");
    stop.prepend(win.CCWorkspaceTokens.symbol("stop-all", { document: doc }));
    const text = add(dialog, "section", "first-run-text");
    text.tabIndex = 0;
    text.autofocus = true;
    const stopFeedback = add(dialog, "p", "startup-stop-status");
    stopFeedback.className = "ws-status ws-warning";
    stopFeedback.setAttribute("role", "status");
    const feedback = add(dialog, "p", "first-run-status");
    feedback.setAttribute("role", "status");
    const actions = add(dialog, "section", "startup-actions");
    const consequence = add(actions, "p", "startup-consequence");
    consequence.className = "ws-secondary";
    const accept = add(actions, "button", "first-run-accept");
    accept.type = "button";
    accept.setAttribute("aria-describedby", "startup-consequence first-run-status");

    function close() {
      if (!dialog.open) return;
      dialog.close();
      stopFeedback.textContent = "";
      if (opener?.isConnected) opener.focus();
      if (doc.activeElement === doc.body) doc.querySelector("main")?.focus();
    }

    function report(words, tone = "ws-warning") {
      feedback.className = "ws-status " + tone;
      feedback.textContent = words;
    }

    function cancelPending() {
      if (!pending) return;
      pending.abort();
      pending = undefined;
      accept.disabled = false;
      report("Acceptance unconfirmed. Review the notice again.");
    }

    function render() {
      const state = screen(current);
      if (state === "ready") return close();
      outcome.textContent = "";
      actions.hidden = state !== "notice";
      report("");
      text.replaceChildren();
      if (state === "notice") {
        title.textContent = "Authorized use only";
        text.textContent = current.first_run_text;
        const command = current.registry?.commands.find(item => item.id === acceptId);
        const reason = !command ? "Acceptance unavailable. Reopen the workspace." :
          current.registry.reason(acceptId, { ...current, context: "startup" }) ||
          (!current.fetch || !current.csrf ? "Session unavailable. Reopen the workspace." : "");
        accept.textContent = command?.label || "Accept";
        accept.disabled = !!reason;
        consequence.textContent = "WRITES · Records your acceptance in local settings.";
        if (reason) report(reason);
      } else if (state === "starting") {
        title.textContent = "Cyber Controller";
        text.textContent = "Starting Cyber Controller…";
        const progress = add(text, "progress", "startup-progress");
        progress.setAttribute("aria-label", "Starting Cyber Controller");
      } else {
        title.textContent = "Startup error";
        text.textContent = state === "failed"
          ? "Cyber Controller could not start. Check the message on the computer running the app."
          : "The authorized use notice could not load. Reopen the workspace to try again.";
        report("The workspace is unavailable.", "ws-danger");
      }
      if (!dialog.open) {
        opener = doc.activeElement;
        dialog.showModal();
      }
      text.scrollTop = 0;
      text.focus();
    }

    accept.onclick = async () => {
      if (pending || !dialog.open || actions.hidden || accept.disabled) return;
      const { documentId, revision, registry } = current;
      const event = Object.freeze({ id: acceptId, documentId, revision,
        registryRevision: registry.revision, request: Object.freeze({}) });
      pending = new AbortController();
      const { signal } = pending;
      text.focus();
      accept.disabled = true;
      report("Saving acceptance…", "ws-secondary");
      try {
        const message = await acknowledge(current, event, signal);
        if (signal.aborted) return;
        pending = undefined;
        current.first_run_due = false;
        close();
        outcome.textContent = message;
        root.dispatchEvent(new CustomEvent("firstRunAccepted", { bubbles: true,
          detail: { documentId, revision, due: false } }));
      } catch {
        if (signal.aborted) return;
        pending = undefined;
        report("Could not save your acceptance. Check that the app is running, then press Accept again.", "ws-danger");
        accept.disabled = false;
        accept.focus();
      }
    };

    stop.onclick = () => {
      cancelPending();
      stopFeedback.textContent = "";
      doc.getElementById("stop-all")?.click();
      if (!stopFeedback.textContent) stopFeedback.textContent = "STOP ALL unavailable. Check the local app.";
    };
    doc.addEventListener("cancelConfirmation", cancelPending, { signal: lifetime.signal });
    doc.addEventListener("stopRequested", ({ detail }) => {
      if (!dialog.open) return;
      stopFeedback.textContent = "STOP ALL requested · Press " + detail.press +
        ". Check stop results for confirmation.";
    }, { signal: lifetime.signal });
    win.addEventListener("keydown", event => {
      if (!dialog.open) return;
      if (event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey && event.key === "F12") {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!event.repeat) stop.click();
        return;
      }
      // Keep workspace shortcuts outside the required notice, including frame capture listeners.
      event.stopPropagation();
      if (event.key === "Escape") {
        event.preventDefault();
        cancelPending();
      }
      if (event.key !== "Tab") return;
      event.preventDefault();
      const order = actions.hidden || accept.disabled ? [stop, text] : [stop, text, accept];
      const next = order.indexOf(doc.activeElement) + (event.shiftKey ? -1 : 1);
      order[(next + order.length) % order.length].focus();
    }, { capture: true, signal: lifetime.signal });

    render();
    return {
      update(next) {
        if (lifetime.signal.aborted || next.documentId !== current.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= current.revision) return;
        cancelPending();
        current = { ...current, ...next };
        render();
      },
      destroy() {
        lifetime.abort();
        cancelPending();
        close();
        dialog.remove();
        outcome.remove();
      },
    };
  }

  const api = Object.freeze({ version: 1, mount, screen, acknowledge });
  if (typeof module === "object" && module.exports) module.exports = api;
  else global.CCStartup = api;
})(globalThis);
