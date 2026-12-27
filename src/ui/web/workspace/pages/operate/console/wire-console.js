(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WorkspaceRoutes.registerExtension("console", "wire-console", api.mount);
})(globalThis, function () {
  "use strict";

  const READ = "console.reading";
  const CATALOG = "console.commands";
  const KEEP = 100;
  const REPLIES = 500;

  function mount(root, initial) {
    const doc = root.ownerDocument;
    const adapter = initial.live;
    const door = adapter?.door;
    let context = initial;
    let board = null;
    let stream = "";
    let detach = null;
    let pending = false;
    let held = null;
    let closed = false;
    let entry = null;
    let removed = 0;
    let catalog = [];
    const history = [];
    let back = 0;

    function add(parent, tag, text, style) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (style) node.className = style;
      parent.append(node);
      return node;
    }

    function button(parent, text, click) {
      const node = add(parent, "button", text);
      node.type = "button";
      node.addEventListener("click", click);
      return node;
    }

    function off(node, why) {
      node.disabled = !!why;
      node.title = why || "";
    }

    root.className = "wire-console";
    const head = add(root, "div", null, "dock-line");
    const name = add(head, "strong", "No board chosen");
    const link = add(head, "span", "", "ws-secondary");
    link.setAttribute("role", "status");

    const commands = add(root, "section", null, "console-commands");
    commands.setAttribute("aria-label", "Board commands");
    const tools = add(commands, "div", null, "dock-line");
    const load = button(tools, "Load the board's commands", () => loadCatalog());
    const filter = add(tools, "input");
    filter.type = "search";
    filter.placeholder = "Filter commands";
    filter.setAttribute("aria-label", "Filter commands");
    filter.addEventListener("input", () => table());
    const catalogNote = add(commands, "p", "", "ws-secondary");
    const grid = add(commands, "table", null, "console-table");
    grid.setAttribute("aria-label", "Commands of the board");
    grid.hidden = true;

    const transcript = add(root, "section", null, "console-transcript");
    transcript.setAttribute("role", "log");
    transcript.setAttribute("aria-label", "Console transcript");
    const trimmed = add(root, "p", "", "ws-warning");
    trimmed.hidden = true;

    const form = add(root, "div", null, "dock-line ws-command");
    const input = add(form, "input");
    input.autocomplete = "off";
    input.spellcheck = false;
    input.setAttribute("aria-label", "Command for the board");
    input.placeholder = "Type a command. Up and Down recall earlier ones.";
    const send = button(form, "Send", () => submit());
    const status = add(root, "p", "", "console-status");
    status.setAttribute("role", "status");
    const review = add(root, "div", null, "dock-review");
    review.hidden = true;
    const words = add(review, "pre", "", "ws-warning");
    const proceed = button(review, "", () => go());
    function cancelReview() {
      if (!held) return;
      settle(held.entry, "Not sent", "Not sent. Cancelled.");
      held = null;
      review.hidden = true;
      status.textContent = "Not sent. Cancelled.";
      draw();
    }
    button(review, "Cancel", cancelReview);

    function why() {
      return pending ? "Waiting for the reply." : !board ? "Choose a board in the device picker."
        : !board.connected ? "Connect " + board.port + " in Inventory first."
        : board.gated ? board.port + " is at its Dead Man's Switch prompt." : "";
    }

    function draw() {
      name.textContent = board ? board.label || board.port : "No board chosen";
      link.textContent = [board ? board.link || "Link unknown" : "Choose a board in the device picker.",
        board && stream].filter(Boolean).join(" · ");
      const blocked = why();
      off(load, blocked || context.registry.reason(CATALOG, context));
      off(input, !board || pending ? blocked : "");
      off(send, blocked || (!input.value.trim() && "Type a command."));
      trimmed.hidden = !removed;
      trimmed.textContent = removed + " older commands removed from the transcript.";
    }

    // A group for each command typed. Its badge says what became of it, and only a line the
    // app confirms written is "Sent". The board's lines that arrive after a send are filed
    // under it.
    function group(command, label) {
      const node = add(transcript, "article", null, "console-entry");
      const top = add(node, "div", null, "dock-line");
      const badge = command == null ? null : add(top, "span", "Typed", "dock-badge");
      if (command == null) add(top, "span", "Before the first command", "ws-secondary");
      else add(top, "code", command, "ws-data");
      if (label) add(top, "span", label, "ws-secondary");
      const outcome = add(top, "span", "");
      outcome.setAttribute("role", "status");
      const replies = add(node, "div", null, "console-replies");
      const lost = add(node, "p", "", "ws-warning");
      lost.hidden = true;
      while (transcript.childElementCount > KEEP) {
        transcript.firstElementChild.remove();
        removed++;
      }
      node.scrollIntoView?.({block: "nearest"});
      return {node, badge, outcome, replies, lost, dropped: 0};
    }

    function settle(target, badge, said, warn = true) {
      target.badge.textContent = badge;
      target.outcome.textContent = said;
      target.outcome.className = warn ? "ws-warning" : "";
    }

    function reply({kind, text}) {
      const target = entry || (entry = group(null, ""));
      if (target.replies.childElementCount >= REPLIES) {
        target.dropped++;
        target.lost.hidden = false;
        target.lost.textContent = target.dropped + " more lines not shown under this command.";
        return;
      }
      const line = add(target.replies, "div", null, kind === "line" ? "console-line" : "ws-warning");
      if (kind !== "line") add(line, "span", "Notice", "dock-badge");
      add(line, "span", text, "ws-data");
    }

    function adopt(state) {
      const port = board?.port;
      board = state.board;
      stream = state.stream;
      if (board?.port !== port) {
        detach?.();
        detach = board ? adapter.subscribe(board.port, reply) : null;
        entry = null;
        // A review held for the board left behind is never sent.
        if (held) settle(held.entry, "Not sent", "Not sent. The board changed.");
        held = null;
        review.hidden = true;
        catalog = [];
        table();
        catalogNote.textContent = board ? "" : "Choose a board in the device picker.";
      }
      draw();
    }

    function table() {
      const needle = filter.value.trim().toLowerCase();
      const rows = catalog.filter(item => !needle ||
        [item.command, item.category, item.description, item.label].join(" ").toLowerCase().includes(needle));
      grid.replaceChildren();
      grid.hidden = !catalog.length;
      if (!catalog.length) return;
      const headRow = add(add(grid, "thead"), "tr");
      for (const title of ["Command", "Label", "Category", "Description", ""]) add(headRow, "th", title).scope = "col";
      const body = add(grid, "tbody");
      for (const item of rows) {
        const row = add(body, "tr");
        add(add(row, "th"), "code", item.command, "ws-data").parentElement.scope = "row";
        add(row, "td", item.label, item.label === "READ" ? "" : "ws-warning");
        add(row, "td", item.category);
        add(row, "td", item.description);
        const use = button(add(row, "td"), "Use", () => {
          input.value = item.command;
          input.focus();
          draw();
        });
        use.setAttribute("aria-label", "Use " + item.command);
      }
    }

    async function loadCatalog() {
      if (load.disabled) return;
      const current = context;
      const port = board.port;
      pending = true;
      draw();
      catalogNote.textContent = "Loading the commands of " + port + "…";
      try {
        const outcome = await current.attempt(CATALOG, {port});
        if (closed || board?.port !== port) return;
        const result = outcome.result;
        if (outcome.state === "done" && result?.kind === "consoleCatalog" && Array.isArray(result.commands)) {
          catalog = result.commands;
          catalogNote.textContent = catalog.length + " commands of " + (result.firmware || "this firmware") +
            ". Each label is how the app reads it before it is sent.";
          table();
        } else {
          catalogNote.textContent = door.refusal().replace(/^Not read\./, "Not loaded.");
        }
      } finally {
        if (!closed) {
          pending = false;
          draw();
        }
      }
    }

    async function submit() {
      if (send.disabled) return;
      const current = context;
      const command = input.value;
      const port = board.port;
      pending = true;
      held = null;
      review.hidden = true;
      draw();
      try {
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        const reading = await door.read(current, READ, port, command);
        if (closed) return;
        if (confirmation.aborted) {
          status.textContent = "Not sent. Cancelled.";
          return;
        }
        if (!reading) {
          status.textContent = door.refusal();
          return;
        }
        history.push(command);
        back = history.length;
        const label = door.label(reading);
        const target = group(command, label);
        if (board?.port !== port) {
          settle(target, "Not sent", "Not sent. The board changed while the line was read.");
          status.textContent = target.outcome.textContent;
          return;
        }
        if (reading.send.qualifiers.length) {
          held = {reading, entry: target};
          target.outcome.textContent = "Waiting for your review.";
          words.textContent = reading.words || "This command is labelled " + label + ".";
          proceed.textContent = "Review and send · " + label;
          review.hidden = false;
          status.textContent = "Labelled " + label + ". Nothing is sent until you review it.";
          proceed.focus();
          return;
        }
        await deliver(current, reading, target);
      } finally {
        if (!closed) {
          pending = false;
          draw();
        }
      }
    }

    async function go() {
      if (!held || pending) return;
      const {reading, entry: target} = held;
      held = null;
      review.hidden = true;
      pending = true;
      draw();
      try {
        await deliver(context, reading, target);
      } finally {
        if (!closed) {
          pending = false;
          draw();
        }
      }
    }

    async function deliver(current, reading, target) {
      target.outcome.textContent = "Sending…";
      const outcome = await door.send(current, reading);
      if (closed) return;
      const said = door.outcome(outcome, reading.port);
      settle(target, outcome.state === "done" ? "Sent" : outcome.state === "refused" ? "Not sent"
        : "Outcome unknown", said, outcome.state !== "done");
      status.textContent = said;
      // Lines after a send that may have reached the board are its replies, while the
      // transcript still follows that board.
      if (outcome.state !== "refused" && board?.port === reading.port) entry = target;
      if (outcome.state === "done" && input.value === reading.command) input.value = "";
    }

    input.addEventListener("input", draw);
    input.addEventListener("keydown", e => {
      if (e.isComposing || e.altKey || e.metaKey || e.ctrlKey) return;
      if (e.key === "Enter" && !e.repeat) submit();
      else if (e.key === "ArrowUp" && back > 0) input.value = history[--back];
      else if (e.key === "ArrowDown" && back < history.length) input.value = history[++back] ?? "";
      else return;
      e.preventDefault();
      draw();
    });

    if (!adapter) {
      status.textContent = "The board list is unavailable in this view.";
      off(send, status.textContent);
      off(load, status.textContent);
      return {update(next) { context = next; }, unmount() { root.replaceChildren(); }};
    }
    doc.addEventListener("cancelConfirmation", cancelReview);
    const stop = adapter.watch(adopt);
    return {
      update(next) {
        context = next;
        draw();
      },
      unmount() {
        closed = true;
        doc.removeEventListener("cancelConfirmation", cancelReview);
        stop();
        detach?.();
        root.replaceChildren();
      }
    };
  }

  return {version: 1, mount};
});
