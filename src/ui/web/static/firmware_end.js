(function () {
  "use strict";

  const boardUnknown = "Board state unknown. Check the board before retrying.";
  const driveUnknown = "Drive state unknown. Check the drive before use.";
  const busy = "Busy. This job did not start.";
  const unseen = "The app could not see the tool end, and it may still hold the port.";
  const unknown = new Set([
    "The tool was stopped. No write was observed; whether the board changed is not known.",
    "The tool was stopped. Whether the board changed is not known.",
    "The tool ended without a result. No write was observed; whether the board changed is not known.",
    "The tool ended without a result. Whether the board changed is not known.",
    "The app stopped a program the tool started. Whether the board changed is not known.",
    unseen + " No write was observed so far; whether the board changed is not known.",
    unseen + " Whether the board changed is not known.",
  ]);
  const fileWarnings = [
    "A file for this write changed while the tool ran. What is on the board may not be what the app checked.",
    "The app could not confirm that the files for this write stayed the same.",
  ];
  const mayContinue = [
    "The tool had begun to write. The app could not see it end, and it may still be writing. Leave the board connected.",
    "The tool had begun to erase. The app could not see it end, and it may still be erasing. Leave the board connected.",
  ];
  const failed = ["Flash failed.", "Restore failed.", "Erase failed."];
  const failures = [
    "Flash failed", ...failed, ...mayContinue,
    ...failed.map(line => line + " The app stopped a program the tool started."),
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
    ...unknown, ...failures, ...fileWarnings,
    ...failures.flatMap(line => fileWarnings.map(warning => line + " " + warning)),
    ...backups, "Cancelled. No backup was made. " + unseen, "No backup was made. " + unseen,
    "Cancelled. Nothing was written.", "Cancelled. Nothing was erased.", "Flash complete",
    "Backup failed.", "Nothing was written.", "Nothing was erased.", "Panel identified.",
    "Probe reported no CYD display.", "Panel identification is inconclusive. Choose the panel manually.",
    "Port busy. Detection did not start.", "Detection failed. The firmware state is unknown; check the board before retrying.",
    "Another program holds the port. Firmware state is unknown. Check the board before retrying.",
  ];
  const constants = new Map(publicWords.map(line => [line, line]));

  function usable(value) {
    return typeof value === "string" && value.trim() && value.trim() !== "[withheld]" ? value : "";
  }

  function evidence(kind, end, message = usable(end.message)) {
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
    const unseenEnd = message.includes(unseen) || message.includes("The app could not see the tool end.") ||
      mayContinue.some(line => message.includes(line));
    const conflictingEnd = unseenEnd && /app ended/i.test(message);
    const uncertain = !!end.observed || typeof write !== "boolean" || unknown.has(message) || unseenEnd;
    const unsupported = write !== false || uncertain || conflict;
    const barred = unsupported && /did not start|nothing (?:was )?(?:written|erased)/i.test(message);
    if (uncertain || conflict || barred) {
      const legacy = kind === "flash" && !("opened" in end) && !("observed" in end) &&
        !unseenEnd && !message.endsWith("What it had written to the board is not known.") &&
        !message.endsWith("What is on the board now is not known.");
      return { good: false, fallback: boardUnknown, uncertain: true, barred,
        replace: !unknown.has(message) && (conflict || conflictingEnd || legacy || barred) };
    }
    if (!write) {
      const nothing = kind === "erase" ? "Nothing was erased" : "Nothing was written";
      return { good: false, refused: true, fallback: occupied ? busy : nothing + ".",
        fact: occupied || message.includes(nothing) ? "" : nothing + "." };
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
    const { good, fallback, fact, replace, barred, refused } = evidence(kind, end, message || "");
    let text = message && !replace ? message : fallback;
    const facts = [];
    if (!monitor && message) {
      if (fact && text !== fallback) facts.push(fact);
      if (message !== text && !barred) facts.push(message);
    }
    // The monitor shows one line and drops the facts.
    if (monitor && message && refused && fact) text = message.replace(/\.?$/, ". ") + fact;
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

  const modeWords = {
    "": "The profile chooses the mode and may erase the whole flash. Settings and user data are not guaranteed to remain.",
    app: "App only leaves the boot files in place and requests no full erase. It does not promise to preserve settings or user data. A profile requiring an erase is refused.",
    full: "Full requests the app and boot files where available. It may replace boot files and erase settings and user data. A missing boot chain is refused."
  };
  const overwrites = "This overwrites the device firmware and cannot be undone mid-write.";
  const bootHelp = "For manual download mode, hold BOOT, tap EN/RST once, then release BOOT when the board connects.";

  // What a flash is written in when the page asks for *asked* and the profile's own mode is *own*.
  // A page sends the mode it named, so a profile file changed since cannot change the write.
  function flashMode(asked, own) {
    if (asked === "app" || asked === "full") return { mode: asked, words: modeWords[asked] };
    if (own !== "app" && own !== "full") return { mode: "", words: modeWords[""] };
    const name = own === "app" ? "App only" : "Full";
    return { mode: own, words: "The profile chooses " + name + ". " + modeWords[own] };
  }

  globalThis.CCFirmwareEnd = firmwareEnd;
  globalThis.CCFirmwareDisplay = { display, flashOptions, refused, boardUnknown, driveUnknown,
    flashMode, modeWords, overwrites, bootHelp };
  if (typeof module !== "undefined") module.exports = firmwareEnd;
})();
