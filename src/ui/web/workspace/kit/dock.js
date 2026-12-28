(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCDock = factory();
})(globalThis, function () {
  "use strict";

  const labels = { log: "Log", tasks: "Tasks", alerts: "Alerts", terminal: "Terminal" };
  const links = { connected: "Connected", stale: "Stale", lost: "Link lost", closed: "Shell closed" };

  function add(parent, tag, text = "", className = "") {
    const el = parent.ownerDocument.createElement(tag);
    el.className = className;
    el.textContent = text;
    parent.append(el);
    return el;
  }

  function button(parent, label, click) {
    const el = add(parent, "button", label);
    el.type = "button";
    el.onclick = click;
    return el;
  }

  function disable(el, reason) {
    el.disabled = !!reason;
    el.title = reason || "";
    el.setAttribute("aria-description", el.title);
  }

  function identity({ documentId, revision }) {
    return { documentId, revision };
  }

  function newer(next, snapshot) {
    return next.documentId === snapshot.documentId && Number.isSafeInteger(next.revision)
      && next.revision > snapshot.revision;
  }

  function runOutput(streams, runId) {
    const output = streams?.find(stream => stream.runId === runId);
    if (runId && output?.frames.every(f => ["stdout", "stderr", "serial"].includes(f.channel))) {
      return output;
    }
  }

  function mountRaw(root, context) {
    const { runId, save, emit } = context;
    const panel = add(root, "section", "", "ws-output");
    const tools = add(panel, "div", "", "dock-line");
    add(tools, "strong", "Raw output");
    add(tools, "span", runId, "ws-data");
    const find = add(tools, "input");
    find.type = "search";
    find.placeholder = "Find";
    find.setAttribute("aria-label", "Find in raw output");
    const next = button(tools, "Find next", search);
    const pause = button(tools, "Pause scroll", () => setPaused(!paused));
    const saveButton = button(tools, "Save output", async () => {
      const source = output;
      saveButton.disabled = true;
      try {
        await save(source);
        if (source === output) message.textContent = "Output saved";
      } catch {
        if (source === output) message.textContent = "Save failed. Try again.";
      } finally {
        if (source === output) saveButton.disabled = false;
      }
    });
    const status = add(panel, "div", "", "dock-line ws-status");
    const mode = add(status, "span");
    const counts = add(status, "span");
    const message = add(status, "span");
    message.setAttribute("role", "status");
    const view = add(panel, "div", "", "ws-raw");
    view.tabIndex = 0;
    view.setAttribute("role", "region");
    view.setAttribute("aria-label", "Raw output");
    let snapshot = context;
    let output;
    let paused = false;
    let match = -1;

    function setPaused(value) {
      paused = value;
      mode.textContent = paused ? "Paused" : "Following";
      pause.textContent = paused ? "Follow" : "Pause scroll";
      if (!paused) {
        view.scrollTop = view.scrollHeight;
        emit?.("follow", { ...identity(snapshot), runId });
      }
    }

    function resetMatch() {
      view.children[match]?.classList.remove("dock-match");
      match = -1;
      message.textContent = "";
    }

    function search() {
      const query = find.value.toLowerCase();
      const start = match + 1;
      resetMatch();
      if (!query || !output) return find.focus();
      emit?.("find", { ...identity(snapshot), runId, query });
      const { frames } = output;
      for (let i = 0; i < frames.length; i++) {
        const index = (start + i) % frames.length;
        if (!frames[index].text.toLowerCase().includes(query)) continue;
        match = index;
        setPaused(true);
        const row = view.children[index];
        row.classList.add("dock-match");
        row.scrollIntoView({ block: "nearest" });
        message.textContent = "Frame " + (index + 1);
        return;
      }
      message.textContent = "No matches";
    }

    find.oninput = resetMatch;
    panel.onkeydown = e => {
      if (e.altKey || e.metaKey || e.shiftKey || e.isComposing) return;
      if (e.ctrlKey && e.key.toLowerCase() === "f") find.focus();
      else if (!e.ctrlKey && e.key === "Enter" && e.target === find) search();
      else if (!e.ctrlKey && e.key === "End" && e.target === view && output) setPaused(false);
      else return;
      e.preventDefault();
    };

    function render() {
      const previous = output;
      output = runOutput(snapshot.streams, runId);
      disable(saveButton, !output ? "Output unavailable" : !save && "Save unavailable");
      disable(next, !output && "Output unavailable");
      disable(pause, !output && "Output unavailable");
      if (previous !== output && match === -1) message.textContent = "";
      if (!output) {
        resetMatch();
        counts.textContent = "";
        mode.textContent = "Output unavailable. Reopen the run.";
        view.replaceChildren();
        return;
      }
      const { frames, losses } = output;
      if (previous && !previous.frames.every((f, i) => f.channel === frames[i]?.channel &&
          f.text === frames[i].text && f.loss === frames[i].loss)) {
        resetMatch();
        view.replaceChildren();
      }
      for (let i = view.childElementCount; i < frames.length; i++) {
        const frame = frames[i];
        const row = add(view, "div", "", "dock-frame");
        add(row, "span", frame.channel, frame.channel === "stderr" ? "ws-danger" : "ws-secondary");
        add(row, "code", frame.text, frame.loss ? "ws-warning" : "");
      }
      mode.textContent = paused ? "Paused" : "Following";
      const link = snapshot.link === "lost" || snapshot.link === "stale" ? links[snapshot.link] : "";
      counts.textContent = [link, (losses.gap ?? "Unknown") + " lost",
        (losses.withheld ?? "Unknown") + " withheld", (losses.truncated ?? "Unknown") + " truncated (bytes)",
        frames.length ? "" : "No output yet"].filter(Boolean).join(" · ");
      counts.classList.toggle("ws-warning", !!link);
      if (!paused) view.scrollTop = view.scrollHeight;
    }

    render();
    return {
      update(next) {
        if (!newer(next, snapshot) || next.runId !== runId) return false;
        snapshot = next;
        render();
        return true;
      },
      destroy() { panel.remove(); }
    };
  }

  function createTerminals(limit = 20000) {
    let terminals = new Map();

    function sync(bindings) {
      const next = new Map();
      for (const binding of bindings) {
        const { id, device, port, kind } = binding;
        if (!id || (kind !== "host" && !(kind === "serial" && device && port)) || next.has(id)) {
          throw new TypeError("Invalid terminal binding");
        }
        const prior = terminals.get(id);
        const same = prior && prior.kind === kind && prior.device === device && prior.port === port;
        const state = same ? prior : { id, device, port, kind, text: "", draft: "",
          removed: 0, following: true, top: 0 };
        state.link = binding.link;
        next.set(id, state);
      }
      terminals = next;
    }

    function receive(event) {
      const term = terminals.get(event.bindingId);
      if (term?.link !== "connected") return false;
      let chunk;
      if (term.kind === "host") {
        if (event.type !== "host_shell_output" || typeof event.text !== "string") return false;
        chunk = event.text;
      } else {
        if (event.port !== term.port) return false;
        if (event.type === "serial_output" && typeof event.line === "string") chunk = event.line + "\n";
        else if (event.type === "serial_notice" && typeof event.message === "string") {
          chunk = "Notice · " + event.message + "\n";
        } else return false;
      }
      const text = term.text + chunk;
      term.text = text.slice(-limit);
      term.removed += text.length - term.text.length;
      return true;
    }

    function clear(id) {
      Object.assign(terminals.get(id), { text: "", removed: 0, following: true, top: 0 });
    }
    return { sync, receive, clear, read: id => terminals.get(id) };
  }

  function historyLink(tools, clear) {
    clear.title = "Clear affects only this display.";
    const link = add(tools, "a", "Exclude earlier serial lines…");
    link.href = "/work/settings/help#report-history";
    link.title = "Review serial history for future reports in Help.";
    return link;
  }

  function terminal(panel, context, current) {
    const terms = createTerminals();
    const tools = add(panel, "div", "", "dock-line");
    const select = add(tools, "select");
    select.setAttribute("aria-label", "Terminal binding");
    const status = add(tools, "span");
    status.setAttribute("role", "status");
    const clear = button(tools, "Clear", () => {
      terms.clear(select.value);
      display();
    });
    const follow = button(tools, "Follow", resume);
    const reports = historyLink(tools, clear);
    const extra = button(tools, "", () => request(extra));
    const notice = add(tools, "span", "", "ws-warning");
    notice.setAttribute("role", "status");
    const view = add(panel, "pre", "", "dock-history");
    view.tabIndex = 0;
    const line = add(panel, "div", "", "dock-line ws-command");
    const input = add(line, "input");
    input.autocomplete = "off";
    input.spellcheck = false;
    const send = button(line, "", () => request(send));
    let selected;
    let generation = 0;

    function display() {
      const term = terms.read(selected);
      view.textContent = term?.text || "";
      notice.textContent = term?.removed ? "Older output removed · " + term.removed + " characters" : "";
      follow.hidden = !term || term.following;
      view.scrollTop = term?.following ? view.scrollHeight : term?.top || 0;
    }

    function resume() {
      const term = terms.read(selected);
      if (!term) return;
      term.following = true;
      display();
      context.emit?.("follow", { ...identity(current()), bindingId: selected });
    }

    view.onscroll = () => {
      const term = terms.read(selected);
      if (!term || !view.clientHeight) return;
      term.top = view.scrollTop;
      term.following = Math.ceil(view.scrollTop) + view.clientHeight >= view.scrollHeight;
      follow.hidden = term.following;
    };
    view.onkeydown = e => {
      if (e.key === "End" && !e.ctrlKey && !e.shiftKey && !e.altKey && !e.metaKey) {
        resume();
        e.preventDefault();
      }
    };

    function action(el, id, reason) {
      const registry = context.registry;
      const item = registry?.commands.find(c => c.id === id);
      el.dataset.command = id;
      el.textContent = item ? [item.label, ...item.dangerClass, ...item.qualifiers].join(" · ") : "Unavailable";
      const blocked = !current().access || !context.review || item?.confirmation !== "required"
        ? "Review unavailable" : registry.reason(id, { ...current().access, context: "terminal" });
      disable(el, blocked || reason);
    }

    function request(el) {
      if (el.disabled || panel.hidden) return;
      const { registry, review } = context;
      const term = terms.read(selected);
      const id = el.dataset.command;
      const data = { bindingId: selected };
      if (el === send) data.line = term.draft;
      // A preview has no connection for a shell to belong to.
      else data.socket = data.openId = "";
      const event = Object.freeze({ ...identity(current()), id, registryRevision: registry.revision,
        request: Object.freeze(data) });
      const descriptor = registry.resolve(event, {
        ...current().access, ...identity(current()), context: "terminal"
      });
      const token = ++generation;
      const valid = () => token === generation && panel.isConnected && !panel.closest("[hidden]");
      review(event, descriptor, valid, panel.ownerDocument.activeElement);
    }

    function updateSend(term) {
      send.hidden = term.kind !== "host";
      if (send.hidden) {
        send.disabled = true;
        return;
      }
      action(send, "terminal.run", input.title || (!input.value.trim() && "Enter a command"));
    }

    function bind() {
      generation++;
      selected = select.value;
      const term = terms.read(selected);
      const host = term?.kind === "host";
      const link = links[term?.link] || "Link unknown";
      status.textContent = term ? link : "Select a connected device";
      status.className = term?.link === "connected" ? "" : "ws-warning";
      line.hidden = clear.hidden = view.hidden = !term;
      extra.hidden = !host;
      reports.hidden = term?.kind !== "serial";
      if (input.value !== (term?.draft || "")) input.value = term?.draft || "";
      if (term) {
        const label = host ? "Host command" : "Command for " + term.port;
        input.placeholder = label;
        input.setAttribute("aria-label", label);
        view.setAttribute("aria-label", host ? "Host shell output" : term.port + " serial output");
        disable(input, term.link !== "connected" && link);
        updateSend(term);
        if (host) action(extra, "terminal.reopen", term.link !== "closed" && "Reopen after the shell closes");
      }
      display();
    }

    select.onchange = bind;
    input.oninput = () => {
      generation++;
      const term = terms.read(selected);
      term.draft = input.value;
      updateSend(term);
    };
    input.onkeydown = e => {
      if (e.key === "Enter" && !e.repeat && !e.isComposing && !e.ctrlKey && !e.shiftKey &&
          !e.altKey && !e.metaKey && !send.disabled) {
        e.preventDefault();
        request(send);
      }
    };

    function update({ bindings = [], device, terminalStatus }) {
      const previous = terms.read(selected);
      terms.sync(bindings);
      select.replaceChildren();
      add(select, "option", "Select terminal").value = "";
      for (const binding of bindings) {
        const label = binding.kind === "host" ? "Local (host shell)" : binding.port + " · " + binding.device;
        add(select, "option", label).value = binding.id;
      }
      if (selected === undefined) {
        selected = bindings.find(b => b.kind === "serial" && b.device === device)?.id;
      } else if (previous !== terms.read(selected)) selected = "";
      select.value = terms.read(selected) ? selected : "";
      bind();
      if (terminalStatus) status.textContent += " · " + terminalStatus;
    }

    return {
      update, display, invalidate() { generation++; },
      receive(event) {
        if (!terms.receive(event)) return false;
        if (event.bindingId === selected && !panel.hidden) display();
        return true;
      }
    };
  }

  // The scrollback of one board: a limit on the lines kept, a limit on the lines drawn each
  // second, pause, find, timestamps and copy. Every board line is drawn as text.
  function scrollback(parent, label, { limit = 2000, rate = 200 } = {}) {
    const view = add(parent, "div", "", "dock-history dock-live");
    view.tabIndex = 0;
    view.setAttribute("role", "log");
    view.setAttribute("aria-label", label);
    const counts = { removed: 0, dropped: 0, held: 0 };
    let held = [];
    let paused = false;
    let stamps = false;
    let second = 0;
    let shown = 0;
    let match = null;

    // A row the app adds is badged: "Sent" only for a line the app confirms written, and
    // "Outcome unknown" for one whose reply was lost.
    const BADGES = { sent: "Sent", unknown: "Outcome unknown", notice: "Notice" };

    function row(entry) {
      const node = add(view, "div", "", "dock-frame" + (entry.kind === "line" ? "" :
        entry.kind === "sent" ? " dock-sent" : " ws-warning"));
      const time = add(node, "span", entry.time.toLocaleTimeString(), "ws-secondary dock-time");
      time.hidden = !stamps;
      if (entry.kind !== "line") add(node, "span", BADGES[entry.kind] || "Notice", "dock-badge");
      add(node, "span", entry.text, "ws-data");
      return node;
    }

    function trim() {
      while (view.childElementCount > limit) {
        if (view.firstElementChild === match) match = null;
        view.firstElementChild.remove();
        counts.removed++;
      }
    }

    function push(kind, text) {
      const entry = { kind, text, time: new Date() };
      const now = Math.floor(Date.now() / 1000);
      if (now !== second) {
        second = now;
        shown = 0;
      }
      if (kind === "line" && ++shown > rate) {
        counts.dropped++;
        return;
      }
      if (paused) {
        held.push(entry);
        counts.held = held.length;
        if (held.length > limit) {
          held.shift();
          counts.removed++;
        }
        return;
      }
      row(entry);
      trim();
      view.scrollTop = view.scrollHeight;
    }

    function pause(value) {
      paused = value;
      if (paused) return;
      for (const entry of held.splice(0)) row(entry);
      counts.held = 0;
      trim();
      view.scrollTop = view.scrollHeight;
    }

    function find(query) {
      match?.classList.remove("dock-match");
      const rows = [...view.children];
      if (!query) return (match = null, "");
      const start = match ? rows.indexOf(match) + 1 : 0;
      const needle = query.toLowerCase();
      for (let i = 0; i < rows.length; i++) {
        const candidate = rows[(start + i) % rows.length];
        if (!candidate.lastElementChild.textContent.toLowerCase().includes(needle)) continue;
        match = candidate;
        match.classList.add("dock-match");
        match.scrollIntoView({ block: "nearest" });
        return "Line " + (rows.indexOf(match) + 1) + " of " + rows.length;
      }
      match = null;
      return "No matches";
    }

    return {
      view, counts, push, pause, find,
      get paused() { return paused; },
      stamp(value) {
        stamps = value;
        for (const time of view.querySelectorAll(".dock-time")) time.hidden = !stamps;
      },
      text() {
        return [...view.children].map(node => [...node.children].filter(part => !part.hidden)
          .map(part => part.textContent).join(" ")).join("\n");
      },
      clear() {
        view.replaceChildren();
        held = [];
        match = null;
        Object.assign(counts, { removed: 0, dropped: 0, held: 0 });
      }
    };
  }

  // The dock's terminal on the board chosen in the device picker. Lines typed here go through
  // the workspace door with the reading of the app's command route.
  const TERMINAL = { read: "terminal.reading" };

  function liveTerminal(panel, adapter, current) {
    const doc = panel.ownerDocument;
    const door = adapter.door;
    const head = add(panel, "div", "", "dock-line");
    const name = add(head, "strong", "No board chosen");
    const link = add(head, "span", "", "ws-secondary");
    link.setAttribute("role", "status");
    const tools = add(panel, "div", "", "dock-line");
    const pause = button(tools, "Pause", () => {
      lines.pause(!lines.paused);
      draw();
    });
    const clear = button(tools, "Clear", () => {
      lines.clear();
      message.textContent = "Cleared.";
      draw();
    });
    historyLink(tools, clear);
    const stamps = button(tools, "Timestamps", () => {
      const on = stamps.getAttribute("aria-pressed") !== "true";
      stamps.setAttribute("aria-pressed", String(on));
      lines.stamp(on);
    });
    stamps.setAttribute("aria-pressed", "false");
    const copy = button(tools, "Copy", async () => {
      try {
        await doc.defaultView.navigator.clipboard.writeText(lines.text());
        message.textContent = "Copied " + lines.view.childElementCount + " lines.";
      } catch {
        message.textContent = "Copy unavailable here. Select the lines and copy them.";
      }
    });
    const search = add(tools, "input");
    search.type = "search";
    search.placeholder = "Find in output";
    search.setAttribute("aria-label", "Find in terminal output");
    const next = button(tools, "Find next", () => { message.textContent = lines.find(search.value); });
    search.onkeydown = e => {
      if (e.key === "Enter" && !e.isComposing) {
        e.preventDefault();
        next.click();
      }
    };
    const status = add(panel, "div", "", "dock-line ws-status");
    const counts = add(status, "span");
    const message = add(status, "span");
    message.setAttribute("role", "status");
    const lines = scrollback(panel, "Serial output");
    const form = add(panel, "div", "", "dock-line ws-command");
    const input = add(form, "input");
    input.autocomplete = "off";
    input.spellcheck = false;
    input.dataset.terminal = "";
    input.setAttribute("aria-label", "Line for the board");
    const send = button(form, "Send", () => submit());
    const review = add(panel, "div", "", "dock-review");
    review.hidden = true;
    const words = add(review, "pre", "", "ws-warning");
    const proceed = button(review, "", () => go());
    function cancelReview() {
      if (!held) return;
      held = null;
      review.hidden = true;
      message.textContent = "Not sent. Cancelled.";
      draw();
    }
    button(review, "Cancel", cancelReview);
    doc.addEventListener("cancelConfirmation", cancelReview);
    const history = [];
    let back = 0;
    let board = null;
    let stream = "";
    let detach = null;
    let watching = null;
    let pending = false;
    let held = null;

    function draw() {
      name.textContent = board ? board.label || board.port : "No board chosen";
      link.textContent = [board ? board.link || "Link unknown" : "Choose a board in the device picker.",
        watching && stream].filter(Boolean).join(" · ");
      pause.textContent = lines.paused ? "Resume" : "Pause";
      const { removed, dropped, held: waiting } = lines.counts;
      counts.textContent = [lines.view.childElementCount + " lines",
        removed && removed + " older lines removed", dropped && dropped + " lines dropped (too fast to draw)",
        waiting && waiting + " lines held while paused"].filter(Boolean).join(" · ");
      counts.className = removed || dropped ? "ws-warning" : "";
      const why = pending ? "Waiting for the reply." : !board ? "Choose a board in the device picker."
        : !board.connected ? "Connect " + board.port + " in Inventory first."
        : board.gated ? board.port + " is at its Dead Man's Switch prompt." : !input.value.trim()
        ? "Type a line." : "";
      disable(send, why);
      disable(input, !board || pending ? why : "");
      for (const control of [pause, clear, copy, next]) disable(control, !board && "Choose a board first.");
    }

    function watch(port) {
      detach?.();
      detach = null;
      if (!port) return;
      detach = adapter.subscribe(port, ({ kind, text }) => {
        lines.push(kind, text);
        draw();
      });
    }

    function adopt(state) {
      const port = board?.port;
      board = state.board;
      stream = state.stream;
      if (board?.port !== port) {
        lines.clear();
        held = null;
        review.hidden = true;
        message.textContent = "";
        if (watching) watch(board?.port);
      }
      draw();
    }

    async function submit() {
      const command = input.value;
      if (send.disabled || pending) return;
      const context = current();
      const port = board.port;
      pending = true;
      held = null;
      review.hidden = true;
      draw();
      try {
        const confirmation = WorkspaceRoutes.confirmationSignal(doc);
        const reading = await door.read(context, TERMINAL.read, port, command);
        if (confirmation.aborted) {
          message.textContent = "Not sent. Cancelled.";
          return;
        }
        if (!reading) {
          message.textContent = door.refusal();
          return;
        }
        history.push(command);
        back = history.length;
        if (board?.port !== port) {
          message.textContent = "Not sent. The board changed while the line was read.";
          return;
        }
        if (reading.send.qualifiers.length) {
          held = reading;
          words.textContent = reading.words || "This line is labelled " + door.label(reading) + ".";
          proceed.textContent = "Review and send · " + door.label(reading);
          review.hidden = false;
          message.textContent = "Labelled " + door.label(reading) + ". Nothing is sent until you review it.";
          proceed.focus();
          return;
        }
        await deliver(context, reading);
      } finally {
        pending = false;
        draw();
      }
    }

    async function go() {
      const reading = held;
      if (!reading || pending) return;
      held = null;
      review.hidden = true;
      pending = true;
      draw();
      try {
        await deliver(current(), reading);
      } finally {
        pending = false;
        draw();
      }
    }

    async function deliver(context, reading) {
      const outcome = await door.send(context, reading);
      message.textContent = door.outcome(outcome, reading.port);
      // The scrollback is one board's. A send that finished after the picker moved on is
      // told in the message, which names its port.
      if (outcome.state !== "refused" && board?.port === reading.port) {
        lines.push(outcome.state === "done" ? "sent" : "unknown", reading.command);
      }
      if (outcome.state === "done" && input.value === reading.command) input.value = "";
    }

    input.oninput = draw;
    input.onkeydown = e => {
      if (e.isComposing || e.altKey || e.metaKey || e.ctrlKey) return;
      if (e.key === "Enter" && !e.repeat) submit();
      else if (e.key === "ArrowUp" && back > 0) input.value = history[--back];
      else if (e.key === "ArrowDown" && back < history.length) input.value = history[++back] ?? "";
      else return;
      e.preventDefault();
      draw();
    };
    const stop = adapter.watch(adopt);

    return {
      update() {}, receive: () => false, invalidate() {},
      display() {
        if (watching) return;
        watching = true;
        watch(board?.port);
        draw();
      },
      destroy() {
        doc.removeEventListener("cancelConfirmation", cancelReview);
        stop();
        detach?.();
      }
    };
  }

  // The dock's shell on the computer the app runs on. It is opened by one reviewed act and each
  // line is another. What the app says of the shell comes as a status or as the answer to an
  // act. What the shell prints is drawn as text and decides nothing.
  function hostTerminal(panel, adapter, current, showDraft) {
    const doc = panel.ownerDocument;
    const LIMIT = 20000;
    const OPEN = "terminal.reopen", RUN = "terminal.run";
    showDraft?.(RUN, "line");
    const head = add(panel, "div", "", "dock-line");
    const link = add(head, "span", "", "ws-secondary");
    link.setAttribute("role", "status");
    const open = button(head, "", () => openShell());
    const clear = button(head, "Clear", () => {
      text = "";
      removed = 0;
      draw();
    });
    const note = add(head, "span", "", "ws-warning");
    const message = add(head, "span");
    message.setAttribute("role", "status");
    const view = add(panel, "pre", "", "dock-history");
    view.tabIndex = 0;
    view.setAttribute("role", "log");
    view.setAttribute("aria-label", "Output of the shell on this computer");
    const form = add(panel, "div", "", "dock-line ws-command");
    const input = add(form, "input");
    input.autocomplete = "off";
    input.spellcheck = false;
    input.dataset.terminal = "";
    input.setAttribute("aria-label", "Line for this computer");
    const run = button(form, "", () => sendLine());
    let offer = "Reading whether this app offers a shell.";
    let binding = "";
    let text = "";
    let removed = 0;
    let ended = "";
    let asking = null;
    let sending = false;
    let drawing = 0;
    let closed = false;

    function blocked() {
      const now = current();
      if (now.role !== "operator") return "Local operator access required.";
      if (offer) return offer;
      if (now.capabilities?.hostShell !== true) {
        return "The host shell opens only at this computer: in the app's own window, or in a browser on it.";
      }
      return now.registry?.reason(OPEN, now) || "";
    }

    function label(words, id) {
      const item = current().registry?.commands.find(command => command.id === id);
      return [words, ...(item?.dangerClass || []), ...(item?.qualifiers || [])].join(" · ");
    }

    function draw() {
      if (closed) return;
      const why = blocked();
      link.textContent = binding ? "Shell open. It ends with this page's connection, up to a minute after the page closes."
        : asking ? asking.answered ? "Waiting for the shell." : "Waiting for the review and the reply."
        : ended || why || (adapter.socketId() ? "No shell open." : "Waiting for a connection.");
      open.textContent = label(binding ? "Replace shell" : "Open shell", OPEN);
      run.textContent = label("Run", RUN);
      disable(open, why || (!adapter.socketId() && "Waiting for a connection.")
        || ((sending || asking && !asking.answered) && "Waiting for the reply.")
        // A second act would forget the binding that the first one is still to be told.
        || (asking && "Waiting for the shell."));
      const idle = !binding && (why || "Open a shell first.");
      disable(input, idle);
      input.readOnly = sending;
      disable(run, idle || ((sending || asking && !asking.answered) && "Waiting for the reply.") ||
        (!input.value.trim() && "Type a line."));
      disable(clear, !text && "No output.");
      note.textContent = removed ? "Older output removed · " + removed + " characters" : "";
      const following = view.scrollTop + view.clientHeight >= view.scrollHeight - 2;
      const shown = text.replace(/\r\n?/g, "\n");
      if (view.textContent !== shown) view.textContent = shown;
      if (following) view.scrollTop = view.scrollHeight;
    }

    // A shell can print faster than the page can draw.
    function drawSoon() {
      drawing ||= doc.defaultView.requestAnimationFrame(() => {
        drawing = 0;
        draw();
      });
    }

    function print(chunk) {
      const all = text + chunk;
      text = all.slice(-LIMIT);
      removed += all.length - text.length;
      drawSoon();
    }

    // The page lets its shell go. A line typed for it is dropped with it.
    function letGo(words) {
      binding = "";
      input.value = "";
      ended = words;
    }

    function forget(words) {
      letGo(words);
      asking = null;
      text = message.textContent = "";
      removed = 0;
      draw();
    }

    // The app names a new shell to its socket, and the answer to the act says whose act it was.
    // Either can come first, and the shell is this page's only once both have.
    function settle() {
      if (!asking?.answered || !asking.binding) return;
      const {binding: next, output, over} = asking;
      asking = null;
      message.textContent = "";
      letGo(over);
      if (!over) binding = next;
      text = "";
      removed = 0;
      print(output);
      draw();
    }

    async function attempt(id, request) {
      try {
        return await current().attempt(id, request);
      } catch (error) {
        doc.defaultView.console.error("The act ended without an outcome.", error);
        return {state: "unknown"};
      }
    }

    function refusal(outcome, words) {
      // A sign-out in another tab is seen only by asking.
      readOffer();
      return !outcome.reason ? words
        : /\bNothing was (sent|started)\.$/.test(outcome.reason) ? outcome.reason
        : words + " " + outcome.reason;
    }

    async function openShell() {
      const socket = adapter.socketId();
      if (open.disabled || !socket) return draw();
      const openId = Array.from(doc.defaultView.crypto.getRandomValues(new Uint8Array(16)),
        byte => byte.toString(16).padStart(2, "0")).join("");
      const ask = asking = {socket, openId, answered: false, binding: "", output: "", over: ""};
      message.textContent = "";
      draw();
      const outcome = await attempt(OPEN, {socket, bindingId: binding, openId});
      if (asking !== ask) return;
      if (outcome.state === "done" || outcome.state === "unknown") {
        ask.answered = true;
        if (outcome.state === "unknown") {
          message.textContent = "Outcome unknown. A shell may have started. Reload the page to open another.";
        }
        settle();
      } else {
        asking = null;
        message.textContent = refusal(outcome, "Not started.");
      }
      draw();
    }

    async function sendLine() {
      if (run.disabled) return;
      const line = input.value;
      const to = binding;
      sending = true;
      message.textContent = "";
      draw();
      const outcome = await attempt(RUN, {bindingId: to, line});
      sending = false;
      if (closed) return;
      if (outcome.state === "done") {
        message.textContent = "Sent to the shell.";
        if (binding === to && input.value === line) input.value = "";
      } else if (outcome.state === "unknown") {
        message.textContent = "The line may have reached the shell. Read its output before sending it again.";
      } else message.textContent = refusal(outcome, "Not sent.");
      draw();
    }

    async function readOffer() {
      try {
        const {status, enabled, reason} = await adapter.hostShell();
        if (closed) return;
        if (status === 401) {
          offer = "Signed out. Reopen the page to sign in again.";
          forget("");
        } else offer = enabled === true ? "" : reason || "Host shell unavailable.";
      } catch {
        // A shell already open is judged by its own status, not by this read.
        if (!binding) offer = "Could not read whether this app offers a shell. Choose This computer again.";
      }
      draw();
    }

    input.oninput = draw;
    input.onkeydown = e => {
      if (e.key !== "Enter" || e.repeat || e.isComposing || e.altKey || e.metaKey || e.ctrlKey ||
          e.shiftKey) return;
      e.preventDefault();
      sendLine();
    };
    const off = adapter.on({
      connect: draw,
      disconnect() {
        if (binding || asking) {
          forget("Connection lost. The app ends this page's shell with it. This page cannot confirm that.");
        } else draw();
      },
      host_shell_status(data) {
        const id = data?.bindingId;
        if (typeof id !== "string" || !id) return;
        if (data.open === true) {
          // Another tab of this sign-in can open a shell on this connection.
          if (!asking || data.openId !== asking.openId || adapter.socketId() !== asking.socket) return;
          Object.assign(asking, {binding: id, output: "", over: ""});
          settle();
        } else {
          const words = data.running
            ? "The shell closed its output. Its program may still be running."
            : "Shell ended" + (Number.isInteger(data.code) ? " (code " + data.code + ")." : ".");
          if (id === asking?.binding) asking.over = words;
          else if (id === binding) letGo(words);
          draw();
        }
      },
      host_shell_output(data) {
        const id = data?.bindingId;
        if (!id || typeof data.text !== "string") return;
        if (id === binding) print(data.text);
        else if (id === asking?.binding) asking.output = (asking.output + data.text).slice(-LIMIT);
      }
    });
    draw();

    return {
      display() {
        readOffer();
        draw();
      },
      update(next) {
        if ((binding || asking) && (next.role !== "operator" || next.capabilities?.hostShell !== true)) {
          forget("Access changed. This page let its shell go.");
        } else draw();
      },
      destroy() {
        off();
        forget("");
        closed = true;
        doc.defaultView.cancelAnimationFrame(drawing);
      }
    };
  }

  // One place in the dock for two kinds of target. Only a press on a target changes where the
  // next line goes, and each target keeps its own draft and output.
  function terminalTargets(panel, context, current) {
    const choice = add(panel, "div", "", "dock-targets");
    choice.setAttribute("role", "group");
    choice.setAttribute("aria-label", "Lines go to");
    const targets = {};
    for (const [name, title] of [["board", "Board"], ["computer", "This computer"]]) {
      targets[name] = {press: button(choice, title, () => choose(name)),
        root: add(panel, "div", "", "dock-target")};
    }
    const board = liveTerminal(targets.board.root, context.live, current);
    const computer = hostTerminal(targets.computer.root, context.live, current, context.showDraft);
    let chosen;

    function choose(name) {
      if (chosen === name) return;
      chosen = name;
      for (const [key, {press, root}] of Object.entries(targets)) {
        press.setAttribute("aria-pressed", String(key === name));
        root.hidden = key !== name;
      }
      if (name === "computer") computer.display();
    }
    choose("board");

    return {
      ...board, choose,
      update: next => computer.update(next),
      destroy() {
        board.destroy();
        computer.destroy();
      }
    };
  }

  function splitter(panel) {
    const handle = add(panel, "div", "", "dock-split");
    handle.tabIndex = 0;
    handle.setAttribute("role", "separator");
    handle.setAttribute("aria-label", "Resize dock");
    handle.setAttribute("aria-orientation", "horizontal");
    const style = getComputedStyle(panel);
    const pixels = name => parseFloat(style.getPropertyValue("--ws-" + name));
    let origin;

    function resize(value) {
      const min = pixels("dock-open");
      const max = Math.max(min, panel.ownerDocument.documentElement.clientHeight - pixels("pane-min"));
      const size = Math.round(Math.max(min, Math.min(max, value)));
      // The shell can mount before the workspace sizing tokens are available. Each later call
      // reads them again.
      if (!Number.isFinite(size)) return;
      handle.setAttribute("aria-valuemin", min);
      handle.setAttribute("aria-valuemax", max);
      handle.setAttribute("aria-valuenow", size);
      panel.style.setProperty("--dock-height", size + "px");
    }
    handle.onkeydown = e => {
      const height = panel.offsetHeight;
      const step = pixels("splitter-step");
      const sizes = { ArrowUp: height + step, ArrowDown: height - step, Home: 0, End: Infinity };
      if (Object.hasOwn(sizes, e.key)) {
        e.preventDefault();
        resize(sizes[e.key]);
      }
    };
    handle.onpointerdown = e => {
      handle.setPointerCapture(e.pointerId);
      origin = panel.offsetHeight + e.clientY;
    };
    handle.onpointermove = e => {
      if (handle.hasPointerCapture(e.pointerId)) resize(origin - e.clientY);
    };
    handle.ondblclick = () => resize(0);
    resize(0);
    return handle;
  }

  const missing = "Not reported";
  const utc = (value, seconds = true) => Number.isFinite(value)
    ? new Date(value * 1000).toISOString().slice(11, seconds ? 19 : 16) + " UTC" : missing;
  const title = word => word ? word[0].toUpperCase() + word.slice(1) : missing;
  const totals = row => row.notices + " notices, " + row.held + " held, " + row.reports + " reports";

  function tallyLines(drive, labels) {
    if (!drive) return [];
    if (drive.phase === "discarded") return ["Recording discarded"];
    const sum = key => drive.rows.reduce((count, row) => count + row[key], 0);
    const period = drive.ended == null
      ? "This drive · since " + utc(drive.started, false) + (drive.phase === "finishing" ? " · Finishing" : "")
      : "Last drive · " + utc(drive.started, false).slice(0, 5) + " to " + utc(drive.ended, false) + " · " + drive.phase;
    return [
      period + " · " + totals({notices: sum("notices"), held: sum("held"), reports: sum("reports")}),
      ...drive.rows.map(row => (labels.get(row.category) || title(row.category.replaceAll("_", " "))) + " · " + totals(row)),
      ["Removed from list " + drive.evicted, "Dropped " + drive.dropped, "Delayed " + drive.delayed,
        "Evidence missed " + drive.missed, "Errors " + drive.errors].join(" · ")
    ];
  }

  function alertList(pane, tab, notices) {
    const summary = add(pane, "div", "", "notice-totals");
    const list = add(pane, "div");
    const entries = new Map();
    const write = (node, text) => { if (node.textContent !== text) node.textContent = text; };

    function entry(id) {
      const row = add(list, "div", "", "notice-row");
      row.tabIndex = -1;
      row.dataset.id = id;
      const main = add(row, "div", "", "notice-heading");
      const level = add(main, "strong");
      const message = add(main, "span");
      const state = add(main, "span");
      const undo = button(main, "Show again", () => notices.restore(id));
      const detail = add(row, "div");
      return {row, level, message, state, undo, detail};
    }

    function draw(alerts, stale) {
      const rows = [...(alerts?.value || [])].sort((a, b) => b.at - a.at);
      const lines = [];
      if (stale) {
        lines.push("Last known · notices unavailable");
        if (alerts?.unknown_because) lines.push(alerts.unknown_because);
      } else if (alerts === null) lines.push("Local operator access required.");
      else if (!alerts) lines.push("Checking notices…");
      else if (alerts.complete === false) lines.push(alerts.unknown_because || "Notices unknown");
      else if (!rows.length) lines.push("No current alerts");
      const labels = new Map(rows.filter(row => row.kind === "detection").map(row => [row.category, row.message]));
      lines.push(...tallyLines(alerts?.current, labels), ...tallyLines(alerts?.previous, labels));
      if (alerts?.lost) lines.push("Older faults and stops removed · " + alerts.lost);
      write(summary, lines.join("\n"));
      const ids = new Set(rows.map(row => row.id));
      const doc = pane.ownerDocument;
      for (const [id, item] of entries) {
        if (ids.has(id)) continue;
        if (item.row.contains(doc.activeElement)) tab.focus();
        item.row.remove();
        entries.delete(id);
      }
      let cursor = list.firstChild;
      for (const notice of rows) {
        const item = entries.get(notice.id) || entry(notice.id);
        entries.set(notice.id, item);
        const {row, level, message, state, undo, detail} = item;
        if (row !== cursor) {
          if (list.moveBefore) list.moveBefore(row, cursor);
          else list.insertBefore(row, cursor);
        }
        cursor = row.nextSibling;
        const hidden = notices?.dismissed(notice.id);
        const status = notice.state === "dismissed" ? "Dismissed on the classic pages" : title(notice.state);
        write(level, title(notice.severity));
        write(message, notice.message);
        write(state, hidden ? status + " · Dismissed here" : status);
        if (undo === doc.activeElement && (!hidden || stale)) row.focus();
        undo.hidden = !hidden;
        undo.disabled = !!stale;
        row.dataset.severity = notice.severity;
        write(detail, ["Count " + (notice.count ?? missing), "Confidence " + (notice.confidence || missing),
          "First " + utc(notice.first), "Last " + utc(notice.last), notice.sources?.join(", ") || missing,
          "Peak " + (notice.peak == null ? missing : notice.peak + " dBm")].join(" · "));
      }
    }

    const unsubscribe = notices?.subscribe(draw);
    return {draw, focus: id => entries.get(id)?.row.focus(), unsubscribe};
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    // The catalogue comes once. Later snapshots do not carry it.
    const {router, manifest} = context;
    const shell = add(root, "section", "", "ws-dock");
    shell.setAttribute("aria-label", "Output dock");
    const handle = splitter(shell);
    const header = add(shell, "div", "", "dock-line dock-head");
    const list = add(header, "div");
    list.setAttribute("role", "tablist");
    list.setAttribute("aria-label", "Dock panes");
    const search = add(header, "input");
    search.type = "search";
    search.hidden = true;
    search.placeholder = "Find in pane";
    search.setAttribute("aria-label", search.placeholder);
    const result = add(header, "span");
    result.setAttribute("role", "status");
    const toggle = button(header, "Close", () => handle.hidden ? open(active) : close());
    const panes = {};
    const tabs = {};
    const names = Object.keys(labels);
    let snapshot = context;
    let active = "log";
    let opener = context.opener;
    const emit = (name, detail) => context.emit?.(name, { ...identity(snapshot), ...detail });

    function addPane(name, title) {
      const tab = tabs[name] = button(list, title, () => open(name));
      const pane = panes[name] = add(shell, "div", "", "dock-pane");
      tab.id = (root.id || "dock") + "-tab-" + name;
      pane.id = Object.hasOwn(labels, name) ? tab.id + "-pane" :
        (root.id || "dock") + "-panel-" + name;
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-controls", pane.id);
      pane.setAttribute("role", "tabpanel");
      pane.setAttribute("aria-labelledby", tab.id);
      pane.tabIndex = 0;
      return pane;
    }
    for (const name of names) addPane(name, labels[name]);
    const notices = alertList(panes.alerts, tabs.alerts, context.notices);
    // With the app's board list and stream the terminal is live. A preview keeps its bindings.
    const terminalPane = context.live ? terminalTargets(panes.terminal, context, () => snapshot)
      : terminal(panes.terminal, context, () => snapshot);

    function find() {
      if (handle.hidden) open(active, doc.activeElement);
      search.hidden = false;
      search.focus();
      search.select();
    }

    function endSearch() {
      if (search.hidden) return;
      search.hidden = true;
      search.value = result.textContent = "";
      doc.getSelection().removeAllRanges();
    }

    search.oninput = () => { result.textContent = ""; };
    search.onkeydown = e => {
      if (e.key !== "Enter" || e.isComposing || !search.value) return;
      e.preventDefault();
      const query = search.value;
      const matches = [];
      for (const el of panes[active].querySelectorAll("pre, strong, span")) {
        const text = el.textContent;
        for (let i = text.indexOf(query); i !== -1; i = text.indexOf(query, i + query.length)) {
          matches.push({ el, i });
        }
      }
      emit("find", { pane: active, query });
      const selection = doc.getSelection();
      const previous = matches.findIndex(({ el, i }) =>
        el.firstChild === selection.anchorNode && i === selection.anchorOffset);
      selection.removeAllRanges();
      if (!matches.length) {
        result.textContent = "No matches";
        return;
      }
      const index = (previous + 1) % matches.length;
      const { el, i } = matches[index];
      const range = doc.createRange();
      range.setStart(el.firstChild, i);
      range.setEnd(el.firstChild, i + query.length);
      selection.addRange(range);
      el.scrollIntoView({ block: "nearest" });
      el.scrollTop += range.getBoundingClientRect().top - el.getBoundingClientRect().top;
      result.textContent = (index + 1) + " of " + matches.length;
    };

    let status;
    let expiry;
    let shown;
    // What a pressed Stop came to, by its command and request, for as long as its task is
    // listed. The page's next reply clears the shell's announcement line, so the row keeps it.
    const stops = new Map();
    const stopLines = new Map();
    const stopKey = stop => JSON.stringify([stop.id, stop.request]);
    // The drawn rows' stops whose task has ended since. A task started later can carry the same
    // key, and a press that began on the old row is not meant for it.
    let ended = new Set();

    function endStops(listed) {
      for (const key of stopLines.keys()) {
        if (listed?.has(key)) continue;
        ended.add(key);
        drawn = null;
      }
    }

    function sayStop(key, text, fleeting = false) {
      stops.set(key, {text, fleeting});
      const line = stopLines.get(key);
      if (line) line.textContent = text;
    }

    async function pressStop(stop) {
      const key = stopKey(stop);
      sayStop(key, "Waiting for a reply.");
      let outcome;
      try {
        outcome = await snapshot.attempt(stop.id, stop.request);
      } catch (error) {
        // The request may have gone before whatever failed, so the stop may have run.
        doc.defaultView.console.error("The stop ended without an outcome.", error);
        outcome = {state: "unknown"};
      }
      if (!stops.has(key)) return;
      const sent = outcome.state === "done";
      // A stop with an empty request names no run, so its sent line is not kept for a later list.
      sayStop(key, sent ? "Stop sent. Waiting for the task to end."
        : outcome.state === "refused" ? ("Stop not sent. " + (outcome.reason || "")).trim()
        : "Stop outcome unknown. It may have run. Check the task before sending it again.",
        sent && !Object.keys(stop.request || {}).length);
    }

    function pageLink(slug) {
      const stage = manifest?.stages.find(({pages}) => pages.some(page => page.slug === slug));
      if (!stage) return null;
      try {
        const target = router.resolve("/work/" + stage.id + "/" + slug);
        return target.fallback || target.href;
      } catch {
        return null; // The router refuses an address this app does not open.
      }
    }

    function canStop(stop) {
      const command = stop && snapshot.registry?.commands.find(item => item.id === stop.id);
      return !!command?.dangerClass.includes("STOP") && !snapshot.registry.reason(stop.id, snapshot);
    }

    let drawn;
    let hold;
    let pressed;
    let pointer;
    const control = event => event.target.closest("a, button");

    // A press whose control is replaced before its release gives no click, and a touch's click is
    // a later event than its release. The rows wait for both, and a click on another control than
    // the press began on does nothing.
    function holdTasks(delay) {
      clearTimeout(hold);
      hold = setTimeout(() => {
        hold = 0;
        summaries();
      }, delay);
    }
    // The browser may never report a release, so the rows wait no longer than a reading is good
    // for.
    const holdPress = () => holdTasks(status.jobs.good_for * 1000);
    panes.tasks.addEventListener("pointerdown", event => {
      pressed = control(event);
      pointer = event.pointerId;
      if (pressed) holdPress();
    });
    panes.tasks.addEventListener("keydown", event => {
      if (event.key === " " && !event.repeat && control(event)) holdPress();
    });
    // The release can land outside the pane.
    const released = event => {
      if (!hold) return;
      if (event.type === "keyup") {
        if (event.key === " ") holdTasks(0);
      } else if (event.pointerId === pointer) holdTasks(1000);
    };
    const releases = ["pointerup", "pointercancel", "keyup"];
    for (const type of releases) doc.addEventListener(type, released, true);
    // A press let go in another window reports no release here. Capturing would also hear each
    // control's own blur.
    const abandoned = () => { if (hold) holdTasks(0); };
    doc.defaultView.addEventListener("blur", abandoned);
    panes.tasks.addEventListener("click", event => {
      if (event.detail && control(event) !== pressed) {
        event.preventDefault();
        event.stopPropagation();
      } else if (hold) holdTasks(0);
    }, true);

    function drawTasks(tasks, unknown) {
      const rows = (tasks || []).map(task =>
        ({task, href: pageLink(task.page), stoppable: canStop(task.stop)}));
      const complete = tasks && status.jobs.complete;
      const note = !rows.length ? (complete ? "No tasks" : unknown)
        : complete ? "" : "More tasks may be running.";
      const drawing = JSON.stringify([rows, note]);
      // Rows that read the same stay, so a poll takes neither the focus nor a press from them.
      if (drawing !== drawn) {
        drawn = drawing;
        stopLines.clear();
        const gone = ended = new Set();
        panes.tasks.replaceChildren();
        if (note) add(panes.tasks, "div", note);
        for (const {task, href, stoppable} of rows) {
          const row = add(panes.tasks, "div", "", "dock-line");
          const title = href ? add(row, "a") : row;
          if (href) title.href = href;
          add(title, "strong", task.label);
          add(row, "span", task.must_finish ? "Running · Must finish" : "Running");
          if (task.progress != null) add(row, "span", task.progress + "%");
          const stop = task.stop;
          if (!stop) continue;
          const key = stopKey(stop);
          if (stoppable) {
            const stopButton = button(row, "Stop " + task.label, () => {
              if (!stopButton.isConnected) return;
              const listed = doc.defaultView.WorkspaceFrame.current(status.jobs, Date.now())
                ?.some(item => item.stop && stopKey(item.stop) === key);
              if (listed && !gone.has(key) && canStop(stop)) pressStop(stop);
            });
          }
          // A stop that was pressed keeps its line even when the command list drops its button.
          const line = add(row, "span");
          line.setAttribute("role", "status");
          stopLines.set(key, line);
        }
      }
      for (const [key, line] of stopLines) {
        const text = stops.get(key)?.text || "";
        if (line.textContent !== text) line.textContent = text;
      }
    }

    function setStatus(next) {
      const changed = status?.instance !== next.instance || status.revision !== next.revision;
      // A press keeps no port, run or Stop in front of someone who is no longer the operator. Their
      // status can share the operator's revision.
      const withheld = !!hold && next.operator !== true;
      if (withheld) {
        clearTimeout(hold);
        hold = 0;
      }
      // Another run of the app never received the stops this page sent.
      if (status?.instance !== next.instance) {
        stops.clear();
        endStops();
      }
      status = next;
      // The task a later whole list shows under a stop that names no run may be a run started
      // since, which was sent no stop. Only a line that errs on the safe side passes onto it.
      if (next.jobs?.complete && doc.defaultView.WorkspaceFrame.current(next.jobs, Date.now())) {
        for (const [key, said] of stops) {
          if (!said.fleeting) continue;
          stops.delete(key);
          const line = stopLines.get(key);
          if (line) line.textContent = "";
        }
      }
      summaries(changed || withheld);
      return true;
    }

    function summaries(redraw = true) {
      clearTimeout(expiry);
      const now = Date.now();
      let deadline = Infinity;
      function read(name) {
        const reading = status?.[name];
        const value = status && doc.defaultView.WorkspaceFrame.current(reading, now);
        if (value) deadline = Math.min(deadline, (reading.at + reading.good_for) * 1000);
        return value;
      }
      const log = read("log");
      const tasks = read("jobs");
      const alerts = read("alerts");
      if (deadline < Infinity) expiry = setTimeout(summaries, Math.ceil(deadline - now));
      if (!redraw && shown.log === log && shown.tasks === tasks && shown.alerts === alerts) return;
      shown = {log, tasks, alerts};
      const unknown = name => status?.[name]?.unknown_because || "Unknown. Waiting for status.";
      panes.log.replaceChildren();
      if (log?.length) add(panes.log, "pre", log.join("\n"));
      else add(panes.log, "div", log ? "No messages" : unknown("log"));
      // Only a whole current list shows that a task is gone.
      if (tasks && status.jobs.complete) {
        const listed = new Set(tasks.map(task => task.stop && stopKey(task.stop)));
        for (const key of stops.keys()) if (!listed.has(key)) stops.delete(key);
        endStops(listed);
      }
      if (!hold) drawTasks(tasks, unknown("jobs"));
      if (!context.notices) notices.draw(status?.alerts, !!status && !alerts);
    }

    function show(collapsed) {
      shell.classList.toggle("dock-closed", collapsed);
      handle.hidden = collapsed;
      toggle.textContent = collapsed ? "Open" : "Close";
      toggle.setAttribute("aria-expanded", !collapsed);
      for (const name of names) {
        const chosen = name === active;
        tabs[name].tabIndex = chosen ? 0 : -1;
        tabs[name].setAttribute("aria-selected", chosen && !collapsed);
        panes[name].hidden = !chosen || collapsed;
      }
      if (!panes.terminal.hidden) terminalPane.display();
      else terminalPane.invalidate();
    }

    function open(name, from, target) {
      if (!names.includes(name)) return;
      if (target) terminalPane.choose?.(target);
      endSearch();
      if (from && !shell.contains(from)) opener = from;
      active = name;
      show(false);
      tabs[active].focus();
    }

    function close() {
      if (handle.hidden) return;
      endSearch();
      show(true);
      const target = opener;
      opener = null;
      emit("returnToRow", { pane: active });
      if (target?.isConnected) target.focus();
      else tabs[active].focus();
    }

    function openDock({ detail }) {
      if (detail?.documentId === snapshot.documentId && detail.revision === snapshot.revision) {
        open(detail.pane, doc.activeElement);
      }
    }
    doc.addEventListener("openDock", openDock);
    shell.addEventListener("focusin", e => {
      if (!opener && e.relatedTarget && !shell.contains(e.relatedTarget)) opener = e.relatedTarget;
    });
    shell.onkeydown = e => {
      if (e.altKey || e.metaKey || e.shiftKey || e.isComposing || e.defaultPrevented) return;
      const key = e.key;
      const index = names.indexOf(active);
      if (e.ctrlKey && key.toLowerCase() === "f") find();
      else if (e.ctrlKey) return;
      else if (key === "Escape" && !search.hidden) {
        endSearch();
        tabs[active].focus();
      } else if (key === "Escape" && !handle.hidden) close();
      else if (e.target.matches("input, select, textarea, [contenteditable]")) return;
      else if (list.contains(e.target) && ["ArrowRight", "ArrowLeft", "Home", "End"].includes(key)) {
        const step = key === "ArrowRight" ? 1 : -1;
        open(key === "Home" ? names[0] : key === "End" ? names.at(-1)
          : names[(index + step + names.length) % names.length]);
      } else if (key.toLowerCase() === "a") open("alerts");
      else return;
      e.preventDefault();
    };

    terminalPane.update(snapshot);
    summaries();
    if (names.includes(context.pane)) open(context.pane, context.opener);
    else show(!!context.file);
    return {
      open, close, find, setStatus,
      openAlerts(id, from) {
        open("alerts", from);
        notices.focus(id);
      },
      addExtension(key, title) {
        const name = "extension-" + key;
        if (names.includes(name)) throw new Error("Duplicate dock pane");
        names.push(name);
        const pane = addPane(name, title);
        pane.hidden = true;
        tabs[name].tabIndex = -1;
        tabs[name].setAttribute("aria-selected", "false");
        return {
          root: pane,
          remove() {
            const focused = pane.contains(doc.activeElement) || tabs[name] === doc.activeElement;
            tabs[name].remove();
            pane.remove();
            delete tabs[name];
            delete panes[name];
            names.splice(names.indexOf(name), 1);
            if (active === name) {
              endSearch();
              active = "log";
              show(handle.hidden);
              if (focused) tabs.log.focus();
            }
          }
        };
      },
      receive(event) {
        return event.documentId === snapshot.documentId && event.revision === snapshot.revision &&
          terminalPane.receive(event);
      },
      update(next) {
        if (!newer(next, snapshot)) return false;
        snapshot = next;
        terminalPane.update(next);
        summaries();
        return true;
      },
      destroy() {
        clearTimeout(expiry);
        clearTimeout(hold);
        notices.unsubscribe?.();
        doc.removeEventListener("openDock", openDock);
        for (const type of releases) doc.removeEventListener(type, released, true);
        doc.defaultView.removeEventListener("blur", abandoned);
        terminalPane.invalidate();
        terminalPane.destroy?.();
        shell.remove();
      }
    };
  }

  return { version: 1, mount, raw: { version: 1, mount: mountRaw }, runOutput, createTerminals };
});
