CCPanel.view("drive-download", (host, api) => {
  "use strict";
  const doc = host.ownerDocument;
  const win = doc.defaultView;
  if (host.dataset?.path?.endsWith(".drive")) {
    const link = api.el("a", {textContent: "Open Drive"});
    host.append(link);
    return {update(value) { link.href = value; }, destroy() { link.remove(); }};
  }
  if (host.dataset?.path?.endsWith(".notice")) {
    // An unanswered start has no result of its own. The kit keeps its outcome beside the control.
    const outcome = doc.querySelector('p[data-family="library.resume"]');
    host.setAttribute("role", "status");
    host.classList.add("ws-warning");
    const message = "Start unconfirmed. Refresh before you try again.";
    function show() {
      host.hidden = !outcome?.textContent.startsWith("State unknown.");
      host.textContent = host.hidden ? "" : message;
    }
    const observer = new win.MutationObserver(show);
    if (outcome) observer.observe(outcome, {childList: true, characterData: true, subtree: true});
    return {update: show, destroy() { observer.disconnect(); }};
  }
  const status = api.el("p", {role: "status"});
  const save = button("Save to computer", check);
  const retry = button("Retry", check);
  const skip = button("Download without checking", () => navigate(""));
  host.append(save, retry, skip, status);
  let address, checking;

  function button(textContent, action) {
    const node = api.el("button", {type: "button", textContent});
    node.addEventListener("click", action);
    return node;
  }

  function reset() {
    checking?.abort();
    checking = null;
    retry.hidden = skip.hidden = true;
    save.disabled = false;
    status.textContent = "";
  }

  function cancel() {
    reset();
    address = null;
    save.disabled = true;
  }

  function selection(event) {
    const command = event.target.closest?.("[data-command]")?.dataset.command;
    if (command?.startsWith("library.")) cancel();
  }

  function current() {
    return address && host.isConnected && !host.closest('[data-stale="true"]');
  }

  function navigate(notice) {
    if (!current()) return;
    reset();
    status.textContent = [notice, "Download requested."].filter(Boolean).join(" ");
    win.location.assign(address);
  }

  function failed(message, unchecked) {
    checking = null;
    status.textContent = message;
    retry.hidden = false;
    skip.hidden = !unchecked;
  }

  async function check() {
    if (!current() || checking) return;
    if (!address.includes("/export?")) return navigate("");
    reset();
    save.disabled = true;
    status.textContent = "Checking export...";
    const controller = checking = new AbortController();
    const timer = win.setTimeout(() => controller.abort(), 30000);
    try {
      const response = await win.fetch(address, {
        method: "HEAD", mode: "same-origin", signal: controller.signal
      });
      if (checking !== controller || !current()) return;
      if (controller.signal.aborted) return failed("Export check timed out.", true);
      if (!response.ok) return failed("Export check failed (HTTP " + response.status + ").", false);
      const count = response.headers.get("X-Drive-Damaged-Rows");
      let notice = "";
      if (!address.includes("&part=")) {
        if (!/^[0-9]+$/.test(count)) notice = "Unreadable row count unavailable.";
        else if (BigInt(count) > 0n) {
          notice = "Export check skipped " + BigInt(count) + " unreadable row" +
            (BigInt(count) === 1n ? "." : "s.");
        }
      }
      navigate(notice);
    } catch {
      if (checking === controller && current()) {
        failed(controller.signal.aborted ? "Export check timed out." : "Export check failed.", true);
      }
    } finally {
      win.clearTimeout(timer);
    }
  }

  doc.addEventListener("click", selection, true);
  win.addEventListener("pagehide", cancel);
  return {
    destroy() {
      cancel();
      doc.removeEventListener("click", selection, true);
      win.removeEventListener("pagehide", cancel);
    },
    update(value) {
      if (value === address && checking) return;
      reset();
      address = value;
    }
  };
});
