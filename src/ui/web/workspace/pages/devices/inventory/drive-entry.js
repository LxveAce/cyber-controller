"use strict";

WorkspaceRoutes.registerExtension("inventory", "drive-entry", (root, context) => {
  const doc = root.ownerDocument;
  const life = new AbortController();
  const {signal} = life;
  const check = "inventory.driveCheck";
  const start = "inventory.driveStart";
  const stop = "inventory.driveStop";
  const {requests} = context;
  let generation = 0;

  function add(parent, tag, words) {
    const node = doc.createElement(tag);
    if (words) node.textContent = words;
    parent.append(node);
    return node;
  }

  const line = add(root, "div");
  line.className = "dock-line";
  const board = add(add(line, "label", "Drive input "), "select");
  const review = add(line, "button", "Review drive inputs");
  const begin = add(line, "button", "Start drive · TX · WRITES");
  const halt = add(line, "button", "Stop drive locally");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  add(root, "p", "Drive records the selected board feed and available positions. Stop keeps the recording here without uploading it.");

  function draft(message, record = "") {
    delete requests[start];
    requests[check] = {board: board.value};
    requests[stop] = {record};
    begin.disabled = true;
    review.disabled = !!context.registry.reason(check, context);
    board.disabled = review.disabled || !board.options.length || !!record;
    halt.disabled = !!context.registry.reason(stop, context);
    status.textContent = message;
  }

  function show({detail: result}) {
    if (!result?.kind?.startsWith("homeDrive")) return;
    ++generation;
    if (root.hidden) {
      context.emit("openDock", {pane: "extension-inventory--drive-entry"});
      visibility.takeRecords();
    }
    if (result.kind === "homeDriveCheck") {
      board.replaceChildren();
      for (const port of result.boards) add(board, "option", port).value = port;
      if (result.board) board.value = result.board;
      draft(result.reason);
      if (!result.ok) return;
      requests[start] = {board: result.board, check: result.check};
      begin.disabled = !!context.registry.reason(start, context);
      status.textContent = result.board + " · " + result.policy + " rows · " +
        Math.floor(result.free / 1048576) + " MiB free. Review before starting.";
    } else if (result.kind === "homeDriveStopped") {
      draft("Drive stopped locally. " + result.record);
    } else {
      if (!result.board) board.replaceChildren();
      const info = result.board || result.stored + " rows stored";
      draft("Recording " + result.record + " · " + result.state + " · " + info, result.record);
    }
  }

  async function run(id) {
    const ticket = ++generation;
    const request = requests[id];
    draft(id === stop ? "Stopping drive…" : "Checking drive inputs…", requests[stop].record);
    board.disabled = review.disabled = true;
    const outcome = await context.attempt(id, request);
    if (signal.aborted || ticket !== generation) return;
    draft(outcome.state === "unknown" ? "State unknown. Review Drive before trying again." :
      doc.getElementById("command-announcement").textContent || "Cancelled. Review inputs again.");
  }

  function update(next) {
    ++generation;
    context = next;
    board.replaceChildren();
    draft(context.registry.reason(check, context) || "Review inputs before starting.");
  }

  const visibility = new MutationObserver(() => {
    if (root.hidden) {
      delete requests[start];
      begin.disabled = true;
    } else if (!review.disabled) run(check);
  });
  visibility.observe(root, {attributes: true, attributeFilter: ["hidden"]});
  board.addEventListener("change", () => {
    ++generation;
    context.emit("cancelConfirmation");
    draft("Input changed. Review it before starting.");
  }, {signal});
  for (const [button, id] of [[review, check], [begin, start], [halt, stop]]) {
    button.type = "button";
    button.addEventListener("click", () => run(id), {signal});
  }
  doc.getElementById("document").addEventListener("result", show, {signal});
  doc.addEventListener("stopRequested", () => {
    ++generation;
    draft("Stop requested. Review Drive to check the recording.");
  }, {signal});
  update(context);
  return {update, unmount() {
    life.abort();
    visibility.disconnect();
    for (const id of [check, start, stop]) delete requests[id];
    root.replaceChildren();
  }};
});
