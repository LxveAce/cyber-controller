(function () {
  "use strict";
  if (location.username || location.password) return;

  const picker = document.getElementById("dash-devices");
  const panel = document.getElementById("sel-body");
  const button = document.getElementById("board-read");
  const result = document.getElementById("board-result");
  if (!picker || !panel || !button || !result) return;

  const eraseButton = document.createElement("button");
  eraseButton.type = "button";
  eraseButton.textContent = "Erase board";
  eraseButton.disabled = true;
  button.parentNode.appendChild(eraseButton);
  const eraseResult = document.createElement("div");
  eraseResult.className = "field-note";
  eraseResult.setAttribute("role", "status");
  eraseResult.setAttribute("aria-atomic", "true");
  result.parentNode.appendChild(eraseResult);

  let inspection = null;
  let erasure = null;
  function syncSelection() {
    const selected = picker.querySelector('.device-pick[aria-pressed="true"]');
    const port = !panel.hidden && selected ? selected.dataset.pickerPort : "";
    if (inspection && inspection.port !== port) {
      inspection = null;
      result.textContent = "";
    }
    button.disabled = !port || !!(inspection && inspection.pending);
    eraseButton.disabled = !port || !!erasure;
    return port;
  }

  const observer = new MutationObserver(syncSelection);
  observer.observe(picker, { childList: true, subtree: true, attributeFilter: ["aria-pressed"] });
  observer.observe(panel, { attributeFilter: ["hidden"] });
  syncSelection();

  async function readBoard(port) {
    const response = await fetch("/api/board", {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      body: JSON.stringify({ port }),
    });
    if (response.status === 409) {
      const busy = await response.json().catch(() => null);
      return busy && typeof busy.error === "string" && busy.error.startsWith("A tool the app ended") ?
        "Port busy. A tool may still hold the port. Unplug the board or restart the app." :
        "Port busy. Wait for the current operation to finish.";
    }
    if (response.status === 401 || response.status === 403) return "Sign in again to read the board.";
    if (response.status === 429) return "Too many requests. Try again later.";
    if (!response.ok) return "Board read request failed. Check the selected port and try again.";

    const board = await response.json();
    if (!board || board.port !== port) return "No matching board result. Try again.";
    if (board.not_read || typeof board.chip !== "string" || !board.chip.trim()) {
      switch (board.not_read) {
        case "no port": return "Board read failed. The port could not be opened.";
        case "no answer": return "The board did not answer. Check the cable and port, then hold BOOT as you retry.";
        case "no tool": return "Board read failed. The app could not start esptool.";
        case "unknown chip": return "Board read failed. The chip was not recognized.";
        case "cancelled": return board.said ?
          "Board read cancelled. Press the board's reset button before using it again." :
          "Board read cancelled.";
        case "ended": return "Board read timed out. Press the board's reset button before using it again.";
        default: return "Board read failed. The chip could not be read.";
      }
    }
    const capacity = Number.isSafeInteger(board.flash_mb) && board.flash_mb > 0 ?
      board.flash_mb + " MB" : "unknown";
    return "Chip: " + board.chip + " · Flash capacity: " + capacity;
  }

  button.addEventListener("click", async function () {
    const port = syncSelection();
    if (button.disabled) return;
    const request = { port, pending: true };
    inspection = request;
    button.disabled = true;
    result.textContent = "Reading board…";
    let message;
    try {
      message = await readBoard(port);
    } catch {
      message = "Board read request failed. Try again.";
    }
    request.pending = false;
    syncSelection();
    if (inspection === request) result.textContent = message;
  });

  eraseButton.addEventListener("click", async function () {
    const port = syncSelection();
    if (eraseButton.disabled || !window.io) {
      if (!window.io) eraseResult.textContent = "Live progress is unavailable. Try again after reloading the page.";
      return;
    }
    if (!window.confirm("Erase everything on the board on " + port + "? This cannot be undone.")) return;

    const job = { port, work: null, events: [], requestSent: false };
    erasure = job;
    syncSelection();
    eraseResult.textContent = "Connecting to progress for " + port + "…";
    const socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });

    function finish(message) {
      if (erasure !== job) return;
      eraseResult.textContent = message;
      erasure = null;
      socket.disconnect();
      syncSelection();
    }

    function progress(event) {
      if (erasure !== job || !event || event.port !== port) return;
      if (!job.work) {
        job.events.push(event);
        return;
      }
      if (event.work !== job.work) return;
      if (event.done) {
        if (event.success && event.started) finish("Erased the board on " + port + ".");
        else if (event.started) finish("Erase started on " + port + " but did not finish. Check the board before using it again.");
        else finish("Erase did not start on " + port + ". " + (event.busy ? "The port is busy." : "Check the board and try again."));
      } else {
        const percent = Number.isFinite(event.percent) ? Math.max(0, Math.min(100, event.percent)) + "%" : "in progress";
        eraseResult.textContent = "Erasing " + port + ": " + percent;
      }
    }

    socket.on("erase_progress", progress);
    socket.on("connect_error", function () {
      finish(job.requestSent ?
        "Lost erase progress for " + port + ". The outcome is unknown. Check the board before trying again." :
        "Could not connect to erase progress. No erase request was sent.");
    });
    socket.on("disconnect", function () {
      finish(job.requestSent ?
        "Lost erase progress for " + port + ". The outcome is unknown. Check the board before trying again." :
        "Lost the progress connection. No erase request was sent.");
    });
    socket.once("connect", async function () {
      if (erasure !== job) return;
      eraseResult.textContent = "Requesting erase of " + port + "…";
      try {
        job.requestSent = true;
        const response = await fetch("/api/erase", {
          method: "POST",
          credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          body: JSON.stringify({ port, confirm: true }),
        });
        if (erasure !== job) return;
        if (!response.ok) {
          const error = await response.json().catch(() => null);
          if (response.status === 409 && error && error.error === "confirm_required") {
            finish("Erase did not start on " + port + ". Confirmation was rejected.");
          } else if (response.status === 409) finish("Erase did not start on " + port + ". The port is busy.");
          else if (response.status === 401 || response.status === 403) finish("Erase did not start. Sign in again.");
          else if (response.status === 429) finish("Erase did not start. Too many requests. Try again later.");
          else finish("Erase did not start on " + port + ". Check the board and try again.");
          return;
        }
        const accepted = await response.json();
        if (erasure !== job) return;
        if (!accepted || accepted.port !== port || typeof accepted.work !== "string" || !accepted.work) {
          finish("The erase request returned no matching work ID. The outcome is unknown. Check the board before trying again.");
          return;
        }
        job.work = accepted.work;
        eraseResult.textContent = "Erase started on " + port + ". Waiting for progress…";
        job.events.forEach(progress);
        job.events = [];
      } catch {
        finish("The erase request did not return a result. The outcome is unknown. Check the board before trying again.");
      }
    });
  });
})();
