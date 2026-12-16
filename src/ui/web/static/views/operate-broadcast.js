window.CCViews = window.CCViews || {};
window.CCViews["operate-broadcast"] = function (ctx) {
  "use strict";
  const { postJSON, whenFirstShown } = ctx;

  /* Named intents require a preview for the checked devices. It lists
   * each board's lines and explains any omissions.
   *
   * Send only the plan the user reviewed. If the server reports a
   * change, show the replacement and wait for another press. STOP ALL
   * is exempt from preview and must always remain available.
   *
   * For both named intents and typed lines, "Sent" confirms a write.
   * It tells us nothing about what the board did with the line.
   *
   * Opening the tab triggers the first read.
   */
  const LIST = "/api/broadcast/intents";
  const SEND = "/api/broadcast/intent";
  const STOP = "stop_all";
  // Pending sends must survive the history limit.
  const KEPT = 6;
  const NOTHING = "Nothing was sent to any board.";
  const NO_ANSWER = "The app gave no answer this page can read. It is not known whether the intent was sent.";
  const NO_ANSWER_TYPED = "The app gave no answer this page can read. It is not known whether the line was sent.";
  const OUTDATED = "The checked devices changed since this list was read. Press Look again.";
  const STOP_HERE = "From this page STOP ALL goes to the checked devices only. The STOP ALL button in the " +
    "top bar goes to every connected board.";
  const SCANS_LEFT = "This app's network scans were not asked to stop. The STOP ALL button in the top bar " +
    "stops them too.";
  const HELD = "the app cannot tell whether this board is at its Dead Man's Switch prompt, so nothing would be " +
    "written to it.";

  // Keep labels and count names consistent with stop_all.js, which
  // handles STOP ALL separately. Each entry also explains how much
  // the server knows about delivery to that board.
  const OUTCOMES = {
    sent: ["Sent", "sent",
      "Every line was written to this board. The app cannot tell from that what the board did with it."],
    partly: ["Partly written", "partly written", ""],
    failed: ["Failed", "failed", "Nothing was written to this board."],
    unknown: ["Not known", "not known", "The app cannot tell whether a line reached this board."],
    skipped: ["Skipped", "skipped", "Nothing was sent to this board."],
  };
  // Why a board was skipped, by the kind the app gives.
  const SKIPS = {
    unsupported: ["Skipped, no line for this intent",
      "The app has no line of this intent for this firmware. Nothing was sent."],
    firmware_unknown: ["Skipped, firmware not known",
      "The app has no firmware name for this board, so it has no line to send."],
    flashing: ["Skipped, being flashed", "A flash holds this port. Nothing was sent."],
    not_connected: ["Skipped, not connected", "This board has no live connection. Nothing was sent."],
    busy: ["Skipped, running another action", "Another action held this port. Nothing was sent."],
  };

  const text = value => (typeof value === "string" ? value.trim() : "");
  const count = value => (Number.isInteger(value) && value >= 0 ? value : 0);
  const list = value => (Array.isArray(value) ? value.filter(item => item && typeof item === "object") : []);
  const strings = value => (Array.isArray(value) ? value.filter(item => typeof item === "string") : []);
  const many = number => number + (number === 1 ? " board" : " boards");
  const samePorts = (one, other) => one.length === other.length && one.every(port => other.includes(port));
  const two = number => String(number).padStart(2, "0");
  const clock = at => two(at.getHours()) + ":" + two(at.getMinutes()) + ":" + two(at.getSeconds());

  // An unfamiliar status cannot establish delivery.
  function outcome(result) {
    if (result.status === "failed") return count(result.written) > 0 ? "partly" : "failed";
    return ["sent", "unknown", "skipped"].includes(result.status) ? result.status : "unknown";
  }

  // Preserve the server's explanation for this board.
  function row(source, key, words) {
    let [label, , says] = OUTCOMES[key];
    if (key === "skipped" && Object.hasOwn(SKIPS, source.kind)) [label, says] = SKIPS[source.kind];
    if (key === "partly") {
      says = count(source.written) + " of " + count(source.of) + " lines were written. The rest were not.";
    }
    return { port: text(source.port), firmware: text(source.firmware), outcome: key, label, says, mark: "",
      words: text(words) };
  }

  function tally(shown) {
    const by = {};
    for (const one of shown) by[one.outcome] = (by[one.outcome] || 0) + 1;
    return by;
  }

  // Count each board under its own reported outcome.
  function counts(shown) {
    const by = tally(shown);
    const parts = Object.keys(OUTCOMES).filter(key => by[key]).map(key => by[key] + " " + OUTCOMES[key][1]);
    return parts.length ? many(shown.length) + ": " + parts.join(", ") + "." : "";
  }

  function headline(shown) {
    const by = tally(shown);
    const sent = by.sent || 0;
    if (!sent && !by.partly) {
      return by.unknown ? "The app cannot tell whether a line reached any board." : NOTHING;
    }
    if (sent === shown.length) {
      return "Every line was written to " + (sent === 1 ? "the one board" : "all " + sent + " boards") +
        " listed. The app cannot tell from that what a board did with it.";
    }
    return "Every line was written to " + sent + " of " + many(shown.length) + " listed.";
  }

  // Only a refusal confirms that nothing was sent. A lost or malformed
  // reply can follow a successful write. Leave the outcome unknown
  // unless the HTTP status and response body establish it.
  function account(status, body) {
    const said = body && typeof body === "object" && !Array.isArray(body) ? body : {};
    if (status === 200 && Array.isArray(said.results)) {
      const shown = list(said.results).map(result => row(result, outcome(result), result.detail))
        .concat(list(said.skipped_boards).map(board => row(board, "skipped", board.reason)));
      return { headline: headline(shown), counts: counts(shown), note: "", rows: shown };
    }
    if (status === 409) {
      const shown = list(said.skipped).map(board => row(board, "skipped", board.reason));
      return { headline: NOTHING, counts: counts(shown), note: text(said.error), rows: shown };
    }
    if ([400, 401, 403, 429, 503].includes(status)) {
      const asked = said.needs_confirm === true ? " Check authorized use, then press Send intent again." : "";
      return { headline: NOTHING, counts: "", rows: [],
        note: (text(said.error) || "The app refused the request (" + status + ").") + asked };
    }
    return { headline: NO_ANSWER, counts: "", note: "", rows: [] };
  }

  // Preserve result order and keep the lines with their board. A partial
  // write can leave some lines sent and others unsent. Mark uncertain
  // writes separately so they aren't mistaken for failures.
  function withLines(told, body) {
    const results = list(body && body.results);
    told.rows.forEach((one, at) => {
      const result = results[at] || {};
      const lines = strings(result.lines);
      const went = one.outcome === "sent" ? lines.length : Math.min(count(result.written), lines.length);
      one.written = lines.slice(0, went);
      one.rest = lines.slice(went);
    });
    return told;
  }

  function initBroadcast() {
    const part = id => document.getElementById(id);
    const devices = part("bc-devices"), consent = part("bc-consent");
    const choices = part("bc-intents"), planned = part("bc-plan"), intentSend = part("bc-intent-send"),
      lookAgain = part("bc-intent-look"), intentStatus = part("bc-intent-status"), presses = part("bc-intent-presses");
    const input = part("bc-input"), sendBtn = part("bc-send"), statusEl = part("bc-status"), resultsEl = part("bc-results");
    if (!devices || !sendBtn || !intentSend) return;

    function make(tag, className, words) {
      const node = document.createElement(tag);
      if (className) node.className = className;
      if (words) node.textContent = words;
      return node;
    }

    // Named intents and typed lines share one device selection.
    let boxes = [];
    let drawn = null;
    const checkedPorts = () => boxes.filter(box => box.checked).map(box => box.value);

    // Replacing unchanged checkboxes would steal focus on each poll.
    // When the list changes, keep the checks for ports still present.
    window.__bcSyncDevices = function (devs) {
      const connected = (devs || []).filter(d => d.connected)
        .map(d => [String(d.port), String(d.firmware || d.name || "device")]);
      const key = JSON.stringify(connected);
      if (key === drawn) return;
      drawn = key;
      const ticked = checkedPorts();
      boxes = [];
      if (!connected.length) {
        devices.replaceChildren(make("span", "dim bc-none", "no connected devices — connect some in DEVICE ▸ Dashboard"));
      } else {
        devices.replaceChildren(...connected.map(([port, name]) => {
          const box = make("input");
          box.type = "checkbox";
          box.value = port;
          box.checked = ticked.includes(port);
          box.addEventListener("change", () => readList());
          boxes.push(box);
          const label = make("label", "chip");
          label.append(box, make("span", "", port + " — " + name));
          return label;
        }));
      }
      showPlan();
    };

    // A plan is valid only for the ports it was prepared for.
    let names = [];      // keep the choices while refreshing the plan
    let listed = null;   // { ports, intents } for the current selection
    let unread = "";     // server explanation when no plan is available
    let chosen = "";     // verb chosen across list refreshes
    let reads = 0;       // ignore out-of-order replies
    let sending = false; // STOP ALL bypasses this flag
    const kept = [];

    function say(words, wrong) {
      intentStatus.textContent = words || "";
      intentStatus.className = "footnote" + (wrong ? " bc-wrong" : "");
    }

    // Status zero means we have no HTTP reply. A response with unreadable
    // JSON still has a status that can help distinguish a refusal.
    function ask(path, fields) {
      const options = { credentials: "same-origin", headers: { "X-CSRF-Token": window.CSRF_TOKEN || "" } };
      if (fields) {
        options.method = "POST";
        options.headers["Content-Type"] = "application/json";
        options.body = JSON.stringify(fields);
      }
      let request;
      try {
        request = window.fetch(path, options);
      } catch (failure) {
        request = Promise.reject(failure);
      }
      return Promise.resolve(request)
        .then(response => Promise.resolve(response.json()).then(
          body => ({ status: response.status, body }), () => ({ status: response.status, body: null })))
        .catch(() => ({ status: 0, body: null }));
    }

    // A saved verb alone cannot authorize a plan for a new selection.
    function current() {
      if (!listed || !samePorts(listed.ports, checkedPorts())) return undefined;
      return listed.intents.find(one => one.verb === chosen);
    }

    function showChoices() {
      const nodes = [make("legend", "", "Intent")];
      if (!names.length) nodes.push(make("span", "dim", "The app gave no list of intents. Press Look again."));
      for (const intent of names) {
        const radio = make("input");
        radio.type = "radio";
        radio.name = "bc-intent";
        radio.value = intent.verb;
        radio.checked = intent.verb === chosen;
        radio.addEventListener("change", () => {
          if (!radio.checked) return;
          chosen = intent.verb;
          showPlan();
        });
        const plan = intent.plan && typeof intent.plan === "object" ? intent.plan : {};
        const transmits = intent.category === "attack" || text(plan.danger) !== "";
        const label = make("label", "chip" + (transmits ? " bc-transmits" : ""));
        label.append(radio, make("span", "", text(intent.label) + (transmits ? " (transmits)" : "")));
        nodes.push(label);
      }
      choices.replaceChildren(...nodes);
    }

    function boardList(boards, words) {
      const node = make("ul");
      node.append(...boards.map(board => {
        const item = make("li");
        item.append(make("b", "", text(board.port) || "A board"),
          make("span", "", (text(board.firmware) ? " (" + text(board.firmware) + ")" : "") + ": " + words(board)));
        return item;
      }));
      return node;
    }

    // Include skipped boards and their reasons in the preview so the
    // user can see who would receive each line before sending.
    function planParts(intent) {
      const plan = intent.plan && typeof intent.plan === "object" ? intent.plan : {};
      const stop = intent.verb === STOP;
      const out = list(intent.skipped_boards), held = strings(intent.held_ports);
      const boards = list(plan.boards).filter(board => !held.includes(board.port));
      const back = list(plan.boards).filter(board => held.includes(board.port));
      // Any other intent goes to no board while one of them waits at its prompt.
      const gated = stop ? [] : out.filter(board => board.kind === "at_gate").map(board => text(board.port));
      const parts = [make("h5", "", text(intent.label))];
      if (text(intent.description)) parts.push(make("p", "", text(intent.description)));
      if (text(plan.words)) parts.push(make("p", "bc-warn", text(plan.words)));
      if (stop) parts.push(make("p", "", STOP_HERE));
      if (gated.length) {
        parts.push(make("p", "bc-warn", gated.join(", ") + " is waiting at its Dead Man's Switch prompt. While it " +
          "is checked, this intent is sent to no board. Unlock it or uncheck it."));
      }
      parts.push(make("p", "", !boards.length ? "No checked device would be sent anything."
        : gated.length ? "Once no checked device is at its prompt, would be sent (" + boards.length + "):"
          : "Would be sent (" + boards.length + "):"));
      if (boards.length) parts.push(boardList(boards, board => strings(board.lines).join(", then ")));
      if (back.length) parts.push(make("p", "", "Held back (" + back.length + "):"), boardList(back, () => HELD));
      if (out.length) {
        parts.push(make("p", "", "Left out (" + out.length + "):"), boardList(out, board => text(board.reason)));
      }
      return parts;
    }

    function showPlan() {
      const intent = current();
      let parts;
      if (!listed) parts = unread ? [make("p", "", unread)] : [];
      else if (!samePorts(listed.ports, checkedPorts())) parts = [make("p", "", OUTDATED)];
      else if (!listed.ports.length) parts = [make("p", "", "Check at least one device to see what it would be sent.")];
      else if (!intent) parts = [make("p", "", "Choose an intent to see what each checked device would be sent.")];
      else parts = planParts(intent);
      planned.replaceChildren(...parts);
    }

    // A quiet refresh updates the plan without overwriting the
    // outcome of the last press in the status line.
    function readList(quiet) {
      const ports = checkedPorts();
      const mine = ++reads;
      listed = null;
      unread = "";
      showPlan();
      if (!quiet) say("Reading what each checked device would be sent…");
      return ask(LIST + (ports.length ? "?ports=" + ports.map(encodeURIComponent).join(",") : ""))
        .then(({ status, body }) => {
          if (mine !== reads) return;
          if (status === 200 && Array.isArray(body)) {
            names = list(body).filter(one => text(one.verb) && text(one.label));
            listed = { ports, intents: names };
            if (!names.some(one => one.verb === chosen)) chosen = "";
            if (!quiet) say("");
          } else {
            unread = (body && text(body.error)) || "The app gave no list of intents this page can read (" + status + ").";
            say(unread, true);
          }
          showChoices();
          showPlan();
        });
    }

    function line(one) {
      const item = make("li", "bc-row is-" + one.outcome);
      const head = make("div");
      head.append(make("b", "", one.port || "A board"),
        make("span", "", (one.firmware ? " (" + one.firmware + ")" : "") + ": " + one.label));
      if (one.mark) head.append(make("span", "chip", one.mark));
      item.append(head, make("p", "", one.says));
      if (one.written.length) item.append(make("p", "mono", "Written: " + one.written.join(", then ")));
      if (one.rest.length) {
        item.append(make("p", "mono", (one.outcome === "unknown" ? "Not known: " : "Not written: ") + one.rest.join(", then ")));
      }
      if (one.words) item.append(make("p", "bc-words", one.words));
      return item;
    }

    function show(entry, told) {
      entry.answered = true;
      const body = [make("h5", "", entry.title), make("p", "bc-headline", told.headline)];
      if (told.note) body.push(make("p", "", told.note));
      if (told.counts) body.push(make("p", "bc-counts", told.counts));
      if (told.rows.length) {
        const rows = make("ul", "bc-rows");
        rows.append(...told.rows.map(line));
        body.push(rows);
      }
      entry.node.replaceChildren(...body);
      say(entry.title + ". " + told.headline + (told.note ? " " + told.note : ""));
    }

    function sendIntent() {
      const choice = names.find(one => one.verb === chosen);
      if (!choice) { say("Choose an intent first. Nothing was sent.", true); return undefined; }
      const stop = chosen === STOP;
      const ports = checkedPorts();
      if (!ports.length) {
        say("No device is checked, so nothing was sent." + (stop ? " The STOP ALL button in the top bar goes to " +
          "every connected board." : ""), true);
        return undefined;
      }
      let fields = { verb: STOP, ports };
      if (!stop) {
        const intent = current();
        if (!intent) {
          say("What would be sent is not shown for the checked devices. Nothing was sent. Press Look again.", true);
          return undefined;
        }
        if (sending) { say("The last intent is still being sent. This press sent nothing.", true); return undefined; }
        sending = true;
        fields = { verb: chosen, signature: intent.signature, ports: listed.ports, consent: consent.checked === true };
      }
      const entry = { title: text(choice.label) + ", pressed at " + clock(new Date()),
        node: make("article", "bc-press"), answered: false };
      entry.node.append(make("h5", "", entry.title), make("p", "bc-headline", "Sending. No answer yet."));
      kept.unshift(entry);
      while (kept.length > KEPT) {
        const oldest = kept.findLastIndex(old => old.answered);
        if (oldest < 0) break;
        kept.splice(oldest, 1);
      }
      presses.replaceChildren(...kept.map(old => old.node));
      say(entry.title + ". Sending.");
      return ask(SEND, fields).then(({ status, body }) => {
        if (!stop) sending = false;
        const told = stop ? window.CCStopAll.account(status, body) : account(status, body);
        if (stop) told.note = (told.note ? told.note + " " : "") + SCANS_LEFT;
        if (status === 409) {
          told.note = (told.note ? told.note + " " : "") + "What each checked device would be sent is read again " +
            "above. Nothing is sent until Send intent is pressed again.";
        }
        show(entry, withLines(told, status === 200 ? body : null));
        // The app refused this press for how things stand now, so the list that was shown is old.
        if (status === 409) return readList(true);
        return undefined;
      });
    }

    intentSend.addEventListener("click", sendIntent);
    lookAgain.addEventListener("click", () => readList());
    whenFirstShown(part("subpanel-operate-broadcast"), () => readList());

    // A typed line has no named intent to preview.
    function setStatus(t, err) {
      if (!statusEl) return;
      statusEl.textContent = t || "";
      statusEl.style.color = err ? "var(--red)" : "var(--dim)";
    }

    // Keep uncertain writes distinct from failures. Only rows without
    // either a sent or an unknown outcome count as failed.
    function typedRow(result) {
      const state = result.status === "sent" ? "sent" : result.status == null ? "failed" : "not known";
      const words = text(state === "sent" ? result.note : result.error);
      const item = make("tr");
      item.append(make("td", "mono", text(result.port)),
        make("td", { sent: "con", failed: "off" }[state] || "bc-unsure", state + (words ? ": " + words : "")));
      return item;
    }

    sendBtn.addEventListener("click", function () {
      var cmd = (input.value || "").trim();
      var ports = checkedPorts();
      if (!cmd) { setStatus("type a command to broadcast", true); return; }
      if (!ports.length) { setStatus("check at least one device", true); return; }
      if (!window.confirm("Broadcast to " + ports.length + " device(s):\n\n" + cmd + "\n\nProceed?")) return;
      setStatus("broadcasting to " + ports.length + " device(s)…");
      if (resultsEl) resultsEl.replaceChildren();
      postJSON("/api/broadcast", { command: cmd, ports: ports, consent: !!(consent && consent.checked) })
        .then(function (r) {
          setStatus("sent to " + r.sent + (r.unknown ? " · not known " + r.unknown : "") + " · failed " + r.failed +
            (r.offensive ? " · flagged transmitting" : ""));
          if (resultsEl) resultsEl.replaceChildren(...list(r.results).map(typedRow));
        })
        .catch(function (err) {
          // postJSON reports refusals by server error text or HTTP status.
          // Both establish that nothing went out. Other failures can follow
          // a write, so leave delivery unknown.
          if (typeof err === "string") setStatus(err, true);
          else if (Number.isInteger(err) && err >= 400 && err < 500) setStatus("broadcast refused (" + err + ")", true);
          else setStatus(NO_ANSWER_TYPED, true);
        });
    });
    if (input) input.addEventListener("keydown", function (e) { if (e.key === "Enter") sendBtn.click(); });
  }
  initBroadcast();
};
