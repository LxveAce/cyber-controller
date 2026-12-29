"use strict";

WorkspaceRoutes.registerExtension("sharing", "wire-receipts-log", (root, initial) => {
  const id = "sharing.receipts";
  const host = root.closest("#document");
  const raw = host.querySelector("#work-raw");
  const previous = {maxBlockSize: raw.style.maxBlockSize, overflow: raw.style.overflow};
  const life = new AbortController();
  const options = {signal: life.signal};
  const names = {all: "All destinations", wigle: "WiGLE", wdgwars: "WDG Wars", wardrift: "Wardrift"};
  const comparisons = {match: "This file", stale: "Stale receipt", unknown: "Contents unknown"};
  let context;
  let generation = 0;

  function add(parent, tag, text = "", className = "") {
    const node = root.ownerDocument.createElement(tag);
    node.textContent = text;
    node.className = className;
    parent.append(node);
    return node;
  }

  root.dataset.workspace = "";
  root.className = "reports-sharing";
  raw.style.maxBlockSize = getComputedStyle(root).getPropertyValue("--ws-dock-open");
  raw.style.overflow = "auto";
  const bar = add(root, "div", "", "share-row");
  const destination = add(add(bar, "label", "Destination", "share-field"), "select");
  for (const [value, label] of Object.entries(names)) add(destination, "option", label).value = value;
  const file = add(add(bar, "label", "Compare file (optional)", "share-field"), "input");
  file.type = "file";
  const read = add(bar, "button", "Read receipts");
  add(root, "p", "Only hashes of the name and contents go to the app. The file stays here.", "ws-secondary");
  const status = add(root, "p");
  status.setAttribute("role", "status");
  const results = add(root, "div", "", "share-content");

  function table(title, headings, numeric = []) {
    add(results, "h3", title);
    const scroll = add(results, "div");
    scroll.style.overflow = "auto";
    const grid = add(scroll, "table");
    grid.style.whiteSpace = "nowrap";
    grid.setAttribute("aria-label", title);
    const header = grid.createTHead().insertRow();
    const body = grid.createTBody();
    headings.forEach((text, index) => {
      add(header, "th", text, numeric.includes(index) ? "ws-number" : "").scope = "col";
    });
    return values => {
      const row = body.insertRow();
      values.forEach((value, index) => {
        add(row, "td", value, numeric.includes(index) ? "ws-number ws-data" : "");
      });
      row.lastElementChild.style.width = "auto";
      return row;
    };
  }

  function show({detail}) {
    if (!detail?.ledger?.receipts || !detail.destinations) return;
    results.replaceChildren();
    const rows = detail.ledger.receipts;
    const matches = rows.filter(row => row.comparison === "match").length;
    status.textContent = rows.length + (rows.length === 1 ? " retained record" : " retained records") +
      (file.files.length ? " · " + matches + " matching this name and content" : "") +
      " · Names, paths, details and references withheld.";
    if (detail.incomplete || detail.saveFailures || detail.unknownDestinations) {
      add(results, "p", [
        detail.incomplete && "Some ledger data could not be read.",
        detail.saveFailures && (detail.saveFailures === 1 ? "One receipt failed to save." :
          detail.saveFailures + " receipts failed to save."),
        detail.unknownDestinations && "Unknown destinations · " + detail.unknownDestinations + " records withheld."
      ].filter(Boolean).join(" "), "ws-warning");
    }
    const summary = table("Queue and totals for all retained versions",
      ["Destination", "Busy", "Held", "Waiting", "Pending", "Retry", "Awaiting access", "Accepted", "Duplicate",
        "Refused", "Nothing to send", "Answered without confirming"], [3, 4, 5, 6, 7, 8, 9, 10, 11]);
    for (const [service, item] of Object.entries(detail.destinations)) {
      const progress = item.progress;
      const busy = progress?.total ? progress.done + " / " + progress.total : item.busy ? "Yes" : "No";
      summary([names[service], busy, item.held ? "Yes" : "No", item.waiting, item.pending, item.retry,
        item.auth, item.accepted, item.duplicate, item.refused, item.nothing, item.unconfirmed]);
    }
    add(results, "p", "Waiting includes pending files, retries and files awaiting access. " +
      "A saved receipt describes the bytes recorded at that time.", "ws-secondary");
    if (rows.some(row => row.state === "unconfirmed")) {
      add(results, "p", "Check your uploads at the destination before sending again. " +
        "Sending again can make a second copy.", "ws-warning");
    }
    if (!rows.length) {
      add(results, "p", "No receipts for this selection.");
      return;
    }
    const receipt = table("Receipts by file and destination",
      ["File ID", "SHA-256 prefix", "Destination", "Comparison", "Receipt", "In queue", "Tries",
        "Confirmed", "Recorded"], [6, 7]);
    for (const row of rows) {
      const line = receipt([row.fileId.slice(0, 12), row.sha256?.slice(0, 12) || "Unknown", names[row.destination],
        comparisons[row.comparison] || (file.files.length ? "Other name" : "Unchecked"),
        CCSharing.receipt(row), row.queued == null ? "—" : row.queued ? "Yes" : "No",
        row.tries, row.sent ?? "—", row.time ? new Date(row.time * 1000).toLocaleString() : "Unknown"]);
      if (row.state === "unconfirmed") line.cells[4].className = "ws-warning";
      if (row.comparison === "stale") line.cells[3].className = "ws-warning";
      if (row.comparison === "match") line.cells[3].className = "ws-valid";
    }
  }

  async function digest(bytes) {
    const hash = await crypto.subtle.digest("SHA-256", bytes);
    return Array.from(new Uint8Array(hash), value => value.toString(16).padStart(2, "0")).join("");
  }

  async function draft() {
    const ticket = ++generation;
    const selected = file.files[0];
    delete context.requests[id];
    results.replaceChildren();
    if (context.document.result?.ledger) raw.textContent = "";
    read.disabled = true;
    const reason = context.registry.reason(id, context);
    if (reason) {
      status.textContent = reason;
      return;
    }
    let nameHash = "", sha256 = "";
    if (selected) {
      status.textContent = "Checking the file…";
      try {
        nameHash = await digest(new TextEncoder().encode(selected.name));
        sha256 = await digest(await selected.arrayBuffer());
      } catch {
        if (ticket === generation) status.textContent = "Could not read this file. Choose it again.";
        return;
      }
    }
    if (ticket !== generation) return;
    context.requests[id] = {destination: destination.value, nameHash, sha256};
    status.textContent = "Read receipts to check the saved queue.";
    read.disabled = false;
  }

  function update(next) {
    context = next;
    root.dataset.theme = host.closest("[data-theme]")?.dataset.theme || "dark";
    draft();
  }

  bar.addEventListener("change", () => {
    context.emit("cancelConfirmation");
    draft();
  }, options);
  read.addEventListener("click", async () => {
    const ticket = ++generation;
    results.replaceChildren();
    status.textContent = "Reading receipts…";
    const result = await context.invoke(id, context.requests[id]);
    if (!result && ticket === generation) {
      status.textContent = "No new result. Check the command status and try again.";
      raw.textContent = "";
    }
  }, options);
  host.addEventListener("result", show, options);
  update(initial);
  return {
    update,
    unmount() {
      ++generation;
      life.abort();
      delete context.requests[id];
      Object.assign(raw.style, previous);
      root.replaceChildren();
    }
  };
});
