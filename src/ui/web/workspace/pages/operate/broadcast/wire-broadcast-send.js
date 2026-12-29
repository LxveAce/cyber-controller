(function (root, factory) {
  "use strict";
  const api = factory(typeof module === "object" && module.exports
    ? require("../../../kit/tickets.js") : root.CCTickets);
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WorkspaceRoutes.registerExtension("broadcast", "wire-broadcast-send", api.mount);
})(globalThis, function (tickets) {
  "use strict";

  const PLAN = "broadcast.sendPlan";
  const STOP = "broadcast.stop";
  const INTENTS = ["broadcast.transmit", "broadcast.transmitLab", "broadcast.transmitIllegal"];
  const LINES = ["broadcast.line", "broadcast.lineLab", "broadcast.lineIllegal"];

  const label = send => [...send.dangerClass, ...send.qualifiers].join(" · ");

  // One row per checked board, in the order checked: what it would be sent, or why not.
  function planRows(intent, ports) {
    const boards = new Map(intent.plan.boards.map(board => [board.port, board]));
    const skipped = new Map(intent.skipped_boards.map(board => [board.port, board]));
    return ports.map(port => {
      const board = boards.get(port);
      if (board) {
        const held = intent.held_ports.includes(port);
        return { port, firmware: board.firmware, state: held ? "Held" : "Ready",
          detail: board.lines.join(" → ") };
      }
      const left = skipped.get(port);
      return { port, firmware: left?.firmware || "", state: "Skipped",
        detail: left?.reason || "Not in the plan. Plan again." };
    });
  }

  function blocked(intent, ports) {
    if (intent.skipped_boards.some(board => board.kind === "at_gate" && ports.includes(board.port))) {
      return "A checked board is at its safety gate. The whole send is blocked.";
    }
    return intent.ready ? "" : "No checked board is ready for this intent.";
  }

  // One receipt per board the send named, as the routes reported it.
  function receipts(result) {
    const rows = (Array.isArray(result?.results) ? result.results : []).map(row => ({
      port: row.port,
      status: row.status || (row.error ? "failed" : "unknown"),
      count: Number.isSafeInteger(row.of) && row.of ? row.written + " of " + row.of : "",
      detail: row.detail || row.error || row.note || ""
    }));
    for (const board of Array.isArray(result?.skipped_boards) ? result.skipped_boards : []) {
      rows.push({ port: board.port, status: "skipped", count: "", detail: board.reason || "" });
    }
    if (!result?.checkedStop) return rows;
    const byPort = new Map(rows.map(row => [row.port, row]));
    const owed = new Map(result.results.filter(row => row.status === "owed")
      .map(row => [row.port, row.owed_id]));
    for (const stop of result.owed_stops || []) {
      if (stop.state === "owed") owed.set(stop.port, stop.owed_id);
      else owed.delete(stop.port);
    }
    return result.ports.map(port => ({ ...byPort.get(port), owed: owed.get(port) }));
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    let snapshot = context;
    let plan = null;
    let planned = null;
    let asking = false;
    let closed = false;
    const boxes = new Map();
    const checkOrder = new Set();
    let press = 0;
    let pendingStops = 0;
    let keepStop = false;
    const stopEvents = new WeakMap();

    function add(parent, tag, text, name) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (name) node.className = name;
      parent.append(node);
      return node;
    }

    function control(parent, text, tag = "input") {
      const wrap = add(parent, "label", text + " ");
      return add(wrap, tag);
    }

    const panel = add(root, "section", null, "broadcast-send");
    panel.setAttribute("aria-label", "Send to checked boards");
    add(panel, "p", "Each send goes through the app's broadcast routes. STOP ALL stays in the frame.", "ws-secondary");
    const boardList = add(panel, "fieldset");
    add(boardList, "legend", "Boards");
    const look = add(panel, "button", "Plan for checked boards");
    const stop = add(panel, "button", "Stop checked devices · STOP");
    const choice = control(panel, "Intent", "select");
    const words = add(panel, "pre", "", "ws-warning");
    const planTable = add(panel, "table");
    const consent = control(panel, "Authorized use (arms transmitting commands)");
    consent.type = "checkbox";
    const send = add(panel, "button", "Send intent");
    const line = control(panel, "Typed line");
    line.setAttribute("spellcheck", "false");
    const broadcast = add(panel, "button", "Broadcast");
    for (const button of [look, stop, send, broadcast]) button.type = "button";
    send.className = broadcast.className = "ws-danger";
    const status = add(panel, "p", "");
    status.setAttribute("role", "status");
    const heading = add(panel, "h3", "Receipts");
    const receiptTable = add(panel, "table");
    const caution = add(panel, "p", "", "ws-warning");
    const earlier = add(panel, "div");
    const otherSend = add(panel, "div");

    const checked = () => [...boxes].filter(([, box]) => box.checked).map(([port]) => port);
    const key = ports => JSON.stringify(ports);

    function intent() {
      return plan?.intents.find(item => item.verb === choice.value) || null;
    }

    function unavailable(id) {
      return snapshot.registry?.reason?.(id, snapshot) || "";
    }

    const wantsTick = target => target.qualifiers.length > 0 && !consent.checked &&
      tickets.asks({ ...target, confirmation: "required" }, snapshot.capabilities);

    function sendReason() {
      const item = intent();
      const ports = checked();
      if (asking) return "Waiting for the last request.";
      if (!ports.length) return "Check at least one board.";
      if (!item || planned !== key(ports)) return "Plan again for the checked boards.";
      return blocked(item, ports) ||
        (wantsTick(item.send) ? "Check authorized use to review TX." : "") ||
        unavailable(item.send.id);
    }

    function lineReason() {
      if (asking) return "Waiting for the last request.";
      if (!checked().length) return "Check at least one board.";
      return line.value.trim() ? "" : "Type the line to broadcast.";
    }

    function table(node, columns, rows) {
      node.replaceChildren();
      const head = add(node, "tr");
      for (const [, title] of columns) add(head, "th", title);
      for (const row of rows) {
        const tr = add(node, "tr");
        for (const [name] of columns) add(tr, "td", row[name] == null ? "" : String(row[name]));
      }
    }

    function stopPorts() {
      for (const port of checkOrder) if (!boxes.get(port)?.checked) checkOrder.delete(port);
      for (const port of checked()) checkOrder.add(port);
      return [...checkOrder];
    }

    function publish() {
      const targets = stopPorts();
      const requests = snapshot.requests;
      if (!requests) return;
      if (targets.length) requests[STOP] = { ports: key(targets) };
      else delete requests[STOP];
      const ports = checked();
      requests[PLAN] = { ports: ports.length ? key(ports) : "", command: line.value };
      const item = intent();
      for (const id of INTENTS) {
        requests[id] = { verb: item?.verb || "", signature: item?.signature || "",
          ports: key(ports), consent: consent.checked };
      }
      for (const id of LINES) requests[id] = { command: line.value, ports: key(ports), consent: consent.checked };
    }

    function render() {
      const item = intent();
      const ports = checked();
      if (item && planned === key(ports)) {
        words.textContent = item.plan.words || "";
        table(planTable, [["port", "Board"], ["firmware", "Firmware"], ["state", "State"],
          ["detail", "Lines or reason"]], planRows(item, ports));
        send.textContent = "Send intent · " + label(item.send);
      } else {
        words.textContent = "";
        planTable.replaceChildren();
        send.textContent = "Send intent";
      }
      const why = sendReason();
      send.disabled = Boolean(why);
      send.title = why;
      const lineWhy = lineReason();
      broadcast.disabled = Boolean(lineWhy);
      broadcast.title = lineWhy;
      look.disabled = asking || Boolean(unavailable(PLAN));
      stop.title = ports.length ? unavailable(STOP) : "Check at least one board.";
      stop.disabled = Boolean(stop.title);
      publish();
    }

    function boardsFrom(list) {
      const before = new Set(checked());
      boxes.clear();
      boardList.replaceChildren();
      add(boardList, "legend", "Boards");
      for (const board of list) {
        const box = control(boardList, board.port + " · " + (board.firmware || "Unknown firmware") +
          (board.connected ? "" : " · not connected"));
        box.type = "checkbox";
        box.checked = before.has(board.port);
        box.addEventListener("change", render);
        boxes.set(board.port, box);
      }
    }

    function adopt(result) {
      if (!Array.isArray(result?.intents) || !Array.isArray(result.boards)) return;
      boardsFrom(result.boards);
      plan = result;
      planned = result.ports ? key(result.ports) : null;
      const current = choice.value;
      choice.replaceChildren();
      for (const item of result.intents) {
        add(choice, "option", item.label + " · " + label(item.send)).value = item.verb;
      }
      if (result.intents.some(item => item.verb === current)) choice.value = current;
      render();
    }

    function sendMessage(text) {
      (keepStop ? otherSend : status).textContent = text;
    }

    function said(prefix) {
      const text = doc.getElementById("command-announcement")?.textContent || "";
      sendMessage(prefix + (text ? " " + text : ""));
    }

    function show(result, what, separate) {
      if (!result.checkedStop) {
        otherSend.replaceChildren();
        if (keepStop) separate = otherSend;
        else heading.textContent = "Receipts";
      }
      const rows = receipts(result);
      const columns = [["port", "Board"], ["status", "Receipt"], ["count", "Lines written"],
        ["detail", "Detail"]];
      if (result.checkedStop) columns.push(["owed", "Owed stop ID"]);
      const message = separate ? add(separate, "p") : status;
      table(separate ? add(separate, "table") : receiptTable, columns, rows);
      const note = separate ? add(separate, "p", "", "ws-warning") : caution;
      note.textContent = result.checkedStop ? "A write does not confirm a stop." : "";
      if (result.checkedStop) {
        message.textContent = result.error || "Stop checked devices · " + rows.length + " board receipts.";
        return;
      }
      message.textContent = what + " · " + rows.length + " board receipts." +
        (rows.length ? " Check each board in Receipts before sending again." : " Check the log before sending again.");
    }

    async function ask(id, data) {
      asking = true;
      render();
      try {
        return await snapshot.attempt(id, data);
      } finally {
        asking = false;
        if (!closed) render();
      }
    }

    // Only a refusal is "Not sent". A send whose reply was lost may have transmitted.
    function sent(outcome, what) {
      if (outcome.state === "done") show(outcome.result, what);
      else if (outcome.state === "refused") said("Not sent.");
      else sendMessage("Outcome unknown. It may have transmitted. Check the log before sending again.");
    }

    async function lookAgain() {
      const ports = checked();
      const { result } = await ask(PLAN, { ports: ports.length ? key(ports) : "",
        command: line.value });
      if (closed) return null;
      if (result) adopt(result);
      else said("Could not plan.");
      return result;
    }

    async function stopChecked() {
      const ports = stopPorts();
      if (!ports.length || unavailable(STOP)) return;
      const number = ++press;
      pendingStops++;
      keepStop = true;
      heading.textContent = "Stop " + number + " · " + ports.join(", ");
      receiptTable.replaceChildren();
      caution.textContent = "";
      earlier.replaceChildren();
      otherSend.replaceChildren();
      status.textContent = "Stop requested. Waiting for receipts.";
      const outcome = await snapshot.attempt(STOP, { ports: key(ports) });
      pendingStops--;
      if (closed) return;
      const separate = number !== press ? add(earlier, "section") : null;
      if (separate) add(separate, "h4", "Earlier stop " + number + " · " + ports.join(", "));
      if (outcome.state === "done") {
        // The shell announces the same result object before resolving the button's attempt.
        stopEvents.get(outcome.result)?.replaceChildren();
        stopEvents.set(outcome.result, null);
        if (!separate) keepStop = false;
        show(outcome.result, "", separate);
      } else {
        const message = separate ? add(separate, "p") : status;
        message.textContent = outcome.state === "refused"
          ? ("Not stopped. " + (outcome.reason || "")).trim()
          : "Stop unconfirmed. Check each board.";
      }
    }

    async function sendIntent() {
      if (sendReason()) return;
      const item = intent();
      const outcome = await ask(item.send.id, { verb: item.verb, signature: item.signature,
        ports: key(checked()), consent: consent.checked });
      if (!closed) sent(outcome, item.label);
    }

    async function sendLine() {
      if (lineReason()) return;
      const ports = checked();
      const command = line.value;
      const confirmation = WorkspaceRoutes.confirmationSignal(doc);
      const result = await lookAgain();
      if (closed) return;
      if (confirmation.aborted) {
        (keepStop || caution.textContent ? otherSend : status).textContent = "Not sent. Cancelled.";
        return;
      }
      if (!result?.line) return;
      const target = result.line.send;
      if (wantsTick(target)) {
        sendMessage("This line is " + label(target) + " on a checked board. " +
          "Check authorized use to review it.");
        return;
      }
      const outcome = await ask(target.id, { command, ports: key(ports), consent: consent.checked });
      if (!closed) sent(outcome, "Typed line · " + label(target));
    }

    // Plans and sends made from the menu arrive as results of the page. STOP ALL's receipts
    // belong to STOP ALL, not to this panel.
    function heard(event) {
      const result = event.detail;
      if (Array.isArray(result?.intents)) adopt(result);
      else if (result?.checkedStop) {
        if (stopEvents.has(result)) return;
        if (pendingStops || keepStop) {
          const section = add(earlier, "div");
          add(section, "h4", "Other checked stop");
          show(result, "", section);
          if (pendingStops) stopEvents.set(result, section);
        } else {
          heading.textContent = "Checked stop receipts";
          show(result);
        }
      } else if (Array.isArray(result?.results) && result.verb !== "stop_all") {
        show(result, "Last send");
      }
    }

    look.addEventListener("click", lookAgain);
    stop.addEventListener("click", stopChecked);
    send.addEventListener("click", sendIntent);
    broadcast.addEventListener("click", sendLine);
    choice.addEventListener("change", render);
    consent.addEventListener("change", render);
    line.addEventListener("input", render);
    const page = doc.getElementById("document");
    page?.addEventListener("result", heard);
    // No request at mount: the shell keeps one request live at a time, and a panel that asks
    // on its own would void another panel's request or an open review.
    status.textContent = "Select Plan for checked boards to list the boards.";
    render();

    return {
      update(next) {
        snapshot = next;
        render();
      },
      unmount() {
        closed = true;
        if (snapshot.requests) delete snapshot.requests[STOP];
        page?.removeEventListener("result", heard);
        root.replaceChildren();
      }
    };
  }

  return Object.freeze({ planRows, blocked, receipts, mount, PLAN, INTENTS, LINES });
});
