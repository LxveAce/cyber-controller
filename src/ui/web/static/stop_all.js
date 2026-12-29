/* STOP ALL must stay available while a previous press is pending.
 * Every press goes straight to /api/broadcast/intent without a
 * confirmation or a preliminary read. Page load sends nothing.
 *
 * The server can report that a stop is already on its way to a
 * board. Keep the results of each press separate so that reply
 * cannot replace the outcome of the first request.
 *
 * Each connected board gets its own row. "Sent" means the app
 * wrote the stop line. Only the board can confirm that it actually
 * stopped, so a write alone must never be reported as a stop.
 * The board may still be transmitting.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCStopAll = factory();
  const doc = root.document;
  if (!doc) return;
  function init() {
    const part = id => doc.getElementById(id);
    const parts = { button: part("stop-all"), panel: part("stop-all-panel"), hide: part("stop-all-hide"),
      status: part("stop-all-status"), presses: part("stop-all-presses") };
    if (Object.values(parts).some(node => !node)) return;
    root.CCStopAll.mount(doc, parts, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: () => root.CSRF_TOKEN || "",
      now: () => new Date(),
    });
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const PATH = "/api/broadcast/intent";
  // Keep pending presses even when completed ones fill the history.
  const KEPT = 6;
  const MAY = "Boards may still be transmitting.";
  const NOTHING = "Nothing was sent to any board. " + MAY;
  const NO_ANSWER = "The app gave no answer this page can read. It is not known whether STOP ALL was sent. " + MAY;

  // Entry order determines the order of the totals. Each entry gives
  // the row label, its name in the totals and the evidence behind it.
  const OUTCOMES = {
    owed: ["Owed, not sent", "owed",
      "Another action holds this port. When the port is free, the app checks whether it can send a stop."],
    sending: ["Sending", "sending", "The result is not known yet."],
    withdrawn: ["Withdrawn", "withdrawn",
      "Nothing was sent to this board. It may still be transmitting."],
    sent: ["Sent", "sent",
      "Every stop line was written to this board. The app cannot tell from that whether the board stopped."],
    partly: ["Partly written", "partly written", ""],
    waited: ["Not sent, port held", "not sent with the port held",
      "Nothing was written: another action held this port for the whole wait. Send it again."],
    failed: ["Failed", "failed", "Nothing was written to this board. It may still be transmitting."],
    unknown: ["Not known", "not known",
      "The app cannot tell whether the stop reached this board. It may still be transmitting."],
    held: ["Held back", "held back at a gate in doubt",
      "Nothing was written: the app cannot tell whether this board is at its Dead Man's Switch prompt. " +
      "It may still be transmitting."],
    already: ["Already being sent", "already being sent",
      "An earlier STOP ALL is still being sent to this board. This press sent it nothing."],
    skipped: ["Skipped", "skipped", "Nothing was sent to this board. It may still be transmitting."],
  };
  // Why a board was skipped, by the kind the app gives.
  const SKIPS = {
    unsupported: ["Skipped, no STOP line",
      "The app has no STOP ALL line for this firmware. Nothing was sent. The board may still be transmitting."],
    behind_node: ["Skipped, behind a node",
      "This port is a node or relay, and STOP ALL is not sent through it. The board behind it may still be " +
      "transmitting."],
    at_gate: ["Skipped, at its prompt",
      "This board is waiting at its Dead Man's Switch prompt. Nothing was sent. It may still be transmitting."],
    firmware_unknown: ["Skipped, firmware not known",
      "The app has no firmware name for this board, so it has no stop line to send. A board whose first " +
      "answer named two firmwares is left unnamed like this. It may still be transmitting."],
    flashing: ["Skipped, being flashed", "A flash holds this port. Nothing was sent."],
    not_connected: ["Skipped, not connected",
      "This board has no live connection. Nothing was sent. It may still be transmitting."],
  };

  const text = value => (typeof value === "string" ? value.trim() : "");
  const count = value => (Number.isInteger(value) && value >= 0 ? value : 0);
  const list = value => (Array.isArray(value) ? value.filter(item => item && typeof item === "object") : []);
  const many = number => number + (number === 1 ? " board" : " boards");

  // An unfamiliar status cannot establish that the stop was sent.
  function outcome(result) {
    if (result.status === "failed") {
      return count(result.written) > 0 ? "partly" : result.kind === "busy" ? "waited" : "failed";
    }
    return { sent: "sent", unknown: "unknown", held: "held", already_stopping: "already",
      skipped: "skipped", owed: "owed" }[result.status] || "unknown";
  }

  function mark(result) {
    if (result.firmware_chosen === true) {
      return result.firmware_unproven === true ? "Firmware chosen by hand, unverified" : "Firmware chosen by hand";
    }
    return result.firmware_unproven === true ? "Firmware not proven on this connection" : "";
  }

  // Preserve the server's explanation for each board.
  function row(source, key, words) {
    let [label, , says] = OUTCOMES[key];
    if (key === "sent" && source.firmware === "flipper") label = "Written, stop unconfirmed";
    if (key === "failed" && source.kind === "not_connected") label = "Connection lost";
    if (key === "skipped" && Object.hasOwn(SKIPS, source.kind)) [label, says] = SKIPS[source.kind];
    if (key === "partly") {
      says = count(source.written) + " of " + count(source.of) +
        " stop lines were written. The rest were not. The board may still be transmitting.";
    }
    return { port: text(source.port), firmware: text(source.firmware), outcome: key, label, says,
      mark: mark(source), words: text(words),
      owedId: key === "owed" || key === "sending" ? source.owed_id : undefined };
  }

  // Keep targeted boards ahead of skipped ones. A reply with no writes
  // can still list skipped boards and their reasons.
  function rows(body) {
    const out = Array.isArray(body.skipped_boards) ? body.skipped_boards : body.skipped;
    return list(body.results).map(result => row(result, outcome(result), result.detail))
      .concat(list(out).map(board => row(board, "skipped", board.reason)));
  }

  function tally(shown) {
    const by = {};
    for (const one of shown) by[one.outcome] = (by[one.outcome] || 0) + 1;
    return by;
  }

  function counts(shown) {
    const by = tally(shown);
    const parts = Object.keys(OUTCOMES).filter(key => by[key]).map(key => by[key] + " " + OUTCOMES[key][1]);
    return parts.length ? many(shown.length) + ": " + parts.join(", ") + "." : "";
  }

  function headline(shown) {
    const by = tally(shown);
    const sent = by.sent || 0;
    if (!sent && !by.partly) {
      if (by.sending) return "STOP ALL is still being sent. " + MAY;
      if (by.owed) return "STOP ALL is owed for " + many(by.owed) + ". Nothing was sent to those boards yet. " + MAY;
      return by.unknown ? "The app cannot tell whether STOP ALL reached any board. " + MAY : NOTHING;
    }
    if (sent === shown.length) {
      return "The stop was written to " + (sent === 1 ? "the one board" : "all " + sent + " boards") +
        " listed. The app cannot tell from that whether a board stopped.";
    }
    return "The stop was written in full to " + sent + " of " + many(shown.length) +
      " listed. The others may still be transmitting.";
  }

  // STOP ALL for every board also asks this app's network scans to stop, whatever became of
  // the boards. The reply says so only then.
  function scans(said) {
    if (!Object.hasOwn(said, "scans_stopped")) return "";
    const stopped = said.scans_stopped;
    if (!Array.isArray(stopped)) return "Network scans: not known whether they were asked to stop. Check Recon.";
    return stopped.length + (stopped.length === 1 ? " network scan" : " network scans") + " asked to stop.";
  }

  // It also asks this app's own work to stop, by the names the activity log gives it
  // (activity_log.js). The reply says what was asked, not what has stopped.
  const APP_WORK = new Map([
    ["handheld_logs", "the handheld log link"],
    ["macro", "the macro being played"], ["drive", "the Drive session"],
    ["boards", "the boards' feed to Drive"], ["sdr", "the SDR jobs"], ["listen", "Listen"],
    ["aircraft", "the aircraft receiver"], ["capture_library", "the aircraft recording"],
    ["lora", "LoRa listening"], ["lora_sender", "the LoRa message being sent"],
    ["hostradio", "this computer's radios"], ["host_ble", "this computer's Bluetooth LE scan"],
    ["deepscan", "the deep scan"], ["scanners", "the scanner nodes"],
    ["alert_watch", "the Drive alert watch"], ["recon", "the field survey"],
    ["finder", "the signal finder"], ["uploads", "the upload queue"],
    ["qm_hub", "the partner session"], ["live_capture", "the live capture"]]);

  const listed = items => items.length < 2 ? items.join("") :
    items.slice(0, -1).join(", ") + " and " + items[items.length - 1];

  function work(said) {
    const asked = [], unknown = [];
    if (said.macro_stopped === true) asked.push(APP_WORK.get("macro"));
    else if (said.macro_stopped === null) unknown.push("a macro being played");
    if (Array.isArray(said.field_stopped)) {
      for (const name of said.field_stopped) asked.push(APP_WORK.get(name) || "other work in the app");
    } else if (said.field_stopped === null) unknown.push("the app's field work");
    return joined(asked.length ? "Also asked to stop in the app: " + listed([...new Set(asked)]) + "." : "",
      unknown.length ? "Not known whether " + listed(unknown) + (unknown.length === 1 ? " was" : " were") +
        " asked to stop." : "");
  }

  const joined = (...words) => words.filter(Boolean).join(" ");

  // A refusal confirms that nothing went out. Any other unreadable
  // reply leaves delivery unknown.
  function account(status, body) {
    const said = body && typeof body === "object" && !Array.isArray(body) ? body : {};
    if (status === 200 && Array.isArray(said.results)) {
      const shown = rows(said);
      return { headline: headline(shown), counts: counts(shown), note: joined(scans(said), work(said)),
        rows: shown, owed: list(said.owed_stops) };
    }
    if (status === 409) {
      const shown = rows(said);
      return { headline: NOTHING, counts: counts(shown),
        note: joined(text(said.error), scans(said), work(said)), rows: shown,
        owed: list(said.owed_stops) };
    }
    if ([400, 401, 403, 503].includes(status)) {
      return { headline: NOTHING, counts: "", rows: [], note: joined(text(said.error) ||
        "The app refused the request (" + status + "). Reload the page and sign in again.", scans(said),
        work(said)) };
    }
    return { headline: NO_ANSWER, counts: "", note: "", rows: [] };
  }

  const two = number => String(number).padStart(2, "0");
  const clock = at => two(at.getHours()) + ":" + two(at.getMinutes()) + ":" + two(at.getSeconds());

  function mount(doc, parts, deps) {
    const { button, panel, hide, status, presses } = parts;
    const kept = [];
    const latest = new Map();

    function make(tag, className, words) {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (words) node.textContent = words;
      return node;
    }

    const owedArea = make("div", "stop-owed");
    panel.append(owedArea);

    const progress = state => state === "owed" ? 0 : state === "sending" ? 1 : 2;

    function updateOwed(stops) {
      for (const stop of stops) {
        const old = latest.get(stop.port);
        if (old && old.owed_id > stop.owed_id) continue;
        if (old && old.owed_id === stop.owed_id && old.owed_id !== undefined &&
            progress(old.state) >= progress(stop.state)) continue;
        latest.set(stop.port, stop);
      }
      for (const entry of kept) {
        if (!entry.result) continue;
        const result = entry.result;
        let changed = false;
        result.rows = result.rows.map(one => {
          const stop = latest.get(one.port);
          if (!stop || one.owedId === undefined || one.owedId !== stop.owed_id ||
              progress(one.outcome) >= progress(stop.state)) return one;
          changed = true;
          const key = stop.state === "withdrawn" || stop.state === "sending" ? stop.state :
            outcome({ ...stop, status: stop.state === "not_sent" ? "failed" : stop.state });
          return row(stop, key, stop.detail);
        });
        if (changed) {
          result.headline = headline(result.rows);
          result.counts = counts(result.rows);
          render(entry, result);
        }
      }
      const listNode = make("ul", "stop-rows");
      for (const stop of latest.values()) {
        const port = text(stop.port);
        const state = text(stop.state);
        const words = state === "owed" ? "Owed, not sent. Another action holds this port." :
          state === "sent" ? "Written, stop unconfirmed. " + text(stop.detail) :
          state === "withdrawn" ? "Withdrawn. Nothing was sent." :
          state === "sending" ? "Sending. The result is not known yet." :
          state === "unknown" ? "Not known whether STOP ALL went. " + text(stop.detail) :
          count(stop.written) ? "Partly written. " + text(stop.detail) : "Not sent. " + text(stop.detail);
        const item = make("li", "stop-row", port + ": " + words +
          (text(stop.said) ? " Board answered: " + text(stop.said) : ""));
        if (state === "owed") {
          const withdraw = make("button", "btn", "Withdraw");
          withdraw.type = "button";
          withdraw.addEventListener("click", () => {
            withdraw.disabled = true;
            Promise.resolve(deps.fetch("/api/broadcast/owed/withdraw", {
              method: "POST", credentials: "same-origin",
              headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf() },
              body: JSON.stringify({ port, owed_id: stop.owed_id }),
            })).then(response => response.json()).then(body => {
              if (Array.isArray(body.owed_stops)) updateOwed(body.owed_stops);
              else withdraw.disabled = false;
            }).catch(() => { withdraw.disabled = false; });
          });
          item.append(withdraw);
        }
        listNode.append(item);
      }
      owedArea.replaceChildren(...(latest.size ? [make("h3", "", "Owed STOP ALL"), listNode] : []));
    }

    function line(one) {
      const item = make("li", "stop-row is-" + one.outcome);
      const head = make("div");
      head.append(make("b", "", one.port || "A board"),
        make("span", "", (one.firmware ? " (" + one.firmware + ")" : "") + ": " + one.label));
      if (one.mark) head.append(make("span", "chip", one.mark));
      item.append(head, make("p", "", one.says));
      if (one.words) item.append(make("p", "stop-words", one.words));
      return item;
    }

    function render(entry, result) {
      const body = [make("h3", "", entry.title), make("p", "stop-headline", result.headline)];
      if (result.note) body.push(make("p", "", result.note));
      if (result.counts) body.push(make("p", "stop-counts", result.counts));
      if (result.rows.length) {
        const table = make("ul", "stop-rows");
        table.append(...result.rows.map(line));
        body.push(table);
      }
      entry.node.replaceChildren(...body);
      status.textContent = entry.title + ". " + result.headline;
    }

    function show(entry, result) {
      entry.result = result;
      render(entry, result);
      if (result.owed) updateOwed(result.owed);
    }

    function press() {
      const entry = { title: "Pressed at " + clock(deps.now()), node: make("article", "stop-press") };
      entry.node.append(make("h3", "", entry.title),
        make("p", "stop-headline", "Sending STOP ALL. No answer yet."));
      kept.unshift(entry);
      while (kept.length > KEPT) {
        const oldest = kept.findLastIndex(old => old.result);
        if (oldest < 0) break;
        kept.splice(oldest, 1);
      }
      presses.replaceChildren(...kept.map(old => old.node));
      panel.hidden = false;
      status.textContent = entry.title + ". Sending STOP ALL.";
      let request;
      try {
        request = deps.fetch(PATH, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf() },
          body: JSON.stringify({ verb: "stop_all" }),
        });
      } catch (failure) {
        request = Promise.reject(failure);
      }
      return Promise.resolve(request)
        .then(response => Promise.resolve(response.json()).then(
          body => account(response.status, body), () => account(response.status, null)))
        .catch(() => account(0, null))
        .then(result => show(entry, result));
    }

    button.addEventListener("click", press);
    hide.addEventListener("click", () => { panel.hidden = true; });
    return { press };
  }

  return { OUTCOMES, SKIPS, APP_WORK, outcome, rows, counts, headline, account, mount };
});
