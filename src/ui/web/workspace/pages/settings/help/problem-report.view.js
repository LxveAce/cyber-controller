(() => {
  "use strict";

  const issue = "https://github.com/LxveAce/cyber-controller/issues/new";
  const previews = new WeakMap();
  const invalid = "Could not verify the report. Try again.";

  async function verified(value, logs) {
    if (typeof value?.body !== "string" || !value.body.trim() || value.logs !== logs) return false;
    const bytes = new TextEncoder().encode(value.body);
    if (bytes.length !== value.size) return false;
    const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
    return Array.from(digest, byte => byte.toString(16).padStart(2, "0")).join("") === value.sha256;
  }

  function preview(host, api, panel) {
    const life = new AbortController();
    const status = api.el("p", {role: "status"});
    const text = api.el("pre", {tabIndex: 0, role: "region", "aria-label": "Full diagnostics report"});
    const check = api.el("input", {type: "checkbox", autocomplete: "off"});
    const label = api.el("label");
    label.append(check, " I reviewed this report for private information.");
    const actions = api.el("fieldset", {className: "report-actions"});
    const delivery = api.el("div", {className: "report-delivery"});
    host.append(status, text, label, actions, delivery);
    let current, pending;

    function clear() {
      current = pending = null;
      text.textContent = status.textContent = "";
      check.checked = false;
      actions.disabled = true;
      actions.replaceChildren();
      delivery.replaceChildren();
      label.hidden = actions.hidden = text.hidden = true;
    }

    function changed(event) {
      if (event.target.closest('[data-family="help.report"]')) clear();
    }

    function accept(id, ready) {
      if (!current || !check.checked || pending !== id || !host.isConnected ||
          host.closest('[data-stale="true"]')) return;
      pending = null;
      if (ready?.sha256 !== current.sha256 || ready.size !== current.size) {
        status.textContent = "The report changed. Preview it again.";
        return;
      }
      const snapshot = current;
      if (id === "issue") {
        if (ready.url !== issue) {
          status.textContent = "Could not verify the issue address.";
          return;
        }
        const link = api.el("a", {href: issue, target: "_blank", rel: "noopener noreferrer", textContent: issue});
        delivery.replaceChildren("Open a blank public issue form. No report will be sent. ", link);
        return;
      }
      // A fresh press supplies browser user activation even after a long confirmation.
      const copy = id === "copy";
      const button = api.el("button", {type: "button", textContent: copy ? "Copy report" : "Save to computer"});
      delivery.replaceChildren(button);
      button.focus();
      button.onclick = async () => {
        if (current !== snapshot || !button.isConnected || !check.checked ||
            host.closest('[data-stale="true"]')) return;
        // Detach can move the live preview after the controls were drawn.
        const doc = host.ownerDocument;
        button.remove();
        if (copy) {
          try {
            await doc.defaultView.navigator.clipboard.writeText(snapshot.body);
            if (current === snapshot) status.textContent = "Copied to the clipboard.";
          } catch {
            if (current === snapshot) status.textContent = "Clipboard unavailable. Select the report and copy it manually.";
          }
        } else {
          try {
            const file = new Blob([snapshot.body], {type: "text/plain;charset=utf-8"});
            const url = URL.createObjectURL(file);
            try {
              const link = doc.createElement("a");
              link.href = url;
              link.download = "cyber-controller-bugreport.txt";
              link.click();
              status.textContent = "Download requested. Check your downloads for the report.";
            } finally {
              setTimeout(() => URL.revokeObjectURL(url), 1000);
            }
          } catch {
            status.textContent = "Save failed. Check the destination and try again.";
          }
        }
      };
    }

    previews.set(panel, accept);
    actions.addEventListener("click", event => {
      const button = event.target.closest("button[data-command]");
      if (!button || !current || !check.checked) return;
      pending = button.dataset.command.split(".")[1];
      delivery.replaceChildren();
    }, {capture: true, signal: life.signal});
    panel.addEventListener("input", changed, {signal: life.signal});
    document.addEventListener("cancelConfirmation", () => {
      pending = null;
      delivery.replaceChildren();
    }, {signal: life.signal});
    check.onchange = () => {
      actions.disabled = !check.checked;
      pending = null;
      delivery.replaceChildren();
    };

    async function show(value) {
      clear();
      current = value;
      const logs = panel.querySelector('[data-field="logs"] :checked')?.value || "none";
      const valid = await verified(value, logs);
      if (value !== current || !host.isConnected) return;
      if (!valid) {
        current = null;
        status.textContent = invalid;
        return;
      }
      status.textContent = value.madeAt + " · " + value.size + " bytes. Nothing has been sent.";
      text.textContent = value.body;
      for (const id of ["copy", "save", "issue"]) {
        const offer = value[id];
        if (!offer || offer.$offer !== "help." + id || offer.fixed.sha256 !== value.sha256 ||
            offer.fixed.checked !== true) continue;
        actions.append(api.control(offer, id));
      }
      text.hidden = actions.hidden = label.hidden = false;
    }

    return {
      update(value) {
        show(value).catch(() => {
          if (current === value) {
            clear();
            status.textContent = invalid;
          }
        });
      },
      destroy() {
        life.abort();
        clear();
        previews.delete(panel);
      }
    };
  }

  CCPanel.view("problem-report", (host, api) => {
    const panel = host.closest("section:has(> h2)");
    const path = host.dataset.path;
    if (path === "help.report.preview") return preview(host, api, panel);
    return {
      update(value) {
        if (path === "help.support.notice") {
          panel.querySelector('[data-field="note"]')?.focus();
          panel.scrollIntoView({block: "start"});
        } else previews.get(panel)?.(path.split(".")[1], value);
      }
    };
  });
})();
