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

  const detectButton = document.createElement("button");
  detectButton.type = "button";
  detectButton.textContent = "Detect CYD panel";
  detectButton.disabled = true;
  button.parentNode.appendChild(detectButton);
  const detectNote = document.createElement("span");
  detectNote.className = "field-state";
  detectNote.textContent = "Writes a temporary probe over current firmware. Reflash working firmware afterward.";
  button.parentNode.appendChild(detectNote);
  const detectResult = document.createElement("div");
  detectResult.className = "field-note";
  detectResult.setAttribute("role", "status");
  detectResult.setAttribute("aria-atomic", "true");
  result.parentNode.appendChild(detectResult);

  let inspection = null;
  let erasure = null;
  let detection = null;
  function syncSelection() {
    const selected = picker.querySelector('.device-pick[aria-pressed="true"]');
    const port = !panel.hidden && selected ? selected.dataset.pickerPort : "";
    if (inspection && inspection.port !== port) {
      inspection = null;
      result.textContent = "";
    }
    button.disabled = !port || !!(inspection && inspection.pending);
    eraseButton.disabled = !port || !!erasure;
    detectButton.disabled = !port || !!detection;
    if (detection && detection.port !== port) detectResult.textContent = "";
    return port;
  }

  // The name the app gives the board the picker shows on its selected port. A start sends it, so
  // another board put on the port after the person confirmed gets nothing. None for a port with no
  // board registered.
  function shownBoard(chosen) {
    const board = chosen && chosen.dataset.board;
    return board ? { board } : {};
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

  detectButton.addEventListener("click", function () {
    const port = syncSelection();
    if (detectButton.disabled) return;
    if (!window.io) {
      detectResult.textContent = "Live progress is unavailable. Reload the page before detecting.";
      return;
    }
    const shown = shownBoard(picker.querySelector('.device-pick[aria-pressed="true"]'));
    if (!window.confirm("Detection overwrites the firmware on " + port +
      " with a panel probe. You will need to flash working firmware again afterward. Continue?")) return;

    const job = { port, work: null, early: [], sent: false };
    detection = job;
    syncSelection();
    detectResult.textContent = "Connecting to detection progress…";
    const socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });

    function finish(words) {
      if (detection !== job) return;
      if (syncSelection() === port) detectResult.textContent = words;
      detection = null;
      socket.disconnect();
      syncSelection();
    }

    function progress(update) {
      if (detection !== job || !update || update.port !== port) return;
      if (!job.work) {
        job.early.push(update);
        return;
      }
      if (update.work !== job.work) return;
      if (!update.done) {
        if (syncSelection() === port) detectResult.textContent = "Detecting panel on " + port + "…";
        return;
      }
      if (update.firmware_changed === false) {
        finish(typeof update.message === "string" && update.message ? update.message :
          "Detection did not start. The firmware was not changed.");
      } else if (update.status === "cyd" && typeof update.variant === "string" &&
          typeof update.label === "string") {
        finish("Detected " + update.label + ". For Marauder, choose the build matching " +
          update.variant + " under Firmware. Confirm the board and build before flashing working firmware.");
      } else if (update.status === "not_cyd") {
        finish("Probe found no CYD display. Current firmware was replaced; flash working firmware again.");
      } else {
        finish("Panel unknown. Detection was inconclusive and firmware may have changed. Confirm the panel manually before choosing a build.");
      }
    }

    socket.on("cyd_progress", progress);
    socket.on("connect_error", function () {
      finish(job.sent ? "Lost detection progress. The firmware and panel state are unknown. Check the board." :
        "Could not connect to detection progress. No detection request was sent.");
    });
    socket.on("disconnect", function () {
      finish(job.sent ? "Lost detection progress. The firmware and panel state are unknown. Check the board." :
        "Lost the progress connection. No detection request was sent.");
    });
    socket.once("connect", async function () {
      if (detection !== job) return;
      try {
        job.sent = true;
        const response = await fetch("/api/board/cyd", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          body: JSON.stringify({ port, ...shown, confirm: true }),
        });
        if (detection !== job) return;
        if (!response.ok) {
          const error = await response.json().catch(() => null);
          if (error && error.error === "board_changed") {
            finish("Detection did not start. The board on " + port + " changed. Select it again.");
            return;
          }
          finish(response.status === 409 ? "Detection did not start. The port is busy or confirmation was refused." :
            "Detection request failed. Check the selected port and try again.");
          return;
        }
        const answer = await response.json();
        if (!answer || answer.port !== port || !answer.work) {
          finish("Detection response did not identify the work. Check the board before retrying.");
          return;
        }
        job.work = answer.work;
        job.early.forEach(progress);
        job.early = [];
      } catch {
        finish("The detection request did not return. The firmware state is unknown. Check the board.");
      }
    });
  });

  eraseButton.addEventListener("click", async function () {
    const port = syncSelection();
    if (eraseButton.disabled || !window.io) {
      if (!window.io) eraseResult.textContent = "Live progress is unavailable. Try again after reloading the page.";
      return;
    }
    const shown = shownBoard(picker.querySelector('.device-pick[aria-pressed="true"]'));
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
          body: JSON.stringify({ port, ...shown, confirm: true }),
        });
        if (erasure !== job) return;
        if (!response.ok) {
          const error = await response.json().catch(() => null);
          if (error && error.error === "board_changed") {
            finish("Erase did not start. The board on " + port + " changed. Select it again.");
          } else if (response.status === 409 && error && error.error === "confirm_required") {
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

  const files = document.getElementById("fw-files");
  const ports = document.getElementById("fw-ports");
  const fileMessage = document.getElementById("fw-file-message");
  if (!files || !ports || !fileMessage) return;

  let fileJob = null;
  files.addEventListener("click", function (event) {
    const flash = event.target.closest("button[data-firmware-name]");
    if (!flash || !files.contains(flash) || fileJob) return;
    const selected = ports.querySelector("tr.dev-row.sel[data-port]");
    const port = selected && selected.dataset.port;
    if (!port) {
      fileMessage.textContent = "Select a target port in Firmware first.";
      return;
    }
    const name = flash.dataset.firmwareName;
    const shown = shownBoard(selected);
    const place = flash.parentNode.querySelector("input").value.trim();
    if (!place && flash.dataset.automatic !== "true") {
      fileMessage.textContent = "This file type needs a flash address on this computer.";
      return;
    }
    const address = Number(place);
    if (place && (!/^0x[0-9a-f]+$/i.test(place) || !Number.isSafeInteger(address) || address % 4096 !== 0)) {
      fileMessage.textContent = "Use a hexadecimal flash address on a 0x1000 boundary, such as 0x1000.";
      return;
    }
    const question = "Flash " + name + " to " + port +
      (place ? " at " + place + " as it is" : " with automatic placement") +
      "? This overwrites firmware and cannot be undone mid-write.";
    if (!window.confirm(question)) return;
    if (!window.io) {
      fileMessage.textContent = "Live progress is unavailable. Reload the page before flashing.";
      return;
    }

    const job = { port, name, place, work: null, early: [], sent: false };
    fileJob = job;
    flash.disabled = true;
    fileMessage.textContent = "Connecting to flash progress…";
    const socket = window.io({ auth: { csrf: window.CSRF_TOKEN || "" }, transports: ["polling"], upgrade: false });

    function finish(words) {
      if (fileJob !== job) return;
      fileMessage.textContent = words;
      fileJob = null;
      flash.disabled = false;
      socket.disconnect();
    }

    function progress(update) {
      if (fileJob !== job || !update || update.port !== port) return;
      if (!job.work) {
        job.early.push(update);
        return;
      }
      if (update.work !== job.work) return;
      if (update.done) {
        if (update.success === true && update.wrote === true && update.verified === true) {
          finish("Flashed and verified " + name + " on " + port + ".");
        } else if (update.wrote === true && update.verified === false) {
          finish("Wrote " + name + " on " + port + ", but verification was not confirmed. Check the board before using it.");
        } else if (update.wrote === false) {
          finish("Nothing was written to " + port + ". Check the file and board before trying again.");
        } else {
          finish("The result of writing to " + port + " is unknown. Check the board before trying again.");
        }
      } else {
        const percent = Number.isFinite(update.percent) && update.percent >= 0 && update.percent <= 100 ?
          update.percent + "%" : "in progress";
        fileMessage.textContent = "Flashing " + name + " to " + port + ": " + percent;
      }
    }

    socket.on("flash_file_progress", progress);
    socket.on("connect_error", function () {
      finish(job.sent ? "Lost flash progress. The outcome is unknown. Check the board before trying again." :
        "Could not connect to flash progress. No flash request was sent.");
    });
    socket.on("disconnect", function () {
      finish(job.sent ? "Lost flash progress. The outcome is unknown. Check the board before trying again." :
        "Lost the progress connection. No flash request was sent.");
    });
    socket.once("connect", async function () {
      if (fileJob !== job) return;
      try {
        job.sent = true;
        const response = await fetch("/api/flash-file", {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
          body: JSON.stringify({ port, ...shown, name, place, confirm: true }),
        });
        if (fileJob !== job) return;
        if (!response.ok) {
          const error = await response.json().catch(() => null);
          if (error && error.error === "board_changed") {
            finish("Flash did not start. The board on " + port + " changed. Select it again.");
          } else if (response.status === 401 || response.status === 403) {
            finish("Flash did not start. Sign in again or use this computer for a named address.");
          }
          else if (response.status === 409) finish("Flash did not start. The port is busy or confirmation was refused.");
          else if (response.status === 429) finish("Flash did not start. Too many requests. Try again later.");
          else finish("Flash did not start. Check the file, address and selected port.");
          return;
        }
        const accepted = await response.json();
        if (!accepted || accepted.port !== port || accepted.status !== "flash-file" ||
            typeof accepted.work !== "string" || !accepted.work) {
          finish("The flash request returned no matching work ID. The outcome is unknown. Check the board.");
          return;
        }
        job.work = accepted.work;
        fileMessage.textContent = "Flash started. Waiting for progress…";
        job.early.forEach(progress);
        job.early = [];
      } catch {
        finish("The flash request did not return a result. The outcome is unknown. Check the board.");
      }
    });
  });
})();
