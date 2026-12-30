(function (root) {
  "use strict";

  const text = value => typeof value === "string" ? value.trim() : "";
  const count = value => Number.isSafeInteger(value) && value >= 0 ? value : "Unknown";
  const list = value => Array.isArray(value) ? value : [];

  function current(reading, now) {
    const age = now - reading?.at * 1000;
    return Number.isFinite(reading?.at) && age >= 0 && age < reading.good_for * 1000
      ? reading.value : null;
  }

  function total(value) {
    const n = count(value?.n);
    if (value?.complete === true) return n;
    return n > 0 ? n + "+" : "Unknown";
  }

  function boardReasons(state) {
    const running = list(state?.still_running).map(job =>
      job?.port + " · No stop observed for " + list(job?.what).join(", "));
    const unknown = list(state?.not_known).map(item => ({
      lost: item?.why === "ended_running" || item?.why === "ended_armed",
      words: text(item?.words) || "Missing device evidence.",
    }));
    return {running, unknown};
  }

  function safetyLines(safety) {
    const {running, unknown} = boardReasons(safety);
    return running.concat(unknown.filter(item => item.lost).map(item => item.words));
  }

  function lamp(state, consent = false) {
    const reasons = [];
    if (consent) reasons.push("Broadcast or macro consent is active on this page.");
    for (const rule of list(state?.armed_rules)) reasons.push("Active rule · " + rule);
    for (const board of list(state?.armed_boards)) {
      if (board?.state === "armed") reasons.push(board.port + " reported armed.");
    }
    const {running, unknown} = boardReasons(state);
    reasons.push(...running);
    const armed = reasons.length > 0;
    for (const item of unknown) reasons.push(item.words);
    // The server also sets armed=true when it cannot establish certainty.
    const complete = ["not_known", "armed_boards", "armed_rules", "still_running"]
      .every(key => state?.[key] === undefined || Array.isArray(state[key]));
    const safe = state?.armed === false && state.sure === true && complete && !reasons.length;
    if (!reasons.length) reasons.push(safe ? "The app reports all clear." : "No certain reading.");
    return { label: armed ? "ARMED" : safe ? "SAFE" : "NOT SURE", reasons };
  }

  const outcomes = new Map([
    ["sent", "Sent"], ["owed", "Owed"], ["sending", "Sending"], ["withdrawn", "Withdrawn"],
    ["already_stopping", "Already sending"], ["held", "Held"], ["skipped", "Skipped"],
    ["busy", "Busy"], ["broken_link", "Broken link"], ["partly", "Partly written"],
  ]);

  function boardRow(board, status = board.status) {
    let outcome = outcomes.get(status) || "Unknown";
    if (status === "failed" || status === "not_sent") {
      if (Number.isInteger(board.written) && board.written > 0) outcome = "Partly written";
      else if (board.kind === "busy") outcome = "Busy";
      else if (board.kind === "not_connected" || board.kind === "broken_link") outcome = "Broken link";
      else outcome = "Failed";
    }
    const notes = [];
    if (outcome === "Partly written") {
      notes.push(count(board.written) + " of " + count(board.of) + " lines written.");
    }
    if (board.firmware_chosen === true) notes.push("Firmware chosen manually.");
    if (board.firmware_unproven === true) notes.push("Firmware unverified.");
    const detail = text(board.detail) || text(board.reason) || text(board.kind).replaceAll("_", " ");
    if (detail) notes.push(detail);
    else if (outcome === "Skipped") notes.push("Reason unknown.");
    if (text(board.said)) notes.push("Device reply · " + board.said);
    return {
      port: board.port, firmware: text(board.firmware) || "Unknown",
      outcome, details: notes.join(" "), confirmed: status === "sent" && board.stop_confirmed === true,
      owedId: board.owed_id,
    };
  }

  // STOP ALL also stops this app's network scans, whatever became of the boards.
  function scans(body) {
    if (!body || !Object.hasOwn(body, "scans_stopped")) return {};
    const stopped = body.scans_stopped;
    if (!Array.isArray(stopped)) {
      return { scans: "Network scans: not known whether they were asked to stop. Check Hosts." };
    }
    return stopped.length ? { scans: stopped.length +
      (stopped.length === 1 ? " network scan" : " network scans") + " asked to stop." } : {};
  }

  // STOP ALL for every board also asks this app's own work to stop, by the names the activity
  // log gives it (static/activity_log.js). It says what was asked, not what has stopped.
  const listed = items => items.length < 2 ? items.join("") :
    items.slice(0, -1).join(", ") + " and " + items[items.length - 1];

  function work(body, labels) {
    if (!body) return {};
    const asked = [], unknown = [];
    const label = name => Object.hasOwn(labels, name) ? labels[name] : "other work in the app";
    if (body.macro_stopped === true) asked.push(label("macro"));
    else if (body.macro_stopped === null) unknown.push("a macro being played");
    if (Array.isArray(body.field_stopped)) {
      for (const name of body.field_stopped) asked.push(label(name));
    } else if (body.field_stopped === null) unknown.push("the app's field work");
    const words = [];
    if (asked.length) words.push("Also asked to stop in the app: " + listed([...new Set(asked)]) + ".");
    if (unknown.length) {
      words.push("Not known whether " + listed(unknown) + (unknown.length === 1 ? " was" : " were") +
        " asked to stop.");
    }
    return words.length ? { work: words.join(" ") } : {};
  }

  function receipt(status, body, devices = [], labels = {}) {
    const skipped = status === 409 ? body?.skipped : body?.skipped_boards;
    const valid = row => text(row?.port);
    const results = status === 409 ? [] : body?.results;
    if ((status === 200 || status === 409) && Array.isArray(results) && results.every(valid)
        && (skipped === undefined || (Array.isArray(skipped) && skipped.every(valid)))
        && (results.length || Array.isArray(skipped))) {
      const rows = results.map(result => boardRow(result))
        .concat(list(skipped).map(board => boardRow(board, "skipped")));
      return { rows, note: text(body.error) || (rows.length ? "" : "No boards reported."),
        ...scans(body), ...work(body, labels) };
    }
    if ([400, 401, 403, 503].includes(status)) {
      return { rows: [], note: "Request refused (" + status + "). " + text(body?.error),
        ...scans(body), ...work(body, labels) };
    }
    return {
      rows: devices.map(device => boardRow(device, "unknown")),
      note: "Delivery unknown. No readable receipt. Check the connection.",
    };
  }

  function stopLog({ fetch, initial, requestWithdrawal, csrf = () => "", now = () => new Date() }, changed = () => {}) {
    const presses = [];
    const pending = new Set();
    const latest = new Map();
    const byId = new Map();
    let withdrawal = "";

    async function post(path, payload) {
      let status = 0;
      try {
        const response = await fetch(path, {
          method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
          body: JSON.stringify(payload),
        });
        status = response.status;
        return { status, body: await response.json() };
      } catch {
        return { status, body: null };
      }
    }

    // A port may have another stop queued before an older receipt arrives.
    const rank = state => state === "owed" ? 0 : state === "sending" ? 1 : 2;
    function updateOwed(stops) {
      for (const stop of list(stops)) {
        if (!text(stop?.port) || !Number.isSafeInteger(stop.owed_id) || stop.owed_id <= 0) continue;
        const old = byId.get(stop.owed_id);
        if (old && (old.port !== stop.port || rank(old.state) >= rank(stop.state))) continue;
        byId.set(stop.owed_id, stop);
        if ((latest.get(stop.port)?.owed_id ?? 0) <= stop.owed_id) latest.set(stop.port, stop);
      }
      for (const press of presses) {
        press.rows = press.rows.map(row => {
          const stop = byId.get(row.owedId);
          if (stop?.port !== row.port || !["Owed", "Sending"].includes(row.outcome)
              || stop.state === "owed") return row;
          return boardRow(stop, stop.state);
        });
      }
      changed();
    }

    async function press(devices = []) {
      const entry = {
        number: presses.length + 1, time: now().toLocaleTimeString(), note: "Sending",
        rows: devices.map(device => boardRow(device, "sending")),
      };
      presses.unshift(entry);
      const request = post("/api/broadcast/intent", { verb: "stop_all" });
      changed();
      const { status, body } = await request;
      Object.assign(entry, receipt(status, body, devices, initial?.jobLabels));
      if (status === 200 || status === 409) updateOwed(body?.owed_stops);
      else changed();
    }

    async function withdraw({ port, owed_id }) {
      const stop = latest.get(port);
      if (stop?.state !== "owed" || stop.owed_id !== owed_id || pending.has(owed_id)) return;
      pending.add(owed_id);
      withdrawal = "Withdrawal pending for " + port + ".";
      changed();
      const data = { port, owed_id };
      const { status, body, shown } = requestWithdrawal ? await requestWithdrawal(data)
        : await post("/api/broadcast/owed/withdraw", data);
      pending.delete(owed_id);
      const ended = body?.stop;
      const withdrawn = status === 200 && ended?.port === port && ended.owed_id === owed_id
        && ended.state === "withdrawn";
      withdrawal = withdrawn ? "Withdrawn for " + port + "." :
        text(body?.error) || "Withdrawal unknown. Check the latest receipt.";
      if (status === 200 || status === 409) {
        updateOwed([...(withdrawn ? [ended] : []), ...list(body?.owed_stops)]);
      } else changed();
      shown?.();
    }

    return { presses, latest, pending, press, withdraw, updateOwed, get withdrawal() { return withdrawal; } };
  }

  const icons = {
    devices: "M2 4h16v11H2ZM6 8h2m4 0h2M6 15v2m8-2v2",
    open: "M2 16V4h6l2 2h7v3M2 16l3-7h13l-3 7Z",
    save: "M3 3h11l3 3v11H3ZM7 3v5h6V3M6 17v-6h8v6",
    start: "M5 3l12 7-12 7Z",
    stop: "M4 4h12v12H4Z",
    restart: "M16 7a7 7 0 1 0 0 6M16 3v5h-5",
    find: "M14 8a6 6 0 1 1-12 0 6 6 0 1 1 12 0Zm-2 4 6 6",
    export: "M2 12v5h16v-5M10 13V2M6 6l4-4 4 4",
    detach: "M9 4H3v13h13v-6M8 12l9-9M11 3h6v6",
    emergency: "M7 2h6l5 5v6l-5 5H7l-5-5V7ZM7 7h6v6H7Z",
    settings: "M2 6h4m4 0h8M6 4h4v4H6ZM2 14h8m4 0h4m-8-2h4v4h-4Z",
  };

  function pick(alerts, {now, dismissed}) {
    return alerts?.value?.find(row => {
      if (dismissed(row.id)) return false;
      if (row.severity === "urgent") {
        return row.state === "new" || row.state === "acknowledged" ||
          row.state === "cleared" && now - row.last <= 30;
      }
      if (row.severity === "warning") return row.state === "new";
      return row.kind === "detection" && (row.state === "new" || row.state === "shown") &&
        now - row.at <= 30 && alerts.temporary === false && alerts.scheduled_until == null;
    }) || null;
  }

  const noticeLevel = value => value?.[0]?.toUpperCase() + value?.slice(1);
  function driveNotices(alerts) {
    if (!alerts?.value) return "Notices unknown";
    const summary = [];
    const fault = alerts.value.find(row => row.sources?.includes("Recorder") &&
      ["new", "acknowledged"].includes(row.state));
    if (fault) summary.push(noticeLevel(fault.severity));
    const drive = alerts.current;
    if (drive?.phase === "discarded") summary.push("Recording discarded");
    else if (drive) {
      const total = key => drive.rows.reduce((n, row) => n + row[key], 0);
      if (drive.phase === "finishing") summary.push("Finishing");
      if (["ended", "incomplete"].includes(drive.phase)) {
        summary.push("Last drive " + total("notices") + " notices");
        if (drive.phase === "incomplete") summary.push("Incomplete");
      } else summary.push(total("notices") + " notices, " + total("held") + " held");
    } else if (alerts.complete && !alerts.value.length) summary.push("No notices");
    if (!alerts.complete) summary.push("Notices unknown");
    if (alerts.scheduled_until) summary.push("Quiet until " + alerts.scheduled_until);
    if (alerts.temporary_until) {
      const end = new Date(alerts.temporary_until * 1000);
      summary.push("Quiet until " + end.toTimeString().slice(0, 5) + " for everyone");
    } else if (alerts.temporary) summary.push("Quiet");
    return summary.join(" · ");
  }

  function noticePresenter(doc, {receiptKey, openAlerts}) {
    const get = id => doc.getElementById(id);
    const root = get("field-banner-root");
    const line = get("notice-announcement");
    const level = root.querySelector("strong");
    const words = get("notice-message");
    const details = get("notice-details");
    const hide = get("notice-dismiss");
    const hint = get("notice-storage");
    const life = new AbortController();
    const options = {signal: life.signal};
    const listeners = new Set();
    const announced = new Set();
    const key = "workspace.notices." + receiptKey;
    let instance, alerts, visible, press, since, placement;
    let stale = false;
    let ids = new Set();
    let local = !receiptKey;
    const dismissed = id => ids.has(id);
    const blocked = () => !!doc.querySelector('dialog[open], [role="dialog"]:not([hidden]), ' +
      '[role="menu"]:not([hidden], [popover]), [role="menu"]:popover-open');
    const focusTab = () => get("dock-tab-alerts")?.focus();
    const write = (node, text) => { if (node.textContent !== text) node.textContent = text; };

    function storage(action) {
      if (local) return;
      try { action(doc.defaultView.sessionStorage); }
      catch (error) {
        local = true;
        console.warn("Dismissal lasts on this page.", error);
      }
    }

    function save() {
      storage(store => {
        if (ids.size) store.setItem(key, JSON.stringify({instance, ids: [...ids]}));
        else store.removeItem(key);
      });
    }

    function controls() {
      const off = blocked() || stale || !visible;
      details.disabled = hide.disabled = off;
      if (off) {
        since = null;
        write(line, "");
        return;
      }
      since ??= Date.now();
      if (!announced.has(visible.id)) {
        announced.add(visible.id);
        line.textContent = level.textContent + " · " + words.textContent;
      }
    }

    function draw(refreshList = true) {
      const next = stale ? visible : pick(alerts, {now: Date.now() / 1000, dismissed});
      if (next?.id !== visible?.id) {
        since = null;
        write(line, "");
      }
      visible = next;
      const focused = root.contains(doc.activeElement);
      root.hidden = !visible && !stale;
      root.dataset.id = visible?.id || "";
      root.dataset.severity = visible?.severity || "";
      write(level, visible ? noticeLevel(visible.severity) : "");
      const message = visible ? visible.message + (visible.state === "cleared" ? " Cleared." : "") +
        (visible.count > 1 ? " × " + visible.count : "") : "";
      write(words, stale ? ["Last known · notices unavailable", message].filter(Boolean).join(" · ") : message);
      hint.hidden = !local || !visible;
      controls();
      if (focused && (!visible || stale)) focusTab();
      if (refreshList) for (const drawList of listeners) drawList(alerts, stale);
    }

    function update(reading, run) {
      const changed = run !== instance || (reading?.value ? alerts !== reading || stale :
        !stale || reading?.unknown_because !== alerts?.unknown_because);
      if (!run && run === instance) return;
      if (run !== instance) {
        alerts = visible = press = null;
        ids.clear();
        announced.clear();
        instance = run;
        if (run) storage(store => {
          const saved = JSON.parse(store.getItem(key) || "null");
          if (saved?.instance === run && Array.isArray(saved.ids)) ids = new Set(saved.ids);
          else if (saved) store.removeItem(key);
        });
        else save();
      }
      stale = !!run && !reading?.value;
      if (stale && reading?.unknown_because) {
        alerts = {...alerts, unknown_because: reading.unknown_because, complete: false};
      }
      if (run && !stale) {
        alerts = reading;
        if (alerts.complete) {
          const kept = new Set(alerts.value.map(row => row.id));
          const size = ids.size;
          for (const id of ids) if (!kept.has(id)) ids.delete(id);
          for (const id of announced) if (!kept.has(id)) announced.delete(id);
          if (size !== ids.size) save();
        }
        const position = alerts.placement === "top" ? "document" : "dock";
        if (position !== placement) {
          placement = position;
          const anchor = get(position);
          if (root.nextElementSibling !== anchor) {
            if (anchor.parentNode.moveBefore) anchor.parentNode.moveBefore(root, anchor);
            else anchor.before(root);
          }
        }
      }
      draw(changed);
    }

    function change(id, hide) {
      if (stale || blocked() || !alerts?.value.some(row => row.id === id)) return;
      if (hide) ids.add(id);
      else ids.delete(id);
      save();
      draw();
    }

    const dismiss = id => change(id, true);
    const restore = id => change(id, false);
    for (const button of [hide, details]) {
      button.addEventListener("pointerdown", () => {
        press = {button, id: visible?.id};
      }, options);
      button.addEventListener("pointercancel", () => { press = null; }, options);
      button.addEventListener("click", event => {
        if (!visible || stale || blocked()) return;
        // A touch click may follow pointerup on a later turn.
        if (event.detail && (!press || press.button !== button || press.id !== visible.id)) return;
        press = null;
        if (button === hide) dismiss(visible.id);
        else openAlerts(visible.id, button);
      }, options);
    }
    doc.addEventListener("keydown", event => {
      if (event.key !== "F8" || !event.shiftKey || event.altKey || event.metaKey || event.ctrlKey ||
          event.repeat || event.defaultPrevented || event.isComposing || !visible || stale || blocked() ||
          since == null || Date.now() - since < 1000 || event.target.isContentEditable ||
          event.target.closest?.('input, textarea, select, [role="textbox"], [role="combobox"], [data-terminal], [role="terminal"], ' +
            '#dock-tab-terminal-pane, [role="grid"], [role="treegrid"], dialog, [role="menu"], [role="menubar"]')) return;
      event.preventDefault();
      dismiss(visible.id);
    }, options);
    const observer = new MutationObserver(() => {
      if (visible && hide.disabled !== (stale || blocked())) controls();
    });
    observer.observe(doc.body, {subtree: true, childList: true, attributes: true, attributeFilter: ["open", "hidden"]});
    doc.addEventListener("toggle", controls, {...options, capture: true});
    return {update, dismiss, restore, dismissed,
      subscribe(drawList) {
        listeners.add(drawList);
        drawList(alerts, stale);
        return () => listeners.delete(drawList);
      },
      destroy() {
        observer.disconnect();
        life.abort();
        listeners.clear();
      }
    };
  }

  function mount(doc, adapters = {}) {
    const get = id => doc.getElementById(id);
    const config = JSON.parse(get("frame-config").textContent);
    const life = new AbortController();
    const listen = (node, name, handler, capture = false) =>
      node.addEventListener(name, handler, {capture, signal: life.signal});
    const dialog = get("details");
    const popup = get("popup");
    const picker = get("device");
    const emergency = get("stop-all");
    const showPlan = get("show-stop-plan");
    const plan = get("stop-plan");
    const planStatus = get("plan-status");
    const planContent = get("plan-content");
    let planRead = 0;
    const notices = noticePresenter(doc, {receiptKey: adapters.initial?.receiptKey,
      openAlerts: adapters.openAlerts || (() => emit("openDock", {pane: "alerts"}))});
    const safetyRoot = get("field-safety-root");
    const safetyText = safetyRoot.querySelector("span");
    const safetyDetails = safetyRoot.querySelector("button");
    const now = adapters.now || (() => new Date());
    const log = stopLog(adapters, renderResults);
    let snapshot = { documentId: "inventory", revision: -1 };
    let boards = null;
    let online = false;
    const waiting = {reason: "Waiting for a current safety reading."};
    let evidence = {...waiting};
    let lastSafety = [];
    let status;
    let activityTimer;
    let expiry;
    let review = null;
    let menu = null;
    let returnTo;

    function make(tag, words, className) {
      const node = doc.createElement(tag);
      if (words !== undefined) node.textContent = words;
      if (className) node.className = className;
      return node;
    }

    function icon(name) {
      const ns = "http://www.w3.org/2000/svg";
      const svg = doc.createElementNS(ns, "svg");
      const path = doc.createElementNS(ns, "path");
      svg.setAttribute("viewBox", "0 0 20 20");
      svg.setAttribute("aria-hidden", "true");
      path.setAttribute("d", icons[name]);
      svg.append(path);
      return svg;
    }

    function emit(name, detail = {}) {
      const { documentId, revision } = snapshot;
      if (name === "reconnect" || name === "cancelConfirmation") adapters.emit?.(name, detail);
      doc.dispatchEvent(new CustomEvent(name, { detail: { documentId, revision, ...detail } }));
    }

    function setEvidence(next) {
      evidence = next;
      drawLamp();
    }

    function setStatus(next) {
      if (life.signal.aborted || !online) return false;
      if (next.operator === false && (status?.operator ?? snapshot.role === "operator")) hidePlan();
      status = next;
      drawActivity();
      const reading = next.safety;
      if (reading?.value && Number.isFinite(reading.at) && reading.good_for > 0) {
        setEvidence({value: reading.value, at: new Date(reading.at * 1000),
          lifetime: reading.good_for * 1000, source: "Workspace status"});
      } else {
        setEvidence({reason: reading?.unknown_because || "No safety reading."});
      }
      return true;
    }

    function drawLamp() {
      clearTimeout(expiry);
      const elapsed = now() - evidence.at;
      const lifetime = evidence.lifetime;
      if (evidence.at) {
        if (elapsed >= 0 && elapsed < lifetime) {
          expiry = setTimeout(drawLamp, lifetime - elapsed);
        } else {
          evidence = {reason: elapsed >= lifetime ? "Safety reading expired. Status feed lost." : "Reading time unknown."};
        }
      }
      const safety = evidence.value;
      const reading = lamp(safety, snapshot.consent === true
        || doc.querySelector("#bc-consent:checked, #macro-consent:checked") !== null);
      const age = Math.floor(elapsed / 1000);
      const origin = evidence.reason || evidence.source + " · " +
        age + " s ago · valid for " + lifetime / 1000 + " s";
      const button = get("lamp");
      button.textContent = reading.label;
      button.dataset.state = reading.label;
      button.title = [origin, ...reading.reasons].join(" ");
      if (!dialog.open || review) return;
      const details = get("evidence");
      details.replaceChildren(make("p", reading.label + " · " + origin));
      for (const reason of reading.reasons) details.append(make("p", reason));
      if (!safety) {
        for (const reason of lastSafety) details.append(make("p", "Last known · " + reason));
      }
      for (const device of list(picked().devices)) {
        const board = list(safety?.armed_boards).find(item => item?.port === device.port);
        details.append(make("p", [device.label || device.id, device.link || "Unknown",
          board?.state, device.battery, device.sd, device.gps].filter(Boolean).join(" · ")));
      }
    }

    function refreshSafety() {
      if (life.signal.aborted || !online) return;
      setEvidence(waiting);
      return adapters.refreshStatus?.();
    }

    function statusFailed(reason, denied = false) {
      if (life.signal.aborted || !online) return;
      if (status) status = {...status, safety: null, alerts: null, operator: !denied && status.operator};
      if (denied) {
        hidePlan();
        notices.update(null, null);
      }
      drawActivity();
      setEvidence({reason});
    }

    let decideWithdrawal;
    function confirmWithdrawal(data, consequences) {
      const stop = log.latest.get(data.port);
      if (dialog.open || stop?.state !== "owed" || stop.owed_id !== data.owed_id) return false;
      openDialog(stop);
      get("evidence").textContent = "Withdraw stop " + stop.owed_id + " for " + stop.port
        + "? " + consequences;
      return new Promise(resolve => { decideWithdrawal = resolve; });
    }

    function closeDialog() {
      decideWithdrawal?.(false);
      decideWithdrawal = null;
      review = null;
      dialog.close();
      (returnTo?.isConnected ? returnTo : emergency).focus();
    }

    function openDialog(stop) {
      returnTo = doc.activeElement;
      review = stop;
      get("dialog-title").textContent = stop ? "Withdraw owed stop · WRITES" : "Safety evidence";
      get("withdraw").hidden = !stop;
      get("refresh").hidden = !!stop || !online || !adapters.fetch;
      get("cancel").textContent = stop ? "Cancel" : "Close";
      if (stop) {
        get("evidence").textContent = "Withdraw stop " + stop.owed_id + " for " + stop.port
          + "? This removes the pending request. The board may keep transmitting.";
      }
      dialog.showModal();
      get("cancel").focus();
      drawLamp();
    }

    // Restore display evidence only. A previous press never authorizes a retry.
    function restoreReceipts() {
      if (!snapshot.receiptKey) return;
      try {
        const saved = JSON.parse(doc.defaultView.sessionStorage.getItem("workspace.stop"));
        if (saved?.session !== snapshot.receiptKey || !Array.isArray(saved.presses) ||
            !saved.presses.every(entry => Array.isArray(entry?.rows) &&
              entry.rows.every(row => text(row?.port)))) return;
        for (const entry of saved.presses) {
          if (entry.note === "Sending") entry.note = "Delivery unknown. Check the connection.";
          log.presses.push(entry);
        }
        get("receipts").hidden = false;
        log.updateOwed(saved.owed);
      } catch {
        // Storage may be disabled. Live stop controls remain available.
      }
    }

    // Acts an earlier document sent whose results it never showed. Stored text is data: it is
    // cut short and set as text, and an entry of any other shape is dropped.
    async function restoreUnseen() {
      const key = "workspace.unseen";
      const clip = value => text(value).slice(0, 80);
      let storage, items;
      try {
        storage = doc.defaultView.sessionStorage;
        const saved = JSON.parse(storage.getItem(key));
        if (!snapshot.receiptKey || saved?.session !== snapshot.receiptKey) return;
        items = list(saved.items).filter(entry => text(entry?.key) && clip(entry.label) &&
          clip(entry.page) && Number.isFinite(entry.time) &&
          (entry.port === undefined || clip(entry.port)));
        storage.setItem(key, JSON.stringify({session: snapshot.receiptKey, items}));
      } catch {
        return;
      }
      if (items.some(item => item.leaving)) {
        const released = await adapters.outcomes.released(items);
        if (life.signal.aborted) return;
        for (const entry of released) adapters.outcomes.shown({...entry, heard: true});
        items = items.filter(entry => !released.includes(entry));
      }
      for (const entry of items) {
        const page = clip(entry.page);
        const line = make("p", clip(entry.label) + " was sent from " + page +
          (entry.port === undefined ? "" : " for port " + clip(entry.port)) + " at " +
          new Date(entry.time).toLocaleTimeString() + " and its result was not seen. It may have run. " +
          "Check " + page + " before you repeat it. ", "warning unseen-line");
        const dismiss = make("button", "Dismiss");
        dismiss.type = "button";
        listen(dismiss, "click", () => {
          line.remove();
          try {
            const saved = JSON.parse(storage.getItem(key));
            storage.setItem(key, JSON.stringify({session: snapshot.receiptKey,
              items: list(saved?.items).filter(item => item?.key !== entry.key)}));
          } catch {
            get("command-announcement").textContent = "The line will come back on the next page.";
          }
        });
        line.append(dismiss);
        get("receipts").insertBefore(line, get("owed"));
        get("receipts").hidden = false;
        get("history").hidden = true;
      }
    }

    function renderResults() {
      if (snapshot.receiptKey) {
        const owed = Array.from(log.latest.values(), ({port, owed_id, state}) =>
          ({port, owed_id, state}));
        try {
          doc.defaultView.sessionStorage.setItem("workspace.stop",
            JSON.stringify({session: snapshot.receiptKey, presses: log.presses, owed}));
        } catch {
          get("command-announcement").textContent = "Stop history is available only on this page.";
        }
      }
      const active = doc.activeElement.dataset.owed;
      const owed = get("owed");
      owed.replaceChildren();
      for (const stop of log.latest.values()) {
        if (stop.state !== "owed") continue;
        if (!owed.childElementCount) owed.append(make("h3", "Owed STOP ALL"));
        const line = make("div", stop.port + " · Waiting for the port", "owed-line");
        const button = make("button", "Withdraw · WRITES");
        button.dataset.owed = stop.owed_id;
        const reason = adapters.invoke && !adapters.requestWithdrawal && (snapshot.registry
          ? snapshot.registry.reason("withdraw", snapshot) : "Command list unavailable.");
        button.disabled = !!reason || log.pending.has(stop.owed_id);
        if (reason) button.title = reason;
        else if (button.disabled) button.textContent = "Withdrawal pending";
        button.addEventListener("click", () => adapters.requestWithdrawal ? log.withdraw(stop) : openDialog(stop));
        line.append(button);
        owed.append(line);
        if (active === button.dataset.owed) button.focus();
      }
      if (review && log.latest.get(review.port) !== review) closeDialog();
      get("withdrawal").textContent = log.withdrawal;
      const presses = get("presses");
      presses.replaceChildren();
      for (const entry of log.presses) {
        const title = "Press " + entry.number + " · " + entry.time;
        const total = entry.rows.length;
        const summary = title + " · " + total + (total === 1 ? " board" : " boards");
        const notes = [entry.note, entry.scans, entry.work].filter(Boolean).join(" ");
        if (entry === log.presses[0]) {
          const sent = entry.rows.filter(row => row.outcome === "Sent").length;
          const confirmed = entry.rows.filter(row => row.confirmed).length;
          const progress = entry.note || (sent + " of " + total
            + " reported sent in full · " + confirmed + " confirmed stops");
          get("stop-status").textContent = ["Latest request", progress, entry.scans, entry.work]
            .filter(Boolean).join(" · ");
          const firstStop = get("first-use-stop-result");
          if (firstStop) firstStop.textContent = get("stop-status").textContent;
        }
        if (!entry.rows.length) {
          presses.append(make("h3", title), make("p", notes));
          continue;
        }
        const table = make("table");
        table.createCaption().textContent = summary + " " + notes;
        table.setAttribute("aria-rowcount", total + 1);
        const head = table.createTHead().insertRow();
        for (const { label } of config.receipts.fields) {
          const th = make("th", label);
          th.scope = "col";
          head.append(th);
        }
        const body = table.createTBody();
        for (const row of entry.rows) {
          const tr = body.insertRow();
          tr.dataset.key = row[config.receipts.rowKey];
          const name = make("th", row.port);
          name.scope = "row";
          tr.append(name);
          tr.insertCell().textContent = row.firmware;
          tr.insertCell().textContent = row.outcome;
          const evidence = tr.insertCell();
          evidence.textContent = row.confirmed ? "Confirmed" : "Unconfirmed";
          evidence.className = row.confirmed ? "valid" : "warning";
          tr.insertCell().textContent = row.details;
        }
        const container = make("div", undefined, "table-scroll");
        container.tabIndex = 0;
        container.append(table);
        presses.append(container);
      }
    }

    function hidePlan() {
      planRead++;
      plan.hidden = true;
      showPlan.setAttribute("aria-expanded", "false");
      planStatus.textContent = "";
      planContent.replaceChildren();
    }

    async function readPlan() {
      if (!online || !adapters.fetch) return;
      const read = ++planRead;
      plan.scrollTop = 0;
      planStatus.textContent = "Reading plan…";
      planContent.replaceChildren();
      let body;
      try {
        const response = await adapters.fetch("/api/broadcast/intents?view=stop_plan", {
          credentials: "same-origin", cache: "no-store",
        });
        if (response.status === 200) body = await response.json();
      } catch {
        body = null;
      }
      if (read !== planRead) return;
      const rows = body?.stop_plan;
      if (!Array.isArray(rows) || !rows.every(row => text(row?.port) && text(row?.words)) ||
          typeof body.note !== "string") {
        planStatus.textContent = "The plan could not be read. STOP ALL is not affected.";
        return;
      }
      planStatus.textContent = "";
      planContent.append(make("time", "Read at " + now().toLocaleTimeString()));
      if (rows.length) {
        const boards = make("ul");
        for (const row of rows) boards.append(make("li", row.words));
        planContent.append(boards);
      } else {
        planContent.append(make("p", "No board is connected."));
      }
      planContent.append(make("p", body.note));
    }

    function requestStop() {
      if (dialog.open) closeDialog();
      closeMenu();
      emit("cancelConfirmation");
      get("receipts").hidden = false;
      get("history").hidden = true;
      doc.querySelector("main").scrollTop = 0;
      get("receipts").scrollTop = 0;
      const sent = log.press(list(picked().devices).filter(device => device.port));
      if (!plan.hidden) {
        planRead++;
        plan.scrollTop = 0;
        planStatus.textContent = planContent.childElementCount
          ? "This plan was read before the last STOP ALL press."
          : "The plan was requested before the last STOP ALL press. Refresh the plan.";
      }
      emit("stopRequested", { press: log.presses[0].number });
      return sent.finally(() => { refreshSafety(); });
    }

    function choose(deviceId) {
      if (online) emit("deviceChanged", { deviceId });
      picker.value = picked().currentDevice || "";
    }

    function update(next) {
      if (next.documentId === snapshot.documentId && next.revision <= snapshot.revision) return;
      if (review) closeDialog();
      const initial = snapshot.revision < 0;
      online = next.connected === true;
      showPlan.hidden = !online || !adapters.fetch;
      if (!online || next.receiptKey !== snapshot.receiptKey || next.role !== snapshot.role ||
          next.denied || next.locked) hidePlan();
      if (!online && status) status = {...status, safety: null, alerts: null};
      if (next.role === "viewer") {
        notices.update(null, null);
        if (status) status = {...status, alerts: null, operator: false};
      }
      if (online || snapshot.revision < 0) snapshot = next;
      else snapshot = { ...snapshot, revision: next.revision };
      get("connection").textContent = online ? "Connected" : "Offline · Snapshot frozen";
      get("connection").className = online ? "" : "warning";
      get("reconnect").hidden = online;
      get("session").textContent = [snapshot.session, snapshot.host].filter(Boolean).join(" · ");
      get("breadcrumb").textContent = snapshot.breadcrumb || "Devices / Inventory";
      get("page-name").textContent = snapshot.page || "Inventory";
      drawDevices();
      get("firmware-announcement").textContent = snapshot.firmwareNotice || "";
      get("command-announcement").textContent = snapshot.notice || "";
      if (!online) {
        setEvidence({reason: "Offline. No current safety reading."});
      } else if (initial) {
        drawLamp();
      } else {
        refreshSafety();
      }
      if (online && next.owed_stops) log.updateOwed(next.owed_stops);
    }

    function drawSummary(snapshot) {
      get("warnings").textContent = count(snapshot.warnings) + " warnings";
      get("warnings").className = snapshot.warnings === 0 ? "" : "warning";
      const drive = get("drive");
      drive.hidden = !snapshot.drive;
      if (snapshot.drive) {
        drive.textContent = [snapshot.drive.label || "Drive", count(snapshot.drive.waiting) + " queued",
          snapshot.drive.storageWarning && "Storage warning", snapshot.notices].filter(Boolean).join(" · ");
        drive.className = snapshot.drive.storageWarning ? "warning" : "";
      }
    }

    // The shell's board list, when it has one, fills the picker. It changes without a new
    // document revision.
    function setDevices(devices, currentDevice) {
      boards = { devices, currentDevice };
      drawDevices();
      drawLamp();
    }

    function picked() {
      return boards || snapshot;
    }

    function drawDevices() {
      const { devices: listed, currentDevice } = picked();
      const devices = list(listed);
      const device = devices.find(item => item.id === currentDevice);
      const deviceCount = Array.isArray(listed) ? devices.length : "Unknown";
      get("device-count").textContent = deviceCount;
      const empty = currentDevice && !device ? "Device unavailable"
        : devices.length ? "Choose device" : "No device";
      const placeholder = make("option", empty);
      placeholder.value = "";
      placeholder.disabled = true;
      picker.replaceChildren(placeholder);
      picker.disabled = !online || !devices.length;
      get("device-list").replaceChildren();
      for (const item of devices) {
        const label = (item.label || item.id) + (item.link ? " · " + item.link : "");
        const option = make("option", label + (item.owner ? " · " + item.owner : ""));
        option.value = item.id;
        picker.append(option);
        const button = make("button", label);
        button.title = option.textContent;
        button.disabled = !online;
        button.setAttribute("aria-pressed", item === device);
        button.addEventListener("click", () => choose(item.id));
        get("device-list").append(button);
      }
      picker.value = device?.id || "";
      drawActivity();
      const data = snapshot.document || {};
      get("document-status").textContent = [
        data.file || data.run || snapshot.page || "Inventory",
        count(data.shown) + "/" + count(data.total) + " shown",
        count(data.selected) + " selected", count(data.dropped) + " dropped", data.field,
      ].filter(Boolean).join(" · ");
    }

    function drawSafety(safety) {
      if (safety) lastSafety = safetyLines(safety);
      const more = lastSafety.length - 1;
      const words = lastSafety.length ? (safety ? "" : "Last known · ") + lastSafety[0] +
        (more ? " · " + more + " more" : "") : "";
      if (safetyText.textContent === words) return;
      safetyText.textContent = words;
      safetyDetails.hidden = !words;
    }

    function drawActivity() {
      clearTimeout(activityTimer);
      const {devices, currentDevice} = picked();
      const device = list(devices).find(item => item.id === currentDevice);
      const link = !online ? "Disconnected" : device ? device.link || "Link unknown" : "No device selected";
      const time = +now();
      let delay = 1000;
      const read = name => {
        const reading = status?.[name];
        const value = online ? current(reading, time) : null;
        if (value != null) {
          const remaining = (reading.at + reading.good_for) * 1000 - time;
          delay = Math.max(1, Math.min(delay, Math.ceil(remaining)));
        }
        return value;
      };
      const txLabel = "TX " + total(read("transmitting"));
      const recording = total(read("recordings"));
      const jobs = read("jobs");
      const running = total({n: jobs?.length, complete: status?.jobs?.complete});
      const age = Math.floor(time / 1000 - status?.at);
      get("tx").textContent = txLabel;
      get("activity").textContent = [
        "Live", recording + " recording", running + " running", txLabel,
        device ? (device.label || device.id) + " " + link : link,
        online && count(age) !== "Unknown" ? age + " s ago" : "Age unknown",
      ].join(" · ");
      if (!status) return;
      drawSafety(read("safety"));
      const warnings = read("warnings");
      const drive = read("drive");
      const alerts = read("alerts") || status.alerts?.value === null ? status.alerts : null;
      const restricted = status.operator === false;
      notices.update(alerts, restricted ? null : status.instance);
      drawSummary({warnings: warnings?.length, notices: restricted ? "" : driveNotices(alerts),
        drive: {label: !drive ? "Drive unknown" : drive.active ? "Drive " + drive.state : "Drive",
          waiting: read("uploads")?.waiting, storageWarning: drive?.warnings?.includes("storage")}});
      get("warnings").title = list(warnings).map(row => row.message).join("\n");
      if (online) activityTimer = setTimeout(drawActivity, delay);
    }

    function disabled(button, reason) {
      button.setAttribute("aria-disabled", "true");
      button.title = reason;
      button.setAttribute("aria-description", reason);
    }

    function closeMenu(restore = false) {
      if (!menu) return;
      menu.setAttribute("aria-expanded", "false");
      if (restore) menu.focus();
      menu = null;
      popup.hidden = true;
    }

    function openMenu(button) {
      closeMenu();
      menu = button;
      menu.setAttribute("aria-expanded", "true");
      popup.replaceChildren();
      popup.setAttribute("aria-label", button.textContent);
      const actions = config.commands.filter(item => item.menuPath[0] === button.textContent);
      for (const action of actions) {
        const item = make("button", action.label);
        item.setAttribute("role", "menuitem");
        item.tabIndex = -1;
        if (action.id === "stop-all") {
          item.className = "danger";
          item.append(make("span", action.shortcut));
          item.addEventListener("click", requestStop);
        } else if (action.id === "withdraw") {
          item.append(" · WRITES");
          const target = get("owed").querySelector("button:enabled");
          if (!target) disabled(item, "No waiting stop");
          else item.addEventListener("click", () => {
            closeMenu();
            get("receipts").hidden = false;
            get("history").hidden = true;
            target.focus();
          });
        } else disabled(item, "Unavailable");
        popup.append(item);
      }
      popup.hidden = false;
      popup.style.left = Math.max(0, Math.min(button.getBoundingClientRect().left,
        doc.documentElement.clientWidth - popup.offsetWidth)) + "px";
      popup.firstElementChild.focus();
    }

    const menus = get("menus");
    for (const name of adapters.invoke ? [] : new Set(config.commands.map(item => item.menuPath[0]))) {
      const button = make("button", name);
      button.setAttribute("role", "menuitem");
      button.setAttribute("aria-haspopup", "menu");
      button.setAttribute("aria-expanded", "false");
      button.tabIndex = menus.childElementCount ? -1 : 0;
      button.addEventListener("focus", () => {
        for (const other of menus.children) other.tabIndex = other === button ? 0 : -1;
      });
      button.addEventListener("click", () => menu === button ? closeMenu(true) : openMenu(button));
      menus.append(button);
    }
    doc.querySelector(".stage").prepend(icon("devices"));
    if (!adapters.invoke) {
      get("settings").prepend(icon("settings"));
      disabled(get("settings"), "Settings unavailable");
    }
    for (const button of doc.querySelectorAll(".emergency")) {
      button.prepend(icon("emergency"));
      listen(button, "click", requestStop);
    }
    // The server renders the authorized use notice while it is due. It holds the workspace
    // until accepted. Its own STOP ALL button and Ctrl+Shift+F12 still reach requestStop.
    const notice = get("first-use");
    if (notice) {
      const accept = get("first-use-accept");
      const say = words => { get("first-use-status").textContent = words; };
      let accepted = false;
      if (!notice.matches(":modal")) {
        // Promote the server's open fallback in one turn. close() would queue a close event.
        notice.removeAttribute("open");
        notice.showModal();
      }
      listen(notice, "cancel", event => event.preventDefault());
      listen(doc.defaultView, "keydown", event => {
        if (accepted || event.ctrlKey && event.shiftKey && event.key === "F12") return;
        if (event.key === "Escape") event.preventDefault();
        event.stopImmediatePropagation();
      }, true);
      listen(doc, "stopRequested", ({ detail }) => {
        if (!accepted) say(`STOP ALL requested (press ${detail.press}). A write does not confirm a stop.`);
      });
      listen(accept, "click", async () => {
        accept.disabled = true;
        say("Saving acceptance…");
        try {
          const response = await adapters.fetch("/api/first-run", {
            method: "POST", credentials: "same-origin",
            headers: { "Content-Type": "application/json", "X-CSRF-Token": adapters.csrf() },
            body: "{}",
          });
          const result = await response.json();
          if (!response.ok || result?.due !== false) throw Error("Acceptance unconfirmed.");
          accepted = true;
          notice.remove();
          get("command-announcement").textContent = result.run_only
            ? "Accepted until the app closes. Your settings could not be saved."
            : result.problem || "";
          doc.querySelector("main").focus();
        } catch {
          say("Could not save your acceptance. Check that the app is still running, then press Accept again.");
          accept.disabled = false;
          if (!notice.contains(doc.activeElement)) accept.focus();
        }
      });
    }

    function move(parent, current, step) {
      const items = Array.from(parent.children);
      return items[(items.indexOf(current) + step + items.length) % items.length];
    }

    listen(doc, "keydown", event => {
      const { key, ctrlKey, shiftKey, altKey, metaKey } = event;
      const target = doc.activeElement;
      if (altKey || metaKey) return;
      if (ctrlKey && shiftKey && key === "F12") {
        event.preventDefault();
        event.stopImmediatePropagation();
        if (!event.repeat) requestStop();
        return;
      }
      if (ctrlKey || dialog.open || (adapters.invoke && key !== "F6")) return;
      if (key === "F6") {
        closeMenu();
        const regions = [menus.querySelector('[tabindex="0"]'), emergency, get("rail").querySelector(
          "button:enabled"), doc.querySelector("main"), get("warnings")].filter(el => el?.getClientRects().length);
        const index = regions.findIndex(el => el.closest("nav, #toolbar, aside, main, footer").contains(target));
        regions[(index + (shiftKey ? -1 : 1) + regions.length) % regions.length].focus();
      } else if (key === "F10" && !shiftKey) {
        closeMenu();
        menus.firstElementChild.focus();
      } else if (key === "Escape" && menu) {
        closeMenu(true);
      } else if (key === "Escape" && get("rail").classList.contains("open")) {
        get("drawer").click();
        get("drawer").focus();
      } else if (menu || menus.contains(target)) {
        if (key === "ArrowLeft" || key === "ArrowRight") {
          const button = move(menus, menu || target, key === "ArrowLeft" ? -1 : 1);
          button.focus();
          if (menu) openMenu(button);
        } else if (key === "ArrowUp" || key === "ArrowDown") {
          if (menu) move(popup, target, key === "ArrowUp" ? -1 : 1).focus();
          else openMenu(target);
        } else if (key === "Tab" && menu) {
          closeMenu(true);
          return;
        } else return;
      } else return;
      event.preventDefault();
    }, true);

    listen(doc, "pointerdown", event => {
      if (!popup.contains(event.target) && !menus.contains(event.target)) closeMenu();
    });
    listen(doc, "change", event => {
      if (event.target.matches("#bc-consent, #macro-consent")) drawLamp();
    });
    listen(picker, "change", () => choose(picker.value));
    listen(get("reconnect"), "click", () => emit("reconnect"));
    listen(get("warnings"), "click", () => emit("openDock", { pane: "alerts" }));
    listen(get("drive"), "click", () => emit("navigate", { page: "drive", pane: "session" }));
    listen(get("drawer"), "click", () => {
      const open = get("rail").classList.toggle("open");
      get("drawer").setAttribute("aria-expanded", open);
      if (open) get("rail").querySelector("button:enabled").focus();
    });
    listen(showPlan, "click", () => {
      if (plan.hidden) {
        plan.hidden = false;
        showPlan.setAttribute("aria-expanded", "true");
        readPlan();
      }
      get("hide-plan").focus();
    });
    listen(get("refresh-plan"), "click", readPlan);
    listen(get("hide-plan"), "click", () => {
      hidePlan();
      showPlan.focus();
    });
    listen(get("sign-out"), "click", hidePlan, true);
    listen(doc.defaultView, "offline", hidePlan);
    listen(get("history"), "click", () => {
      get("receipts").hidden = false;
      get("history").hidden = true;
      get("hide-results").focus();
    });
    listen(get("hide-results"), "click", () => {
      get("receipts").hidden = true;
      get("history").hidden = false;
      get("history").focus();
    });
    listen(get("lamp"), "click", () => openDialog(null));
    listen(safetyDetails, "click", () => openDialog(null));
    listen(get("lamp"), "pointerenter", drawLamp);
    listen(get("refresh"), "click", refreshSafety);
    listen(get("cancel"), "click", closeDialog);
    listen(dialog, "cancel", event => {
      event.preventDefault();
      closeDialog();
    });
    listen(get("withdraw"), "click", () => {
      const stop = review;
      if (decideWithdrawal) {
        decideWithdrawal(true);
        decideWithdrawal = null;
        closeDialog();
        return;
      }
      closeDialog();
      if (stop && adapters.invoke) adapters.invoke("withdraw", {port: stop.port, owed_id: stop.owed_id});
      else if (stop) log.withdraw(stop);
    });

    // The session tabs can be pressed before compose wires them; compose opens the list pressed.
    let pressed;
    listen(doc, "click", event => {
      pressed = event.target.closest?.("#session-tabs [role=tab]")?.dataset.list ?? pressed;
    });
    update(adapters.initial || { documentId: "inventory", revision: 0, connected: false });
    restoreReceipts();
    restoreUnseen();
    if (snapshot.receiptKey && doc.defaultView) {
      let failed = false;
      function recover(kind) {
        if (failed || !get("document")?.dataset.page) return;
        failed = true;
        emit("cancelConfirmation");
        emit("workspacePageFailed", {kind});
      }
      listen(doc.defaultView, "error", event => {
        if (event instanceof ErrorEvent && !event.defaultPrevented) recover("Error");
      });
      listen(doc.defaultView, "unhandledrejection", event => {
        if (!event.defaultPrevented && event.reason?.name !== "AbortError") recover("Rejection");
      });
    }
    return { update, notices, setDevices, setStatus, statusFailed, refreshSafety, requestStop, confirmWithdrawal, updateOwed: log.updateOwed,
      compose: options => compose(doc, {...options, pressed}, adapters.fetch),
      destroy() {
        hidePlan();
        notices.destroy();
        life.abort();
        clearTimeout(expiry);
        clearTimeout(activityTimer);
        if (dialog.open) closeDialog();
        menus.replaceChildren();
        get("tools").replaceChildren();
      }
    };
  }

  // A toolbar verb runs the first command of the open page that it matches and that is enabled.
  const verbs = [
    { id: "open", label: "Open", pick: c => c.menuPath[0] === "File" && /^Open\b/.test(c.label) },
    { id: "save", label: "Save", pick: c => c.page === "appearance" ? c.id === "appearance.save" :
      c.menuPath[0] === "File" && /^Save\b/.test(c.label) },
    { id: "start", label: "Start",
      pick: c => c.shortcut === "F5" || (c.menuPath[0] === "Run" && /^(Start|Run)\b/.test(c.label)) },
    { id: "stop", label: "Stop",
      pick: c => c.shortcut === "Shift+F5" || (c.menuPath[0] === "Run" && /^(Stop|Cancel)\b/.test(c.label)) },
    { id: "restart", label: "Restart", pick: c => /^Restart\b/.test(c.label) },
    { id: "find", label: "Find", pick: c => c.shortcut === "Ctrl+F" || /^Find\b/.test(c.label) },
    { id: "export", label: "Export", pick: c => /^Export\b/.test(c.label) },
  ];

  function bound(registry, snapshot, pages, verb, startId) {
    const matches = registry.commands.filter(c => pages.includes(c.page) && c.id !== "stop-all" &&
      (verb.id !== "start" || !startId || c.id === startId) &&
      (verb.id === "stop" || !c.dangerClass.includes("STOP")) && verb.pick(c));
    const ready = matches.find(c => !registry.reason(c.id, snapshot));
    if (ready) return { command: ready, reason: "" };
    const first = matches[0];
    return { command: null,
      reason: first ? registry.reason(first.id, snapshot) : "This page has no " + verb.label + " command." };
  }

  function stageOf(catalog, slug) {
    return catalog.stages.find(stage => stage.pages.some(page => page.slug === slug));
  }

  // The served frame: the stage tree, the session list and the toolbar bound to the open page.
  function compose(doc, { catalog, route, router, trigger, symbol, files = [], disconnected = [], readOnlyTables = [], pressed }, fetch) {
    const get = id => doc.getElementById(id);
    const life = new AbortController();
    const current = stageOf(catalog, route.slug);
    const pages = [route.slug, route.scope].filter(Boolean);
    let snapshot;

    function make(parent, tag, words, className) {
      const node = doc.createElement(tag);
      if (words != null) node.textContent = words;
      if (className) node.className = className;
      parent.append(node);
      return node;
    }

    function off(button, reason) {
      button.setAttribute("aria-disabled", String(!!reason));
      button.title = reason || button.textContent;
      if (reason) button.setAttribute("aria-description", reason);
      else button.removeAttribute("aria-description");
    }

    const tools = get("tools");
    let startControl;
    function binding(verb) {
      // A second Start action on the page must not replace the control the toolbar follows.
      return bound(snapshot.registry, snapshot, pages, verb, startControl?.dataset.startCommand);
    }

    function syncStart() {
      const verb = verbs.find(item => item.id === "start");
      const {reason} = binding(verb);
      off(tools.querySelector('[data-verb="start"]'), reason || (startControl.disabled
        ? startControl.title || "Complete the selection on this page." : ""));
    }

    function followStart(control) {
      if (!control) return;
      startControl = control;
      const observer = new MutationObserver(syncStart);
      observer.observe(control, {attributes: true, attributeFilter: ["disabled", "title"]});
      life.signal.addEventListener("abort", () => observer.disconnect(), {once: true});
      syncStart();
    }

    const buttons = verbs.map(verb => {
      const button = make(tools, "button", verb.label, "ws-tool");
      button.type = "button";
      button.dataset.verb = verb.id;
      button.prepend(symbol(verb.id));
      button.addEventListener("click", () => {
        const { command } = binding(verb);
        if (!command || button.getAttribute("aria-disabled") === "true") return;
        if (command.id === startControl?.dataset.startCommand) startControl.click();
        else trigger(command);
      }, { signal: life.signal });
      if (verb.id === "restart") make(tools, "span", null, "ws-tool-gap");
      return button;
    });
    tools.insertBefore(doc.createElement("span"), buttons[2]).className = "ws-tool-gap";

    const nav = get("navigation");
    nav.setAttribute("aria-label", "Stages and pages");
    const counts = new Map();
    const shown = catalog.stages.filter(stage => !stage.pinned || stage === current);
    for (const stage of shown) {
      const group = make(nav, "div", null, "ws-stage");
      const head = make(group, "button", null, "ws-stage-head");
      head.type = "button";
      head.append(symbol(stage.pinned ? "settings" : stage.id));
      make(head, "span", stage.label, "ws-stage-name");
      counts.set(stage.id, make(head, "span", null, "ws-count"));
      const list = make(group, "ul", null, "ws-stage-pages");
      list.id = "stage-" + stage.id;
      head.setAttribute("aria-controls", list.id);
      const open = expanded => {
        head.setAttribute("aria-expanded", String(expanded));
        list.hidden = !expanded;
      };
      open(stage === current);
      head.addEventListener("click", () => open(list.hidden), { signal: life.signal });
      for (const page of stage.pages) {
        const link = make(make(list, "li"), "a", page.label);
        if (disconnected.includes(page.slug)) make(link, "span", " · not connected", "ws-secondary");
        else if (readOnlyTables.includes(page.slug)) make(link, "span", " · read only", "ws-secondary");
        try {
          const target = router.resolve("/work/" + stage.id + "/" + page.slug);
          link.href = target.fallback || target.href;
        } catch {
          link.href = "/reform?workspace=legacy";
        }
        if (page.slug === route.slug) link.setAttribute("aria-current", "page");
      }
    }
    nav.addEventListener("keydown", event => {
      const items = Array.from(nav.querySelectorAll(".ws-stage-head, .ws-stage-pages:not([hidden]) a"));
      const index = items.indexOf(event.target);
      if (index < 0 || event.altKey || event.ctrlKey || event.metaKey) return;
      const head = event.target.closest(".ws-stage").querySelector(".ws-stage-head");
      const isHead = event.target === head;
      let next;
      if (event.key === "ArrowDown") next = items[index + 1];
      else if (event.key === "ArrowUp") next = items[index - 1];
      else if (event.key === "Home") next = items[0];
      else if (event.key === "End") next = items.at(-1);
      else if (event.key === "ArrowRight" && isHead && head.getAttribute("aria-expanded") === "false") head.click();
      else if (event.key === "ArrowLeft" && isHead && head.getAttribute("aria-expanded") === "true") head.click();
      else if (event.key === "ArrowLeft" && !isHead) next = head;
      else return;
      event.preventDefault();
      next?.focus();
    }, { signal: life.signal });
    const settings = get("settings");
    const pinned = catalog.stages.find(stage => stage.pinned);
    settings.hidden = !pinned;
    if (pinned) {
      settings.prepend(symbol("settings"));
      settings.addEventListener("click", () => {
        doc.defaultView.location.assign("/work/" + pinned.id + "/" + pinned.pages[0].slug);
      }, { signal: life.signal });
      if (pinned === current) settings.setAttribute("aria-current", "page");
    }

    const lists = { devices: get("device-list"), targets: get("target-list"), files: get("file-list") };
    const tabs = Array.from(get("session-tabs").querySelectorAll("[role=tab]"));
    const filter = get("session-filter");
    const targetCount = make(lists.targets, "p", "", "ws-empty");
    targetCount.setAttribute("role", "status");
    let targetRead = 0;
    async function loadTargets() {
      const read = ++targetRead;
      targetCount.textContent = "Loading target count…";
      let count;
      try {
        const response = await fetch("/api/targets/state", {
          credentials: "same-origin", cache: "no-store", signal: life.signal
        });
        if (response.ok) count = (await response.json()).count;
      } catch {
        // A failed read says nothing about the size of the pool.
      }
      if (life.signal.aborted || read !== targetRead) return;
      targetCount.textContent = Number.isSafeInteger(count) && count >= 0
        ? count + (count === 1 ? " target" : " targets") + " in this session."
        : "Target count unavailable.";
    }
    function choose(name, focus) {
      for (const tab of tabs) {
        const chosen = tab.dataset.list === name;
        tab.setAttribute("aria-selected", String(chosen));
        tab.tabIndex = chosen ? 0 : -1;
        lists[tab.dataset.list].hidden = !chosen;
        if (chosen && focus) tab.focus();
      }
      if (name === "targets") loadTargets();
      narrow();
    }
    function narrow() {
      const words = filter.value.trim().toLowerCase();
      for (const list of Object.values(lists)) {
        for (const item of list.querySelectorAll("button, a")) {
          item.hidden = !!words && !item.textContent.toLowerCase().includes(words);
        }
      }
    }
    for (const tab of tabs) {
      tab.addEventListener("click", () => choose(tab.dataset.list), { signal: life.signal });
      tab.addEventListener("keydown", event => {
        const step = { ArrowRight: 1, ArrowLeft: -1 }[event.key];
        if (!step) return;
        event.preventDefault();
        choose(tabs[(tabs.indexOf(tab) + step + tabs.length) % tabs.length].dataset.list, true);
      }, { signal: life.signal });
    }
    filter.addEventListener("input", narrow, { signal: life.signal });
    function drawFiles(items) {
      lists.files.replaceChildren();
      if (!items.length) make(lists.files, "p", "No files opened in this session.", "ws-empty");
      for (const item of items) {
        const link = make(lists.files, "a", item.name);
        link.href = item.href;
        if (route.href === item.href) link.setAttribute("aria-current", "page");
      }
      narrow();
    }
    drawFiles(files);
    choose(pressed || (route.refs?.file ? "files" : "devices"));

    function update(next) {
      snapshot = next;
      for (const [index, verb] of verbs.entries()) {
        const { reason } = binding(verb);
        off(buttons[index], reason);
      }
      if (startControl) syncStart();
      const devices = Array.isArray(next.devices) ? next.devices.length : null;
      const live = Array.isArray(next.jobs) ? next.jobs.filter(job => job?.active) : [];
      for (const [id, node] of counts) {
        const running = live.filter(job => stageOf(catalog, job.page)?.id === id).length;
        node.textContent = id === "devices" && devices !== null ? String(devices)
          : running ? running + " live" : "";
      }
      narrow();
    }
    return {
      update, files: drawFiles, followStart,
      destroy() {
        life.abort();
        for (const button of buttons) button.remove();
        tools.querySelectorAll(".ws-tool-gap").forEach(node => node.remove());
        nav.replaceChildren();
      }
    };
  }

  const api = { current, lamp, safetyLines, receipt, stopLog, pick, noticePresenter, mount };
  if (typeof module === "object" && module.exports) module.exports = api;
  else {
    root.WorkspaceFrame = api;
    if (root.document.body.hasAttribute("data-standalone")) mount(root.document);
  }
})(globalThis);
