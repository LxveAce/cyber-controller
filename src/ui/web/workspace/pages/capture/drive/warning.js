WorkspaceRoutes.registerExtension("drive", "warning", function mount(root, context) {
  "use strict";

  const doc = root.ownerDocument;
  const host = doc.getElementById("document");
  const config = doc.getElementById("workspace-config");
  const selected = config && JSON.parse(config.textContent)[0].route.refs.run;
  const command = "drive.acknowledge";
  const labels = {storage: "Storage", position: "Position", source: "Source", time: "Time"};
  const life = new AbortController();
  const rows = new Map();
  let state, last, request;

  function add(parent, tag, text = "", style = "") {
    const node = doc.createElement(tag);
    node.className = style;
    node.textContent = text;
    parent.append(node);
    return node;
  }

  const panel = add(root, "div", "", "ws-drive drive-body");
  if (!root.closest("[data-workspace]")) {
    panel.dataset.workspace = "";
    panel.dataset.theme = doc.body.dataset.theme || "dark";
    panel.dataset.density = doc.body.dataset.density || "";
  }
  const header = add(panel, "div", "", "drive-line drive-heading");
  const badge = add(header, "strong", "Checking recording warnings…");
  const quiet = add(header, "span", "", "ws-secondary");
  const refresh = add(header, "button", "Refresh warnings");
  refresh.type = "button";
  const list = add(panel, "div", "", "drive-body");
  const notice = add(panel, "p", "", "ws-secondary");
  const announcement = add(panel, "p");
  announcement.setAttribute("role", "status");
  announcement.setAttribute("aria-atomic", "true");

  function hold(reason) {
    notice.textContent = reason;
    for (const button of list.querySelectorAll("button")) {
      button.disabled = true;
      button.setAttribute("aria-description", reason);
    }
  }

  function clear() {
    last = null;
    rows.clear();
    list.replaceChildren();
    badge.textContent = quiet.textContent = announcement.textContent = "";
  }

  function timing(event) {
    const utc = seconds => new Date(seconds * 1000).toISOString().slice(11, 19);
    return "Since " + utc(event.since) + " UTC · Announced " + utc(event.notified_at) + " UTC";
  }

  function unavailable(session, stopping) {
    if (state.role !== "operator" || state.readOnly || state.document?.readOnly) return "Read only";
    if (selected && selected !== session) return "Open the active recording to acknowledge warnings.";
    if (stopping) return "Recording is stopping.";
    return state.registry.reason(command, state);
  }

  function show(data, message) {
    const {session_id: session, warnings, stopping, recovery} = data;
    if (last?.session_id !== session) clear();
    const count = warnings.length;
    badge.textContent = session ? session + " · " + count + (count === 1 ? " warning" : " warnings") :
      "No active recording";
    badge.className = count ? "ws-warning" : "";
    quiet.textContent = data.quiet_hours_until ?
      "Detection alerts quiet · Quiet hours on until " + data.quiet_hours_until.replace("T", " ") :
      data.quiet === true ? "Detection alerts quiet" : "";
    const reason = unavailable(session, stopping);
    const focused = list.contains(doc.activeElement);
    const changes = [];
    for (const [id, row] of rows) {
      if (!warnings.some(item => item.occurrence === id)) {
        rows.delete(id);
        row.remove();
      }
    }
    for (const item of warnings) {
      const id = item.occurrence;
      let row = rows.get(id);
      if (!row) {
        row = add(list, "div", "", "drive-line");
        rows.set(id, row);
        add(row, "strong", labels[item.code] || "Warning", "ws-warning");
        add(row, "span", item.text);
        if (item.code === "position" && item.notified_at != null) {
          add(row, "span", timing(item), "ws-secondary");
        }
        if (!item.acknowledged) changes.push(item.code === "position" ?
          "Position lost." : "New warning · " + (labels[item.code] || "Recording"));
        add(row, "span");
      }
      const action = row.lastElementChild;
      if (item.acknowledged || reason) {
        action.textContent = item.acknowledged ? "Acknowledged" : "";
      } else {
        const button = action.firstElementChild || add(action, "button", "Acknowledge warning · WRITES");
        button.type = "button";
        button.disabled = false;
        button.removeAttribute("aria-description");
        button.setAttribute("aria-label", "Acknowledge warning · WRITES · " + item.text);
        button.onclick = () => acknowledge({record: session, occurrence: id});
      }
    }
    if (focused && doc.activeElement === doc.body) refresh.focus({preventScroll: true});
    if (recovery && recovery.notified_at !== last?.recovery?.notified_at) {
      changes.push("Position restored. " + timing(recovery));
    }
    if (changes.length) announcement.textContent = [...new Set(changes)].join(" ");
    else if (last && warnings.some(item => item.acknowledged &&
      last.warnings.some(old => old.occurrence === item.occurrence && !old.acknowledged))) {
      announcement.textContent = "Warning acknowledged.";
    } else if (last && last.warnings.some(old => !rows.has(old.occurrence))) {
      announcement.textContent = count ? "Recording warnings updated." : "Recording warnings cleared.";
    }
    notice.textContent = message || (count && reason) ||
      (count ? "Acknowledging a warning keeps it visible until it clears." : "");
    last = data;
  }

  async function load(message = "") {
    if (life.signal.aborted || refresh.disabled) return;
    request?.abort();
    const controller = request = new AbortController();
    const fixture = state.fixture || state.synthetic;
    const send = state.fetch || (!fixture && config && doc.defaultView.fetch.bind(doc.defaultView));
    if (!send) return hold("Recording warnings unavailable. Reopen Drive.");
    try {
      const reply = await send("/api/drive/warnings", {cache: "no-store",
        credentials: "same-origin", signal: controller.signal});
      if (controller.signal.aborted) return;
      if ([401, 403].includes(reply.status)) {
        clear();
        hold("Access denied.");
        return;
      }
      if (!reply.ok) throw new Error();
      const data = await reply.json();
      if (controller.signal.aborted) return;
      if (!Array.isArray(data.warnings) || data.warnings.some(item =>
        typeof item?.text !== "string" || typeof item.acknowledged !== "boolean" ||
        !item.occurrence) || (data.session_id === null ? data.warnings.length :
          typeof data.session_id !== "string" || !data.session_id)) throw new Error();
      show(data, message);
    } catch {
      if (!controller.signal.aborted) hold("Warning status unknown. Refresh to try again.");
    }
  }

  async function acknowledge(target) {
    if (refresh.disabled || life.signal.aborted) return;
    request?.abort();
    refresh.disabled = true;
    const revision = state.revision;
    const outcome = await state.attempt(command, target);
    if (life.signal.aborted || state.revision !== revision) return;
    refresh.disabled = false;
    const message = outcome.state === "done" ? "" : outcome.state === "unknown" ?
      "Acknowledgement uncertain. Check the current warnings." :
      "Warning not acknowledged. Check the recording and try again.";
    await load(message);
  }

  function update(snapshot) {
    if (life.signal.aborted || snapshot.documentId !== context.documentId ||
        !Number.isSafeInteger(snapshot.revision) || snapshot.revision <= (state?.revision ?? -1)) return;
    request?.abort();
    state = snapshot;
    refresh.disabled = true;
    if (state.denied || state.status === "denied") {
      clear();
      hold("Access denied.");
    } else if (state.connected === false || state.status === "stale") {
      hold("Last known warnings. Reconnect to check the recording.");
    } else {
      refresh.disabled = false;
      load();
    }
  }

  refresh.onclick = () => load();
  host.addEventListener("result", ({detail}) => {
    if (["driveStatus", "driveStarted", "driveEnded", "driveHalted", "warningAcknowledged"]
        .includes(detail?.kind)) load();
  }, {signal: life.signal});
  update(context);
  return {update, unmount() {
    life.abort();
    request?.abort();
    panel.remove();
  }};
});
