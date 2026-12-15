(function () {
  "use strict";
  if (location.username || location.password) return;

  const picker = document.getElementById("dash-devices");
  const panel = document.getElementById("sel-body");
  const button = document.getElementById("board-read");
  const result = document.getElementById("board-result");
  if (!picker || !panel || !button || !result) return;

  let inspection = null;
  function syncSelection() {
    const selected = picker.querySelector('.device-pick[aria-pressed="true"]');
    const port = !panel.hidden && selected ? selected.dataset.pickerPort : "";
    if (inspection && inspection.port !== port) {
      inspection = null;
      result.textContent = "";
    }
    button.disabled = !port || !!(inspection && inspection.pending);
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
})();
