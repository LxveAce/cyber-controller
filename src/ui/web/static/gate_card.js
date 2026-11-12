/* The access gate card in Settings: what the gate's state means, in words.
 *
 * The state is /api/gate-status, which is access_gate.gate_state() on the server: the same
 * picture the command line prints. It holds no secret. This module only puts it into words, and
 * a state it cannot read is never worded as "no gate".
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCGateCard = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const UNREADABLE = "The access gate's state could not be read.";
  const CORRUPT = "The access gate's settings cannot be read. Cyber Controller will not start " +
    "again until they are recovered: run it with --recover-gate.";

  function asked(state) {
    const password = "the admin password";
    const key = "the USB key" + (typeof state.key_id === "string" && state.key_id ? " " + state.key_id : "");
    if (state.policy === "password") return password;
    if (state.policy === "key") return key;
    const have = [];
    if (state.has_password) have.push(password);
    if (state.has_key) have.push(key);
    return have.join(state.policy === "either" ? " or " : " and ");
  }

  function summary(state) {
    if (!state || typeof state !== "object") return UNREADABLE;
    if (state.state === "corrupt") return CORRUPT;
    const notes = [];
    if (state.state === "unconfigured") {
      notes.push("No access gate is set. Cyber Controller starts without asking.");
      if (state.vault_kept_open === true) {
        notes.push("The encrypted vault is kept and the app opens it by itself, so nothing but the file " +
          "permissions protects its data. Set a password or make a key to protect it again.");
      } else if (state.vault !== "absent") {
        notes.push("An encrypted vault is on disk with no gate in front of it, so the next start will be refused.");
      }
      return notes.join(" ");
    }
    if (state.state !== "configured" || !asked(state)) return UNREADABLE;
    notes.push("On. A start asks for " + asked(state) + ".");
    if (state.unlocked_with_recovery === true) {
      notes.push("This session was unlocked with the recovery code. Set a new password or make a new key now.");
    }
    if (state.has_recovery === true) {
      notes.push(state.recovery_unconfirmed === true ?
        "A recovery code is set, and a new one waits to be confirmed." : "A recovery code is set.");
    }
    if (state.locked) {
      const seconds = Number.isInteger(state.remaining_secs) && state.remaining_secs > 0 ? state.remaining_secs : null;
      notes.push("Locked" + (seconds ? " for " + seconds + " more seconds" : "") + " after failed attempts.");
    }
    if (state.vault === "corrupt") notes.push("The encrypted vault cannot be read.");
    if (state.vault === "absent") notes.push("There is no encrypted vault yet. One is made at the next unlock.");
    if (state.change_pending) notes.push("A change was cut short. It is finished or dropped at the next unlock.");
    if (Number.isInteger(state.duress_threshold) && state.duress_threshold > 0) {
      notes.push("Duress wipe after " + state.duress_threshold + " failed attempts in a row.");
    }
    return notes.join(" ");
  }

  return { UNREADABLE, CORRUPT, summary };
});
