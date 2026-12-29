(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCSharing = factory();
})(globalThis, function () {
  "use strict";

  class ReviewError extends Error {}

  function withheld(result) {
    return result?.withheld === true || result?.state === "withheld";
  }

  const names = { wigle: "WiGLE", wdgwars: "WDG Wars", wardrift: "Wardrift" };
  const services = Object.keys(names);
  const outcomes = new Map([
    ["pending", "Pending"], ["retry", "Pending retry"], ["auth", "Waiting for a valid key"],
    ["unconfirmed", "Answered without confirming"],
    ["done", "Accepted"], ["accepted", "Accepted"], ["duplicate", "Already received"],
    ["rejected", "Refused"], ["refused", "Refused"], ["nothing", "Nothing to send"],
    ["withheld", "Withheld"], ["stale", "Stale receipt"], ["conflict", "File conflict"],
  ]);
  const warning = "Files can reveal survey locations and what you heard there. Services keep what they receive. You cannot recall an upload.";

  function receipt(row) {
    if (withheld(row)) return "Withheld";
    if (row?.stale === true) return "Stale receipt";
    return outcomes.get(row?.state) || "Unknown";
  }

  function timestamp(seconds) {
    const date = new Date(seconds * 1000);
    return Number.isFinite(seconds) && seconds > 0 && Number.isFinite(+date)
      ? date.toISOString().slice(0, 19).replace("T", " ") + " UTC" : "Time unknown";
  }

  function queueResult(result) {
    if (!Number.isSafeInteger(result?.queued) || result.queued < 0) return "Queue status unknown.";
    const lines = [result.queued ? result.queued + " queued · Pending service response" : "Nothing queued."];
    for (const row of result.skipped || []) {
      lines.push([row.file, names[row.service], "Skipped", row.reason].join(" · "));
    }
    return lines.join("\n");
  }

  function previewLines(report, files, selected) {
    if (withheld(report)) throw new ReviewError("Preview withheld.");
    if (report?.files?.length !== files.length) throw new ReviewError("Incomplete file preview.");
    return files.flatMap((path, i) => {
      const file = report.files[i];
      if (file?.name !== path.split(/[\\/]/).pop()) throw new ReviewError("File preview changed.");
      return selected.map(service => {
        const row = file.services?.[service];
        if (typeof row?.eligible !== "boolean") throw new ReviewError("Missing service preview.");
        if (service === "wardrift" && (file.kind === "aircraft_gz" || /aircraft\.json\.gz$/i.test(path))
            && !row.reason?.trim()) throw new ReviewError("Aircraft age unavailable.");
        return [path, names[service], row.eligible ? "Eligible" : "Withheld",
          row.state && row.state !== "new" && receipt(row), row.reason].filter(Boolean).join(" · ");
      });
    });
  }

  function mount(root, initial) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    const actions = new Map();
    let current, snapshot, review, pending;
    let generation = 0;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    function row(parent) {
      return add(parent, "div", "", "share-row");
    }

    function section(parent, title) {
      const block = add(parent, "section");
      add(block, "h3", title);
      return add(block, "div", "", "share-content");
    }

    function field(parent, label, type = "text") {
      const wrap = add(parent, "label", "", type === "checkbox" ? "share-check" : "share-field");
      if (type !== "checkbox") add(wrap, "span", label);
      const node = add(wrap, ["select", "textarea"].includes(type) ? type : "input");
      if (node.tagName === "INPUT") node.type = type;
      if (type === "checkbox") add(wrap, "span", label);
      node.autocomplete = "off";
      return node;
    }

    function account(parent, label, choices) {
      const select = field(parent, label, "select");
      for (const service of choices) add(select, "option", names[service]).value = service;
      return select;
    }

    function button(parent, label, click) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = click;
      return node;
    }

    function command(parent, name) {
      const node = button(parent, "", () => start(name, node));
      actions.set(name, node);
      return node;
    }

    const page = add(root, "section", "", "reports-sharing");
    page.setAttribute("aria-label", "Sharing");
    const head = row(page);
    const title = add(head, "h2", "Share");
    const mode = add(head, "span", "", "ws-secondary");
    add(head, "strong", "Simulation · No files or credentials leave this page", "ws-warning");
    const access = add(page, "p", "", "ws-secondary");
    const note = add(page, "p", "", "share-note");
    note.setAttribute("role", "status");
    const columns = add(page, "div", "", "share-columns");
    const left = add(columns, "div");
    const right = add(columns, "div");

    const finished = section(left, "Finished files");
    const paths = field(finished, "File path · One local file per line", "textarea");
    paths.rows = 3;
    paths.spellcheck = false;
    const targets = row(finished);
    const checks = new Map(services.map(id => [id, field(targets, "Send to " + names[id], "checkbox")]));
    const batch = row(finished);
    command(batch, "preview");
    command(batch, "queue");
    const expand = command(batch, "csv");
    const hint = add(finished, "p", "", "ws-secondary");
    const preview = add(finished, "div", "", "share-note");
    preview.setAttribute("role", "status");
    const csv = add(finished, "div", "", "share-content share-csv");
    csv.hidden = true;
    expand.setAttribute("aria-expanded", "false");
    const picker = row(csv);
    const path = field(picker, "WiGLE CSV path");
    command(picker, "browse");
    const single = row(csv);
    const provider = account(single, "Account", ["wigle", "wdgwars"]);
    const donate = field(single, "donate to WiGLE", "checkbox");
    const upload = command(single, "wigle");
    const wars = command(single, "wdgwars");

    const keys = section(left, "Services and keys");
    const keyFields = row(keys);
    const service = account(keyFields, "Service", services);
    const key = field(keyFields, "Key", "password");
    key.maxLength = 1024;
    const keyActions = row(keys);
    for (const name of ["save", "clear", "test"]) command(keyActions, name);
    const markers = add(keys, "div");
    add(keys, "p", "Account checks may predate a key change.", "ws-secondary");

    const sign = section(left, "Wardrift account");
    const credentials = row(sign);
    const user = field(credentials, "Username");
    const password = field(credentials, "Password", "password");
    user.maxLength = 80;
    password.maxLength = 128;
    const session = row(sign);
    command(session, "sign-in");
    command(session, "sign-out");

    const ledger = section(right, "Upload ledger");
    const entries = add(ledger, "div");
    const waiting = section(right, "Waiting files");
    const backlog = add(waiting, "div");
    command(row(waiting), "retry");
    const stats = section(right, "Statistics");
    const totals = add(stats, "div");
    command(row(stats), "refresh");

    const dialog = add(page, "dialog");
    dialog.setAttribute("aria-labelledby", "sharing-review");
    const emergency = button(dialog, "STOP ALL", () => {
      cancel();
      current.requestStop();
    });
    emergency.className = "emergency";
    const heading = add(dialog, "h2");
    heading.id = "sharing-review";
    const scope = add(dialog, "div", "", "share-note");
    const decisions = row(dialog);
    const back = button(decisions, "Cancel", cancel);
    const accept = button(decisions, "", confirm);
    dialog.oncancel = event => { event.preventDefault(); cancel(); };
    dialog.onkeydown = event => {
      if (event.key !== "Tab") return;
      if (event.shiftKey && event.target === emergency) {
        event.preventDefault();
        accept.focus();
      } else if (!event.shiftKey && event.target === accept) {
        event.preventDefault();
        emergency.focus();
      }
    };

    function files() {
      return paths.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
    }

    function selected() {
      return services.filter(id => checks.get(id).checked);
    }

    function descriptor(name) {
      return current.registry?.commands.find(item => item.id === "sharing." + name);
    }

    function label(name) {
      const item = descriptor(name);
      if (!item) return "Unavailable";
      return [item.label, ...(item.confirmation === "required" ? item.dangerClass : [])].join(" · ");
    }

    function denied(name) {
      if (!current.registry || !current.fixture || current.capabilities?.fixture !== true) {
        return "Sharing unavailable. Open a simulated upload session.";
      }
      const blocked = current.registry.reason("sharing.state", current)
        || current.registry.reason("sharing." + name, current);
      if (blocked || name === "state") return blocked;
      if (current.document?.readOnly) return "Read-only document.";
      if (!current.connected) return "Offline. Reconnect to continue.";
      if (typeof current.fixture.respond !== "function") return "Upload responses unavailable.";
      if (descriptor(name).confirmation === "required" && !current.requestStop) return "STOP ALL unavailable.";
      return "";
    }

    function reason(name) {
      const blocked = denied(name);
      if (blocked) return blocked;
      if (pending) return "Waiting for a response.";
      switch (name) {
        case "queue":
        case "preview":
          if (!files().length || files().length > 100) return "Enter 1 to 100 file paths.";
          if (!selected().length) return "Select a service.";
          break;
        case "wigle":
        case "wdgwars":
          if (!path.value.trim()) return "Pick a CSV first.";
          break;
        case "save":
          if (!key.value.trim()) return "Enter a key first.";
          break;
        case "sign-in":
          if (!user.value.trim() || !password.value) return "Enter a username and password.";
      }
      return "";
    }

    function controls() {
      const wigle = provider.value === "wigle";
      donate.parentElement.hidden = upload.hidden = !wigle;
      wars.hidden = wigle;
      for (const [name, node] of actions) {
        node.textContent = label(name);
        node.title = reason(name);
        node.disabled = !!node.title;
        node.setAttribute("aria-description", node.title);
      }
      const locked = denied("csv");
      for (const field of page.querySelectorAll("input, select, textarea")) {
        field.disabled = !!locked;
        field.title = locked;
      }
      hint.textContent = locked || reason("queue") || (preview.textContent ? "" : "Preview before sharing.");
      hint.hidden = !hint.textContent;
    }


    function draw() {
      for (const part of [entries, backlog, markers, totals]) part.replaceChildren();
      mode.textContent = "";
      access.textContent = denied("state") || "";
      if (access.textContent) return;
      const state = snapshot.state;
      if (state?.available !== true) {
        access.textContent = "Upload state unavailable. Reload the session.";
      } else {
        mode.textContent = state.mode === "auto" ? "Automatic uploads" : "Manual uploads";
        access.textContent = [
          current.connected ? "" : "Offline · Last snapshot",
          state.connection?.local_only ? "Local access only" : "Local access unverified",
          "Internet and handheld connectivity unchecked",
          state.failures && state.failures + " failures",
        ].filter(Boolean).join(" · ");
      }
      const records = snapshot.ledger?.entries;
      for (const [file, destinations] of Object.entries(records || {})) {
        for (const id of services) {
          const item = destinations[id];
          if (!item) continue;
          const status = receipt(item);
          const line = add(entries, "div", "", "share-record");
          add(line, "span", file, "ws-data");
          add(line, "span", names[id]);
          add(line, "strong", status, status === "Accepted" ? "ws-valid" :
            status === "Refused" ? "ws-danger" : "ws-warning");
          const privateRow = ["Withheld", "Stale receipt"].includes(status);
          add(line, "span", privateRow ? "Receipt unavailable" :
            [item.detail, item.ref, timestamp(item.time), item.tries != null && "Attempts " + item.tries,
              item.sent != null && "Sent " + item.sent].filter(Boolean).join(" · "), "ws-secondary ws-status");
        }
      }
      if (!entries.childElementCount) entries.textContent = records ? "No receipts yet." : "Ledger unavailable.";
      if (state?.current) {
        const job = state.current;
        add(backlog, "p", ["Sending", job.file, names[job.service],
          job.total && job.done + "/" + job.total].filter(Boolean).join(" · "));
      }
      for (const file of state?.waiting_files || []) {
        const line = row(backlog);
        add(line, "span", file.name, "ws-data");
        add(line, "span", services.filter(id => file.services[id])
          .map(id => names[id] + " · " + receipt({ state: file.services[id] })).join(", "));
        if (!file.ready) add(line, "strong", "Queue again to send this file.", "ws-warning");
      }
      if (!backlog.childElementCount) backlog.textContent = state?.waiting === 0
        ? "No waiting files." : "Waiting files unavailable.";

      for (const id of services) {
        const info = state?.services?.[id];
        const last = info?.test;
        const marker = row(markers);
        add(marker, "strong", names[id]);
        add(marker, "span", !info ? "Key status unavailable" : info.configured ? "Key saved" : "Key needed");
        if (info?.blocked) add(marker, "span", "Uploads paused", "ws-warning");
        add(marker, "span", last ? [last.ok ? "Check accepted" : "Check failed",
          timestamp(last.time), last.detail].filter(Boolean).join(" · ") : "Account unchecked", "ws-secondary");
        const data = snapshot.stats?.services?.[id];
        const block = add(totals, "div", "", "share-stat");
        const summary = row(block);
        add(summary, "strong", names[id]);
        if (!data) {
          add(summary, "span", "Statistics unavailable");
          continue;
        }
        add(summary, "span", [data.account, data.state?.replaceAll("_", " "),
          data.age_seconds != null && "Cached " + data.age_seconds + " s ago", data.detail]
          .filter(Boolean).join(" · "), "ws-secondary");
        const metrics = row(block);
        for (const [name, count] of Object.entries(data.numbers || {})) {
          if (Number.isFinite(count)) add(metrics, "span", name.replaceAll("_", " ") + " " + count);
        }
        if (data.growth) add(metrics, "span", "Growth " + data.growth.change + " over " + data.growth.days + " days");
        if (data.history?.length) {
          const saved = add(block, "details");
          add(saved, "summary", "Saved totals");
          for (const point of data.history) add(saved, "p", timestamp(point.time) + " · " + point.total);
        }
      }
    }

    function draft(name, confirmed = false) {
      switch (name) {
        case "wigle": return { path: path.value.trim(), donate: donate.checked };
        case "wdgwars": return { path: path.value.trim(), confirm: confirmed };
        case "preview":
        case "queue": return {
          files: JSON.stringify(files()), services: JSON.stringify(selected()),
          ...(name === "queue" ? { confirm: confirmed } : {}),
        };
        case "save": return { service: service.value, keyEntered: !!key.value.trim() };
        case "test":
        case "clear": return { service: service.value };
        case "sign-in": return { usernameEntered: !!user.value.trim(), passwordEntered: !!password.value };
        default: return {};
      }
    }

    function eventFor(name, confirmed) {
      const { documentId, revision, registry } = current;
      const event = { id: "sharing." + name, documentId, revision, registryRevision: registry.revision,
        request: draft(name, confirmed) };
      registry.resolve(event, current);
      return event;
    }

    function cancel() {
      generation++;
      pending = null;
      const opener = review?.opener;
      review = null;
      if (dialog.open) dialog.close();
      scope.textContent = "";
      opener?.focus();
      controls();
    }

    function edit(event) {
      if (event.target === service) key.value = "";
      cancel();
      preview.textContent = "";
      note.textContent = "";
    }

    function describe(name, request) {
      switch (name) {
        case "wigle": return [request.path, "Donate to WiGLE · " + (request.donate ? "Yes" : "No"), warning];
        case "wdgwars": return [request.path, "WDG Wars", warning];
        case "queue": return [...files(), selected().map(id => names[id]).join(", "), warning];
        case "retry": {
          const targets = [];
          for (const [file, rows] of Object.entries(snapshot.ledger?.entries || {})) {
            for (const id of services) {
              if (["rejected", "retry"].includes(rows[id]?.state)) targets.push(file + " · " + names[id]);
            }
          }
          if (!snapshot.ledger?.entries) throw new ReviewError("Retry scope unavailable. Reload the ledger.");
          return ["Retry all refusals and temporary failures for unchanged files.", ...targets, warning];
        }
        case "save": return ["Replace the saved " + names[request.service] + " key on this computer."];
        case "clear": return ["Remove the saved " + names[request.service] + " key from this computer."];
        case "test": return ["Check the saved key with " + names[request.service] + ". A successful check can resume waiting uploads.", warning];
        case "sign-in": return ["Share the entered username and password with Wardrift for statistics. Save the session on this computer."];
        case "sign-out": return ["End this computer’s Wardrift statistics session."];
        case "refresh": return ["Contact WiGLE, WDG Wars and Wardrift with configured accounts and save the latest totals."];
        default: throw new ReviewError("Unknown action.");
      }
    }

    function resultText(name, result, request) {
      if (withheld(result)) return "Withheld";
      if (result?.error || result?.ok === false) return "Request failed. Check the selection and account.";
      switch (name) {
        case "browse":
          if (result?.path) path.value = result.path;
          return result?.path ? "CSV selected." : "No file selected.";
        case "preview":
          preview.textContent = previewLines(result, files(), selected()).join("\n");
          return "Ready for review.";
        case "queue":
        case "wdgwars": return queueResult(result);
        case "wigle":
          if (result?.ok !== true) return "Upload status unknown.";
          if (result.transid) return "Accepted · WiGLE · " + result.transid;
          return result.message && result.message !== "uploaded" ? result.message :
            "WiGLE reported success without confirmation text or an ID.";
        case "retry":
          if (Number.isInteger(result?.reopened)) return "Refusals reopened " + result.reopened + " · Waiting " + result.waiting;
          break;
        case "test": {
          const checked = result?.[request.service];
          if (checked) return [names[request.service], checked.ok ? "Account accepted" : "Account not accepted",
            checked.detail].filter(Boolean).join(" · ");
          break;
        }
        case "clear":
        case "save":
          if (result?.ok === true && result.service === request.service && result.configured === (name === "save")) {
            key.value = "";
            return names[request.service] + (result.configured ? " key saved." : " key cleared.");
          }
          break;
        case "sign-in": return result?.state === "signed_in" ? "Signed in" : "Sign-in not accepted";
        case "sign-out": if (result?.state === "signed_out") return "Signed out"; break;
        case "refresh": if (result?.services) return "Statistics updated."; break;
      }
      return "Result unknown.";
    }

    async function respond(event, ticket) {
      const reply = await current.fixture.respond(structuredClone(event));
      if (generation !== ticket || reply?.documentId !== event.documentId || reply?.revision !== event.revision
          || reply?.id !== event.id || reply?.result?.stale || reply?.result?.state === "stale") {
        throw new ReviewError("Stale receipt. Reload the session to check the outcome.");
      }
      current.registry.resolve(event, current);
      return reply;
    }

    async function start(name, opener, approved) {
      if (reason(name) || review || life.signal.aborted) return;
      const ticket = ++generation;
      pending = name;
      if (name === "preview") preview.textContent = "";
      controls();
      note.textContent = "Pending…";
      try {
        const event = eventFor(name, true);
        if (approved && JSON.stringify(approved) !== JSON.stringify(event)) throw new ReviewError("Selection changed.");
        if (name === "csv") {
          csv.hidden = !csv.hidden;
          expand.setAttribute("aria-expanded", String(!csv.hidden));
          if (!csv.hidden) path.focus();
          note.textContent = "";
          return;
        }
        if (!approved && descriptor(name).confirmation === "required") {
          const confirmation = WorkspaceRoutes.confirmationSignal(doc);
          const lines = describe(name, event.request);
          if (name === "queue" || name === "wdgwars") {
            const { result } = await respond(eventFor(name, false), ticket);
            if (confirmation.aborted) throw new ReviewError("Review cancelled.");
            if (withheld(result) || result?.error !== "confirm_required" || result.queued !== 0) {
              throw new ReviewError("Share review unavailable. Check the queue.");
            }
            lines.push(...(result.reasons || []), ...(result.notes || []));
            if (name === "queue" && selected().includes("wardrift")
                && files().some(file => /aircraft\.json\.gz$/i.test(file))) {
              const report = await respond(eventFor("preview"), ticket);
              lines.push(...previewLines(report.result, files(), selected()));
            }
          }
          if (generation !== ticket) return;
          if (confirmation.aborted) throw new ReviewError("Review cancelled.");
          review = { name, opener, event };
          note.textContent = "";
          heading.textContent = name === "queue" ? "Share these files with the selected services?" : label(name);
          scope.textContent = ["Simulation · " + event.documentId + " · Revision " + event.revision, ...lines].join("\n");
          accept.textContent = label(name);
          dialog.showModal();
          back.focus();
          return;
        }
        if (name === "sign-in") password.value = "";
        const reply = await respond(event, ticket);
        if (generation !== ticket) return;
        const text = resultText(name, reply.result, event.request);
        if (!withheld(reply.result)) {
          if (reply.snapshot) snapshot = reply.snapshot;
          if (name === "refresh" && reply.result?.services) snapshot = { ...snapshot, stats: reply.result };
          if (reply.snapshot || name === "refresh") draw();
        }
        note.textContent = label(name) + " · " + text;
      } catch (error) {
        if (generation === ticket) note.textContent = error instanceof ReviewError
          ? error.message : "Response unavailable. Check the session before trying again.";
      } finally {
        if (generation === ticket) {
          pending = null;
          controls();
          if (!dialog.open && !opener.disabled && doc.activeElement === doc.body) opener.focus();
        }
      }
    }

    function confirm() {
      if (!review) return;
      const { name, opener, event } = review;
      cancel();
      start(name, opener, event);
    }

    function update(next) {
      if (life.signal.aborted || next.documentId !== initial.documentId
          || !Number.isSafeInteger(next.revision) || next.revision <= (current?.revision ?? -1)) return false;
      const outstanding = pending;
      const changed = current && (current.role !== next.role || current.host !== next.host);
      current = next;
      cancel();
      snapshot = {};
      if (!denied("state")) {
        eventFor("state");
        snapshot = current.fixture;
      }
      if (changed || denied("csv")) {
        paths.value = path.value = "";
        for (const check of checks.values()) check.checked = false;
        donate.checked = false;
        csv.hidden = true;
        expand.setAttribute("aria-expanded", "false");
      }
      key.value = user.value = password.value = "";
      note.textContent = outstanding && !denied("state") ? "Stale receipt. Check the current ledger." : "";
      preview.textContent = "";
      title.textContent = descriptor("state")?.label || "Sharing";
      draw();
      controls();
      return true;
    }

    page.oninput = edit;
    path.onkeydown = event => {
      if (event.key !== "Enter" || event.isComposing || event.ctrlKey || event.altKey || event.metaKey) return;
      event.preventDefault();
      if (!event.repeat) (provider.value === "wigle" ? upload : wars).click();
    };
    doc.addEventListener("cancelConfirmation", () => { if (review) cancel(); }, { signal: life.signal });
    doc.addEventListener("deviceChanged", cancel, { signal: life.signal });
    update(initial);
    return { update, destroy() {
      life.abort();
      cancel();
      key.value = user.value = password.value = "";
      page.remove();
    } };
  }

  return { version: 1, mount, receipt, previewLines, queueResult };
});
