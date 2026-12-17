(function () {
  "use strict";

  const root = document.getElementById("fw-backups");
  const ports = document.getElementById("fw-ports");
  if (!root || !ports) return;
  const start = document.getElementById("fw-backup-start");
  const refresh = document.getElementById("fw-backups-refresh");
  const label = document.getElementById("fw-backup-label");
  const progressNote = document.getElementById("fw-backup-progress");
  const status = document.getElementById("fw-backups-status");
  const list = document.getElementById("fw-backups-list");
  let busy = false;

  function selectedPort() {
    const row = ports.querySelector("tr.dev-row.sel[data-port]");
    return row ? row.dataset.port : "";
  }

  // The name the app gives the board on the selected port, which a start sends: another board put
  // on the port after the person confirmed gets nothing. None for a port with no board registered.
  function selectedBoard() {
    const row = ports.querySelector("tr.dev-row.sel[data-port]");
    return row && row.dataset.board ? { board: row.dataset.board } : {};
  }

  function setBusy(value) {
    busy = value;
    start.disabled = value;
    refresh.disabled = value;
    list.querySelectorAll("button").forEach((button) => { button.disabled = value; });
  }

  async function json(response) {
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error((data.error === "board_changed" && data.message) || data.error ||
        "Request failed (" + response.status + ").");
    }
    return data;
  }

  async function local() {
    const scope = await fetch("/api/remote-access", { credentials: "same-origin" }).then(json);
    if (scope.local_only !== true) throw new Error("Backups require remote access to be off. Open the desktop workspace on this computer.");
  }

  function field(parent, tag, words) {
    const element = document.createElement(tag);
    element.textContent = words;
    parent.appendChild(element);
    return element;
  }

  function size(bytes) {
    return Number.isSafeInteger(bytes) && bytes >= 0 ? bytes.toLocaleString() + " bytes" : "size unavailable";
  }

  async function load(message) {
    if (busy) return;
    setBusy(true);
    status.textContent = "Loading completed backups…";
    try {
      await local();
      const data = await fetch("/api/backups", { credentials: "same-origin" }).then(json);
      const rows = Array.isArray(data.backups) ? data.backups : [];
      list.replaceChildren();
      rows.forEach((row) => {
        const item = document.createElement("div");
        item.className = "row";
        const details = document.createElement("div");
        field(details, "strong", row.label || row.name || "Unnamed backup");
        field(details, "div", [row.name, size(row.size), row.chip, row.taken].filter(Boolean).join(" · "));
        field(details, "div", "SHA-256: " + (row.sha256 || "unavailable"));
        if (row.size_detected === false) field(details, "div", "Flash capacity was estimated. This copy may be incomplete.");
        else if (row.size_detected !== true) field(details, "div", "Flash capacity detection is unknown.");
        const result = field(details, "div", "");
        result.setAttribute("role", "status");
        item.appendChild(details);
        const check = field(item, "button", "Check SHA-256");
        check.type = "button";
        check.className = "btn sm";
        check.disabled = busy;
        check.setAttribute("aria-label", "Check SHA-256 of backup " + row.name);
        check.addEventListener("click", () => checkOne(row.name, result));
        const restore = field(item, "button", "Restore to selected board");
        restore.type = "button";
        restore.className = "btn sm";
        restore.disabled = busy;
        restore.addEventListener("click", () => restoreOne(row));
        const remove = field(item, "button", "Delete");
        remove.type = "button";
        remove.className = "btn sm";
        remove.disabled = busy;
        remove.setAttribute("aria-label", "Delete backup " + row.name);
        remove.addEventListener("click", () => removeOne(row.name));
        list.appendChild(item);
      });
      status.textContent = (message || "") + (rows.length ? rows.length + " completed backup" + (rows.length === 1 ? "" : "s") + "." : "No completed backups.");
    } catch (error) {
      status.textContent = "Could not list backups. " + error.message;
    } finally {
      setBusy(false);
    }
  }

  const checkResults = new Map([
    ["ok", "The file matches its saved SHA-256."],
    ["mismatch", "SHA-256 mismatch. Do not restore this backup."],
    ["no_meta", "Cannot check this backup. Its metadata is missing or unreadable."],
    ["no_sha", "Cannot check this backup. No SHA-256 was saved."],
    ["unreadable", "Could not read the backup or its metadata."],
    ["missing", "Backup not found. Refresh the list."]
  ]);

  async function checkOne(name, result) {
    if (busy || !name) return;
    setBusy(true);
    result.textContent = "Checking SHA-256…";
    try {
      await local();
      const response = await fetch("/api/backups/check", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
        body: JSON.stringify({ name })
      });
      if (response.status === 404) {
        result.textContent = checkResults.get("missing");
        return;
      }
      const data = await json(response);
      result.textContent = checkResults.get(data.status) || "Could not confirm the SHA-256 check.";
    } catch {
      result.textContent = "Could not check this backup. Try again on this computer with remote access off.";
    } finally {
      setBusy(false);
    }
  }

  async function removeOne(name) {
    if (busy || !name) return;
    if (!window.confirm("Delete backup “" + name + "” from this computer? This cannot be undone.")) return;
    setBusy(true);
    status.textContent = "Deleting “" + name + "”…";
    try {
      await local();
      await fetch("/api/backups/" + encodeURIComponent(name), {
        method: "DELETE", credentials: "same-origin",
        headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" }
      }).then(json);
      setBusy(false);
      await load("Deleted “" + name + "”. ");
    } catch (error) {
      status.textContent = "Backup “" + name + "” stayed. " + error.message;
    } finally {
      setBusy(false);
    }
  }

  async function restoreOne(row) {
    if (busy || !row.name) return;
    const port = selectedPort();
    if (!port) {
      progressNote.textContent = "Select the target board's port above before restoring.";
      return;
    }
    if (!window.io) {
      progressNote.textContent = "Live progress is unavailable. Reload the page before restoring.";
      return;
    }
    try {
      await local();
    } catch (error) {
      progressNote.textContent = error.message;
      return;
    }
    const shown = selectedBoard();
    const review = "Restore backup " + row.name + " (estimated write size: " + size(row.size) +
      ", backup chip: " + (row.chip || "unknown") + ") to the board on " + port +
      "? This overwrites everything on that board. Check the selected board and backup before continuing.";
    if (!window.confirm(review)) return;
    if (busy || selectedPort() !== port || selectedBoard().board !== shown.board) {
      progressNote.textContent = "The selected board changed. Review the port and backup again.";
      return;
    }

    setBusy(true);
    const job = { work: null, early: [], sent: false };
    let finished = false;
    const socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });

    function finish(words) {
      if (finished) return;
      finished = true;
      progressNote.textContent = words;
      socket.disconnect();
      setBusy(false);
    }

    function update(event) {
      if (finished || !event || event.port !== port) return;
      if (!job.work) {
        job.early.push(event);
        return;
      }
      if (event.work !== job.work) return;
      if (!event.done) {
        const percent = Number.isFinite(event.percent) && event.percent >= 0 && event.percent <= 100 ? event.percent + "%" : "in progress";
        progressNote.textContent = "Restore " + job.work + " on " + port + ": " + percent + ". " + (event.message || "");
        return;
      }
      const write = event.wrote === true ? "Write: the board was written." : event.wrote === false ? "Write: nothing written." : "Write: outcome unknown.";
      const verification = event.verified === true ? "Verification: passed." : "Verification: not confirmed.";
      finish("Restore " + job.work + (event.success === true ? " finished. " : " failed. ") +
        write + " " + verification + (event.message ? " " + event.message : ""));
    }

    socket.on("restore_progress", update);
    socket.on("connect_error", () => finish(job.sent ? "Lost restore progress. The write and verification outcomes are unknown." : "Could not connect to restore progress. No request was sent."));
    socket.on("disconnect", () => finish(job.sent ? "Lost restore progress. The write and verification outcomes are unknown." : "Lost the progress connection. No request was sent."));
    socket.once("connect", async () => {
      if (finished) return;
      try {
        await local();
        if (finished) return;
        job.sent = true;
        const answer = await fetch("/api/restore", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          // The SHA-256 listed with the backup holds the restore to those bytes.
          body: JSON.stringify({ port, ...shown, name: row.name, confirm: true,
            ...(/^[0-9a-f]{64}$/.test(row.sha256 || "") ? { sha256: row.sha256 } : {}) })
        }).then(json);
        if (!answer || answer.port !== port || !answer.work) {
          finish("Restore response had no matching work ID. The write and verification outcomes are unknown.");
          return;
        }
        job.work = answer.work;
        progressNote.textContent = "Restore " + job.work + " started on " + port + ". Waiting for progress…";
        job.early.forEach(update);
        job.early = [];
      } catch (error) {
        finish("Restore request was not accepted or its response was lost. Check the board before retrying. " + error.message);
      }
    });
    progressNote.textContent = "Connecting to restore progress…";
  }

  start.addEventListener("click", async () => {
    if (busy) return;
    const port = selectedPort();
    if (!port) {
      progressNote.textContent = "Select a target port above first.";
      return;
    }
    if (!window.io) {
      progressNote.textContent = "Live progress is unavailable. Reload the page before starting a backup.";
      return;
    }
    const shown = selectedBoard();
    setBusy(true);
    const job = { port, work: null, early: [], sent: false };
    let finished = false;
    const socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });

    function finish(words, completed) {
      if (finished) return;
      finished = true;
      progressNote.textContent = words;
      socket.disconnect();
      setBusy(false);
      if (completed) load();
    }

    function update(event) {
      if (finished || !event || event.port !== port) return;
      if (!job.work) {
        job.early.push(event);
        return;
      }
      if (event.work !== job.work) return;
      if (!event.done) {
        const percent = Number.isFinite(event.percent) && event.percent >= 0 && event.percent <= 100 ? event.percent + "%" : "in progress";
        progressNote.textContent = "Backup " + job.work + " on " + port + ": " + percent;
      } else if (event.success === true) {
        const capacity = event.size_detected === false ? "Flash capacity was estimated; this copy may be incomplete." :
          event.size_detected === true ? "Flash capacity was detected." : "Flash capacity detection is unknown.";
        finish("Backup " + job.work + " completed: " + (event.name || "unnamed") + ", " + size(event.size) + ", SHA-256 " + (event.sha256 || "unavailable") + ". " + capacity, true);
      } else {
        finish("Backup " + job.work + " failed. " + (event.busy ? "The port is busy. " : "") + (event.message || "Check the board and available storage."), true);
      }
    }

    socket.on("backup_progress", update);
    socket.on("connect_error", () => finish(job.sent ? "Lost backup progress. The outcome is unknown. Refresh the list before retrying." : "Could not connect to backup progress. No request was sent."));
    socket.on("disconnect", () => finish(job.sent ? "Lost backup progress. The outcome is unknown. Refresh the list before retrying." : "Lost the progress connection. No request was sent."));
    socket.once("connect", async () => {
      if (finished) return;
      try {
        await local();
        job.sent = true;
        const answer = await fetch("/api/backup", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          body: JSON.stringify({ port, ...shown, label: label.value.trim() })
        }).then(json);
        if (!answer || answer.port !== port || !answer.work) {
          finish("Backup response had no work ID. Refresh the list before retrying.");
          return;
        }
        job.work = answer.work;
        progressNote.textContent = "Backup " + job.work + " started on " + port + ". Waiting for progress…";
        job.early.forEach(update);
        job.early = [];
      } catch (error) {
        finish(job.sent ? "Backup request did not return a work ID. Refresh the list before retrying. " + error.message : error.message);
      }
    });
    progressNote.textContent = "Connecting to backup progress…";
  });

  refresh.addEventListener("click", () => load());
  status.textContent = "Refresh to see completed backups on this computer.";
})();
