(function () {
  "use strict";

  const boardUnknown = "Board state unknown. Check the board before retrying.";
  const driveUnknown = "Drive state unknown. Check the drive before use.";
  const busy = "Busy. This job did not start.";
  const unknown = new Set([
    "The tool was stopped. No write was observed; whether the board changed is not known.",
    "The tool was stopped. Whether the board changed is not known.",
    "The tool ended without a result. No write was observed; whether the board changed is not known.",
    "The tool ended without a result. Whether the board changed is not known.",
  ]);
  const changed = "A file for this write changed while the tool ran. What is on the board may not be what the app checked.";
  const failures = [
    "Flash failed", "Flash failed.", "Restore failed.", "Erase failed.",
    "The tool had begun to write and was not seen to finish. The board may hold part of the new firmware.",
    "The tool had begun to write and was not seen to finish. The board may hold part of the backup.",
    "The tool had begun to erase and was not seen to finish. Part of what was on the board may be gone.",
    "The tool had begun to write. It ended, but something it started kept its output open, so its result is not known. The board may hold part of the new firmware.",
    "The tool had begun to write. It ended, but something it started kept its output open, so its result is not known. The board may hold part of the backup.",
    "The tool had begun to erase. It ended, but something it started kept its output open, so its result is not known. Part of what was on the board may be gone.",
  ];
  const backups = [
    "Cancelled. No backup was made.", "No backup was made.",
    "No backup was made. The app stopped the tool before it was done.",
    "No backup was made. The tool ended, but something it started kept its output open.",
  ];
  const publicWords = [
    ...unknown, ...failures, changed, ...failures.map(line => line + " " + changed),
    ...backups, ...backups.map(line => line + " The app could not see the tool end, and it may still hold the port."),
    "Cancelled. Nothing was written.", "Cancelled. Nothing was erased.", "Flash complete",
    "Backup failed.", "Nothing was written.", "Nothing was erased.", "Panel identified.",
    "Probe reported no CYD display.", "Panel identification is inconclusive. Choose the panel manually.",
    "Port busy. Detection did not start.", "Detection failed. The firmware state is unknown; check the board before retrying.",
  ];
  const constants = new Map(publicWords.map(line => [line, line]));

  function usable(value) {
    return typeof value === "string" && value.trim() && value.trim() !== "[withheld]" ? value : "";
  }

  function evidence(kind, end, message = end.message) {
    const write = kind === "erase" ? end.started : end.wrote;
    const occupied = end.busy === true;
    const accepted = end.success === true && !end.stopped && !occupied;
    const verified = end.verified === true;
    if (kind === "backup") {
      const fallback = occupied && end.success !== true ? busy : accepted ? "Backup saved." :
        end.success === false ? "Backup failed. Refresh the list before retrying." :
          "Backup outcome unknown. Refresh the list before retrying.";
      return { good: accepted, fallback };
    }
    if (kind === "cyd-detect") return { good: false, fallback: "Panel unknown. Choose manually." };
    if (kind === "os-image" || kind === "sd-image") {
      const good = verified && !end.may_be_incomplete &&
        [undefined, "success", "completed", "readback", "read-back"].includes(end.phase);
      const reported = kind === "os-image" && end.phase === "success" && !end.may_be_incomplete;
      const fallback = good ? "Readback verified. Boot remains untested." :
        reported ? "Write reported. Contents unverified." : driveUnknown;
      const fact = good || reported ? "Boot remains untested." :
        kind === "sd-image" && !verified ? "Readback unconfirmed. Check the drive before use." : "";
      return { good, fallback, fact };
    }
    // Only the separate flash_busy event ends a flash without a done or write field.
    if (kind === "flash" && occupied && !("wrote" in end) && end.done !== true && !end.observed) {
      return { good: false, fallback: busy };
    }
    const conflict = (write === false && (end.success === true || verified)) ||
      (verified && end.success === false);
    const uncertain = !!end.observed || typeof write !== "boolean" || unknown.has(message);
    const unsupported = write !== false || uncertain || conflict;
    const barred = unsupported && /did not start|nothing was written|nothing was erased/i.test(usable(message));
    if (uncertain || conflict || barred) {
      const legacy = kind === "flash" && !("opened" in end) && !("observed" in end);
      return { good: false, fallback: boardUnknown, uncertain: true, barred,
        replace: !unknown.has(message) && (conflict || legacy || barred) };
    }
    if (!write) {
      return { good: false, refused: true, fallback: occupied ? busy :
        kind === "erase" ? "Nothing was erased." : "Nothing was written." };
    }
    if (!accepted) {
      return { good: false, fallback: boardUnknown, fact: end.success === false ?
        "The board may have changed. Check it before retrying." : "" };
    }
    const checked = kind !== "erase" && verified;
    return { good: true, fact: checked ? "Verified." : "Contents unverified.",
      fallback: kind === "erase" ? "Erase tool finished. Board contents unverified." :
        checked ? "Written and verified." : "Write reported. Contents unverified." };
  }

  function firmwareEnd(kind, end, audience = "page") {
    const monitor = audience === "monitor";
    const message = monitor ? constants.get(end.message) :
      usable(end.message) || (kind === "os-image" && usable(end.reason));
    const { good, fallback, fact, replace, barred } = evidence(kind, end, message || "");
    const text = message && !replace ? message : fallback;
    const facts = [];
    if (!monitor && message) {
      if (fact && text !== fallback) facts.push(fact);
      if (message !== text && !barred) facts.push(message);
    }
    return { text, facts, good };
  }

  function flashOptions(end) {
    const state = evidence("flash", end);
    return {
      uncertain: state.uncertain,
      canChoose: state.refused && end.success === false && end.verified === false && !end.busy,
    };
  }

  function refused(error, status = error) {
    return typeof error === "string" ||
      (Number.isInteger(status) && status >= 400 && status < 500 && status !== 408);
  }

  function display(node, ending, details = []) {
    let facts = node.nextElementSibling;
    if (node.dataset.end === undefined) {
      node.dataset.end = "";
      facts = document.createElement("span");
      facts.dataset.endFacts = "";
      node.after(facts);
      for (const element of [node, facts]) {
        element.style.whiteSpace = "pre-wrap";
        element.style.overflowWrap = "anywhere";
        element.style.minWidth = "0";
      }
    }
    node.textContent = ending?.text || "";
    facts.replaceChildren();
    for (const text of [...(ending?.facts || []), ...details]) {
      if (!text) continue;
      const line = document.createElement("span");
      line.style.display = "block";
      line.textContent = text;
      facts.appendChild(line);
    }
  }

  globalThis.CCFirmwareEnd = firmwareEnd;
  globalThis.CCFirmwareDisplay = { display, flashOptions, refused, boardUnknown, driveUnknown };
  if (typeof module !== "undefined") module.exports = firmwareEnd;
})();
