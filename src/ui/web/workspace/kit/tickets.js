(function (root) {
  "use strict";

  // Which way a command goes. A read can be replaced by a newer read of the same panel and
  // command. A stop is never held back. Everything else is an act: reviewed, or able to change
  // something the moment it is sent, so its outcome is always delivered once it may have run.
  function laneOf(command) {
    const classes = command.dangerClass;
    if (command.id === "stop-all" || (classes.length && classes.every(name => name === "STOP"))) {
      return "stop";
    }
    if (command.confirmation === "none" && classes.length &&
        classes.every(name => name === "READ") &&
        !command.outputs?.some(output => output.type === "serial-line")) return "read";
    return "act";
  }

  // The app's own list in dispatch.py: sends that change saved settings or a board's membership.
  const ALWAYS_ASKS = new Set(["scanners.admit", "scanners.light", "scanners.make"]);

  // Whether a person is asked before the command runs, for the words of a button. The app
  // decides again when the command is sent.
  function asks(command, capabilities) {
    const classes = command.dangerClass;
    if (capabilities?.asking === false && !ALWAYS_ASKS.has(command.id) && classes.includes("TX") &&
        classes.every(name => name === "TX" || name === "WRITES")) return false;
    return command.confirmation === "required";
  }

  function name(value, field) {
    if (typeof value !== "string" || !value) throw new TypeError("Invalid " + field);
    return value;
  }

  function createReads() {
    const latest = new Map();
    const key = (panel, id) => JSON.stringify([panel, id]);
    return Object.freeze({
      take(panel, id) {
        const ticket = Object.freeze({panel: name(panel, "panel"), id: name(id, "command")});
        latest.set(key(panel, id), ticket);
        return ticket;
      },
      current: ticket => latest.get(key(ticket.panel, ticket.id)) === ticket,
      retire(panel) {
        for (const [slot, ticket] of latest) if (ticket.panel === panel) latest.delete(slot);
      },
      retireAll() {
        latest.clear();
      }
    });
  }

  const NEXT = Object.freeze({
    asking: ["reviewing", "committed", "settled"],
    reviewing: ["committed", "settled"],
    committed: ["settled"],
    settled: []
  });
  const REASONS = new Set(["edit", "stop", "document", "act", "closed"]);

  // ended(act, why) runs for each act that advance ends, so the page can close its dialog.
  function createGate({ended = () => {}} = {}) {
    let open = null;
    let held = null;

    function advance(why) {
      if (!REASONS.has(why)) throw new TypeError("Invalid reason");
      const act = open;
      if (!act) return;
      open = null;
      if (held === act) held = null;
      act.end(why);
      ended(act.view, why);
    }

    function begin(command, panel) {
      if (laneOf(command) !== "act") throw new TypeError("Only an act goes through the gate");
      const reviewed = command.confirmation === "required";
      if (reviewed && held) {
        return Object.freeze({refused: "Still waiting for " + held.label +
          ". Reload the page if no result comes."});
      }
      if (!reviewed) advance("act");
      let phase = "asking";
      let reason = null;
      let result;
      const current = () => (phase === "asking" || phase === "reviewing") && reason === null;
      function move(next) {
        if (!NEXT[phase].includes(next)) {
          throw new Error("An act cannot go from " + phase + " to " + next);
        }
        if (next !== "settled" && !current()) throw new Error("An ended act cannot go on");
        if (next === "reviewing" && !reviewed) throw new Error("This act has no review");
        if (next === "committed" && reviewed && phase !== "reviewing") {
          throw new Error("A reviewed act is committed only from its review");
        }
        phase = next;
        if (open === record && !current()) open = null;
        if (held === record && phase === "settled") held = null;
      }
      const view = Object.freeze({
        get phase() { return phase; },
        get ended() { return reason; },
        get outcome() { return result; },
        label: command.label,
        panel: name(panel, "panel"),
        current,
        reviewing: () => move("reviewing"),
        commit: () => move("committed"),
        settle(outcome) {
          move("settled");
          result = outcome;
        }
      });
      const record = {view, label: command.label, end(why) { reason = why; }};
      open = record;
      if (reviewed) held = record;
      return view;
    }

    return Object.freeze({begin, advance, open: () => open?.view ?? null});
  }

  const api = Object.freeze({laneOf, asks, createReads, createGate});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCTickets = api;
})(globalThis);
