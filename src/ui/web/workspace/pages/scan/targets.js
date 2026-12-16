(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"), require("../../kit/grid.js"),
      require("../../kit/query.js"));
  } else root.CCTargets = factory(root.CCCommandRegistry, root.CCGrid, root.CCQuery);
})(globalThis, function (commands, grids, query) {
  "use strict";

  const names = ["refresh", "export", "select", "actions", "mac", "ssid", "preview", "draft",
    "review", "operate", "deselect", "discard", "unselect", "remove", "clear-pool"];
  const types = { ap: "AP", client: "Client", ble: "BLE", subghz: "SubGHz", nfc: "NFC",
    rfid: "RFID", alpr: "ALPR" };
  const fields = [
    ["type", "Type"], ["ssid", "SSID / Name"], ["mac", "MAC"], ["vendor", "Vendor"],
    ["rssi", "RSSI", "number", "dBm"], ["channel", "Ch", "number"], ["device_source", "Source"],
    ["last_seen", "Last seen", "timestamp"], ["timestamp", "First seen", "timestamp"], ["id", "Identity"]
  ].map(([id, label, type = "string", unit = null]) => ({
    id, label, type, unit, cardinality: "one", nullable: id !== "id",
    hidden: ["timestamp", "id"].includes(id)
  }));

  function createRegistry({ slug, ...manifest }) {
    if (slug !== "targets") throw Error("Invalid targets page");
    return commands.createRegistry({ ...manifest, revision: "targets-preview", disabled: {} }, {
      pages: [slug], contexts: [slug], roles: ["operator", "viewer"], capabilities: ["fixture"],
      handlers: names.map(name => "targets." + name)
    });
  }

  function time(value) {
    if (typeof value !== "string" ||
        !/^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{1,6})?(?:Z|[+-]\d\d:\d\d)$/.test(value)) return null;
    const date = new Date(value.slice(0, 10));
    return Number.isFinite(Date.parse(value)) && Number.isFinite(date.valueOf()) &&
      !value.startsWith("0000") && !value.includes("T24") && date.toISOString().startsWith(value.slice(0, 10))
      ? value : null;
  }

  function snapshot(rows) {
    const key = row => row.target_type + ":" + row.mac;
    const counts = new Map();
    for (const row of rows) counts.set(key(row), (counts.get(key(row)) || 0) + 1);
    return rows.map((row, index) => {
      const { target_type, mac, device_source, rssi } = row;
      const timestamp = time(row.timestamp);
      const unavailable = counts.get(key(row)) > 1 ? "Duplicate target identity." :
        !Object.hasOwn(types, target_type) || typeof mac !== "string" || !mac || !timestamp
          ? "Missing target identity or first sighting." : "";
      return {
        id: unavailable ? "unavailable-" + index : JSON.stringify([key(row), timestamp, device_source]),
        key: key(row), unavailable, target_type, type: Object.hasOwn(types, target_type) ? types[target_type] : null,
        encryption: row.encryption,
        timestamp, last_seen: time(row.last_seen), device_source: device_source || null,
        mac: mac || null, ssid: row.ssid || null, vendor: row.vendor || null, channel: row.channel ?? null,
        rssi: target_type === "ble" && rssi === 0 ? null : rssi ?? null
      };
    });
  }

  function csv(rows) {
    function cell(value) {
      let text = String(value ?? "");
      if (typeof value !== "number" && /^(?:[\t\r\n]|\s*[=+@-])/u.test(text)) text = "'" + text;
      return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
    }
    const header = "type,ssid,mac,rssi,channel,device_source,encryption,vendor,first_seen,last_seen";
    return [header, ...rows.map(r => [r.target_type, r.ssid, r.mac, r.rssi, r.channel, r.device_source,
      r.encryption, r.vendor, r.timestamp, r.last_seen].map(cell).join(","))].join("\n") + "\n";
  }

  function copyValue(rows, field) {
    const valid = field === "mac" ?
      row => ["ap", "ble", "client", "alpr"].includes(row.target_type) &&
        /^(?:[a-f\d]{2}:){5}[a-f\d]{2}$/i.test(row.mac) :
      row => ["ap", "client"].includes(row.target_type) && row.ssid;
    return rows.length && rows.every(valid) ? rows.map(row => row[field]).join("\n") : null;
  }

  function mount(host, options) {
    const doc = host.ownerDocument;
    const { documentId, onEvent = () => {}, stopAll } = options;
    let { fixture, role, registry, revision } = options;
    let grid, opener, ready, destroyed = false;
    let rows = new Map(), drafts = new Map(), devices = new Map();
    const command = name => registry.commands.find(c => c.id === "targets." + name);
    const access = () => ({ role, documentId, revision, host: options.host, context: "targets",
      capabilities: { fixture: fixture?.synthetic === true } });
    const reason = name => registry.reason("targets." + name, access());
    function resolve(name, request = {}) {
      const id = "targets." + name;
      const action = registry.resolve({ id, request, revision, documentId,
        registryRevision: registry.revision }, access());
      if (action.handler !== id || action.page !== "targets") throw Error("Unavailable command");
      return action;
    }

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }
    function disable(node, why) {
      node.disabled = !!why;
      node.title = why || "";
      if (why) node.setAttribute("aria-description", why);
      else node.removeAttribute("aria-description");
    }
    function button(parent, label, click) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = click;
      return node;
    }
    function control(parent, name, click, request, label) {
      const descriptor = command(name);
      label ??= descriptor?.label || "Unavailable";
      if (descriptor?.confirmation === "required") label += " · " + descriptor.dangerClass.join(" · ");
      const node = button(parent, label, () => {
        if (destroyed || !page.contains(node) || node.disabled || reason(name)) return;
        click(resolve(name, typeof request === "function" ? request() : request));
      });
      node.dataset.command = name;
      disable(node, reason(name));
      return node;
    }
    function input(parent, name, type) {
      const label = add(parent, "label");
      const node = add(label, "input");
      node.type = type;
      if (type === "checkbox") label.append(name);
      else label.prepend(name);
      return node;
    }

    const page = add(host, "section", "", "targets-page");
    page.setAttribute("aria-label", "Targets");
    page.dataset.workspace = "";
    const theme = host.closest("[data-theme], [data-density]");
    page.dataset.theme = theme?.dataset.theme || "dark";
    page.dataset.density = theme?.dataset.density || "default";
    const notice = add(page, "div", "", "targets-notice ws-warning");
    notice.role = "status";
    const content = add(page, "div", "", "targets-content");
    const top = add(content, "div", "", "targets-bar targets-title");
    add(top, "h2", "Targets · shared pool");
    const total = add(top, "span", "", "ws-secondary");
    add(top, "span", "Offline · Synthetic data", "ws-warning");
    const refresh = control(top, "refresh", () => render(true));
    const exportPool = control(top, "export", () => output("save", csv([...rows.values()])));
    const clear = control(top, "clear-pool", action => erase(action));
    clear.className = "ws-danger";
    const pool = add(content, "details", "", "targets-pool");
    pool.open = true;
    const summary = add(pool, "summary", "Discovered targets");
    const changes = add(summary, "span", "", "ws-secondary");
    const filters = add(pool, "div", "", "targets-bar");
    const search = input(filters, "Name or address", "search");
    const channel = input(filters, "Channel", "search");
    channel.inputMode = "numeric";
    channel.size = 5;
    const recent = input(filters, "Seen in the last 2 minutes", "checkbox");
    const expression = input(filters, "Display filter", "search");
    button(filters, "Apply", () => apply(expression.value));
    button(filters, "Clear", () => {
      search.value = channel.value = "";
      recent.checked = false;
      apply("");
    });
    const toolbar = add(pool, "div", "", "targets-bar");
    const select = control(toolbar, "select", selectVisible);
    const actions = control(toolbar, "actions", () => openMenu(actions));
    actions.setAttribute("aria-haspopup", "menu");
    actions.setAttribute("aria-expanded", "false");
    actions.setAttribute("aria-keyshortcuts", "Shift+F10");
    const remove = control(toolbar, "remove", action => erase(action, selected()[0]),
      () => ({ record: grid.state().keys[0] }));
    remove.className = "ws-danger";
    const count = add(toolbar, "span");
    count.role = "status";
    const feedback = add(toolbar, "span", "", "ws-secondary");
    feedback.role = "status";
    const table = add(pool, "div", "", "targets-grid");
    const selection = add(content, "div", "", "targets-selection");
    const draftStatus = add(content, "div", "", "targets-drafts");
    draftStatus.role = "status";
    const menu = add(page, "div", "", "targets-menu");
    menu.role = "menu";
    menu.setAttribute("aria-label", "Local target actions");
    menu.hidden = true;
    const dialog = add(page, "dialog");
    const selected = () => grid.state().keys.map(id => rows.get(id));
    const selectionReason = (state, picked) => state.hidden ? "Show the hidden selection first." :
      !state.actionable ? "Select current targets." : picked.find(r => r.unavailable)?.unavailable;
    const visibleRows = () => [...table.querySelectorAll('[role="row"][aria-selected]')];
    const rowIndex = el => Number(el.getAttribute("aria-rowindex")) - 2;
    function visibleIds() {
      const state = grid.state();
      return visibleRows().map(el => state.page[rowIndex(el) - state.start].id);
    }

    function updateControls() {
      const state = grid.state();
      const picked = selected();
      const blocked = selectionReason(state, picked);
      const busy = state.status === "loading";
      disable(refresh, reason("refresh") || busy && "Refresh in progress.");
      disable(select, reason("select") || state.status !== "ready" && "No visible rows.");
      disable(actions, reason("actions") || !picked.length && !drafts.size && "Select a target.");
      disable(remove, reason("remove") || blocked || picked.length !== 1 && "Select one target.");
      const empty = !["ready", "noMatches"].includes(state.status) || !rows.size;
      disable(clear, reason("clear-pool") || empty && "No current pool.");
      disable(exportPool, reason("export") || empty && "No current pool." || !options.save && "Save unavailable.");
      if (!exportPool.disabled) exportPool.title = "Export the full pool, including filtered rows.";
      count.textContent = state.matched + " of " + rows.size + " shown · " + picked.length + " selected" +
        (state.hidden ? " · " + state.hidden + " hidden" : "");
      selection.replaceChildren();
      if (picked.length) {
        add(selection, "strong", "Selected");
        for (const row of picked) {
          const part = add(selection, "span");
          add(part, "bdi", row.ssid || row.mac || "Unknown");
          const drop = control(part, "unselect", () => {
            resetGrid(state.keys.filter(key => key !== row.id));
            select.focus();
          }, { record: row.id });
          drop.setAttribute("aria-label", "Remove " + (row.ssid || row.mac) + " from local selection");
        }
        if (blocked) add(selection, "span", blocked, "ws-warning");
      }
      draftStatus.textContent = drafts.size ? "Local device drafts · " +
        [...drafts].map(([port, draft]) => port + (draft.stale ? " (unavailable)" : "")).join(", ") : "";
    }

    function apply(value) {
      expression.value = value;
      ready = grid.load({ expression: value });
    }
    search.oninput = channel.oninput = recent.onchange = () => apply(grid.state().expression);
    expression.onkeydown = e => {
      if (e.key === "Enter") apply(expression.value);
      if (e.key === "Escape") expression.value = grid.state().expression;
    };

    async function output(kind, text) {
      const current = grid;
      try {
        if (!options[kind]) throw Error();
        await options[kind](text);
        if (grid === current) feedback.textContent = kind === "copy" ? "Copied." : "CSV exported.";
      } catch {
        if (grid === current) feedback.textContent = kind === "copy" ? "Clipboard unavailable." : "Export failed.";
      }
    }

    function gridEvent(event) {
      if (event.type === "status" && grid) {
        if (event.status === "denied") return deny("Access denied. Check your permissions.");
        if (event.selected > 128) {
          feedback.textContent = "Select up to 128 records.";
          return resetGrid([]);
        }
        updateControls();
      }
      if (event.type === "select" || event.status === "loading") dismiss();
      if (event.type === "copy" || event.type === "export") {
        if (selected().some(row => row.unavailable)) return;
        return output(event.type === "copy" ? "copy" : "save", event.text);
      }
      if (event.type === "filterByValue" || event.type === "addToFilter") {
        const field = fields.find(f => f.id === event.id);
        apply(query.addToFilter(event.type === "filterByValue" ? "" : grid.state().expression, field, event.value));
      }
      onEvent(event);
    }

    function resetGrid(keys, prior = grid?.state()) {
      grid?.destroy();
      grid = null;
      grid = grids.mount(table, {
        label: "Discovered targets", documentId, revision, table: "targets", schemaVersion: 1,
        fields, rowKey: "id", keys, density: page.dataset.density, sort: prior?.sort,
        expression: prior?.expression, emit: gridEvent,
        post(path, request) {
          const text = search.value.trim().toLowerCase();
          const ch = channel.value.trim();
          const data = [...rows.values()].filter(row =>
            (!text || [row.ssid, row.mac].some(value => value?.toLowerCase().includes(text))) &&
            (!ch || row.channel != null && String(row.channel) === ch) &&
            (!recent.checked || Date.parse(row.last_seen) >= fixture.now - 120000));
          return fixture.post(path, request, data);
        }
      });
      ready = grid.ready;
      updateControls();
    }

    function selectVisible() {
      const keys = [...new Set([...grid.state().keys, ...visibleIds()])];
      if (keys.length > 128 || keys.some(id => rows.get(id).unavailable)) {
        feedback.textContent = "Choose up to 128 rows with unique identities.";
        return;
      }
      resetGrid(keys);
    }

    const observer = new MutationObserver(() => {
      if (!grid) return;
      const state = grid.state();
      for (const el of visibleRows()) {
        if (el.querySelector("input")) continue;
        const index = rowIndex(el);
        const row = state.page[index - state.start];
        const check = doc.createElement("input");
        check.type = "checkbox";
        check.tabIndex = -1;
        check.checked = el.getAttribute("aria-selected") === "true";
        check.setAttribute("aria-label", "Select row " + (row.ssid || row.mac || index + 1));
        disable(check, row.unavailable || state.status !== "ready" && "Wait for a current table.");
        check.onclick = e => {
          e.stopPropagation();
          grid.select(index, { toggle: true, range: e.shiftKey });
        };
        el.firstElementChild.prepend(check);
      }
    });
    observer.observe(table, { childList: true, subtree: true });

    function dismiss() {
      if (dialog.open) dialog.close();
      dialog.replaceChildren();
      menu.hidden = true;
      menu.replaceChildren();
      actions.setAttribute("aria-expanded", "false");
      const focus = opener;
      opener = null;
      if (focus) (focus.isConnected ? focus : select).focus();
    }

    function openDialog(title, cancel = "Close") {
      opener = doc.activeElement;
      dialog.setAttribute("aria-label", title);
      add(dialog, "h2", title);
      const body = add(dialog, "div", "", "targets-body");
      const buttons = add(dialog, "div", "", "targets-bar");
      const close = button(buttons, cancel, dismiss);
      close.autofocus = true;
      const stop = button(buttons, "STOP ALL", () => { dismiss(); stopAll(); });
      stop.className = "ws-danger";
      disable(stop, !stopAll && "Emergency handler unavailable.");
      dialog.showModal();
      close.focus();
      return { body, buttons };
    }
    dialog.oncancel = e => { e.preventDefault(); dismiss(); };
    doc.addEventListener("cancelConfirmation", dismiss);

    function erase(action, row) {
      const { body, buttons } = openDialog(row ? "Remove this target?" : "Clear the shared target pool?", "Cancel");
      const scope = row ? [row] : [...rows.values()];
      add(body, "p", action.dangerClass.join(" · ") + " · Revision " + revision +
        " · " + scope.length + (scope.length === 1 ? " target" : " targets"), "ws-danger");
      add(body, "p", "Remove these sightings from the simulated pool. Refresh restores the fixture.");
      for (const record of scope) add(body, "div", [record.key, record.ssid, record.timestamp,
        record.device_source].map(v => v ?? "Unknown").join(" · "), "ws-data");
      const confirm = control(buttons, row ? "remove" : "clear-pool", () => {
        dismiss();
        for (const record of scope) rows.delete(record.id);
        changes.textContent = "Removed " + scope.length + " from the simulated pool.";
        reconcile();
      }, row ? { record: row.id } : {});
      confirm.className = "ws-danger";
    }

    function preview(row) {
      const { body } = openDialog("Macro input preview", "Dismiss preview");
      const values = { TARGET_TYPE: row.target_type, MAC: copyValue([row], "mac"), SSID: copyValue([row], "ssid") };
      for (const [name, value] of Object.entries(values)) {
        if (value?.trim() && value.length <= 256 && !/[\p{Cc}\p{Cf}]/u.test(value)) {
          add(add(body, "div", "{{" + name + "}} = ", "ws-data"), "bdi", value);
        }
      }
    }

    function createDrafts(picked) {
      const { body, buttons } = openDialog("Create local device drafts", "Cancel");
      const group = add(body, "fieldset");
      add(group, "legend", "Connected devices");
      const checks = [...devices.keys()].map(port => {
        const box = input(group, port, "checkbox");
        box.value = port;
        return box;
      });
      const status = add(body, "p", "Select devices. Saving replaces your local drafts for this preview.");
      status.role = "status";
      const save = button(buttons, "Save local drafts", () => {
        if (!dialog.contains(save) || save.disabled || reason("draft")) return;
        drafts = new Map(checks.filter(box => box.checked).map(box =>
          [box.value, { device: devices.get(box.value), records: picked }]));
        dismiss();
        updateControls();
        feedback.textContent = "Local drafts saved. Nothing was sent.";
      });
      group.onchange = () => {
        const ports = checks.filter(box => box.checked);
        disable(save, !ports.length ? "Choose a device." : ports.length > 128 && "Choose up to 128 devices.");
      };
      group.onchange();
    }

    function openDraft(port, draft) {
      const { body } = openDialog("Open in Operate · " + port);
      add(body, "p", "Local draft preview. Nothing was sent.");
      for (const row of draft.records) add(body, "div", row.key + " · " + (row.ssid || "Unknown"), "ws-data");
      onEvent({ type: "openOperate", documentId, revision, port, synthetic: true,
        records: draft.records.map(row => row.id) });
    }

    async function review(row) {
      const { body } = openDialog("Actions for selected target");
      add(body, "div", row.key, "ws-data");
      const status = add(body, "p", "Checking available actions…");
      status.role = "status";
      try {
        const result = await fixture.actions(row.key);
        if (!dialog.contains(body)) return;
        if (result.target !== row.key || !Array.isArray(result.boards)) {
          status.textContent = "Target identity changed. Close and review again.";
          return;
        }
        status.textContent = result.boards.length ? "Review only. No device commands can run here." :
          result.none || "No applicable action is available.";
        const seen = new Set();
        for (const board of result.boards) {
          add(body, "h3", board.port || "Unknown");
          for (const offer of board.actions) {
            const key = JSON.stringify([board.port, offer.name]);
            const why = seen.has(key) ? "Duplicate action." : !devices.has(board.port) ? "Device unavailable." :
              offer.needs_argument ? "This action needs an argument." : "Review only.";
            seen.add(key);
            const line = add(body, "div", "", "targets-offer");
            const label = offer.name + (offer.danger ? " · TX · " + offer.danger : "");
            const item = button(line, label, null);
            disable(item, why);
            if (offer.danger) item.className = "ws-danger";
            add(line, "span", [offer.description, why].filter(Boolean).join(" "));
            if (offer.doubt) add(line, "span", "Identity warning · " + offer.doubt, "ws-warning");
            if (offer.uses_index) add(line, "span", "A new scan can change the board row.", "ws-warning");
          }
        }
      } catch {
        if (dialog.contains(body)) status.textContent = "Actions unavailable. Close and review again.";
      }
    }

    function openMenu(source) {
      dismiss();
      opener = source;
      const state = grid.state();
      const picked = selected();
      const [row] = picked;
      const blocked = selectionReason(state, picked);
      const single = blocked || picked.length !== 1 && "Select one target.";
      function item(name, why, click, request, label) {
        const node = control(menu, name, () => { dismiss(); click(); }, request, label);
        node.role = "menuitem";
        node.tabIndex = -1;
        disable(node, reason(name) || why);
      }
      for (const field of ["mac", "ssid"]) {
        const text = copyValue(picked, field);
        item(field, blocked || (!text && "Value unavailable.") || (!options.copy && "Clipboard unavailable."),
          () => output("copy", text), {}, picked.length > 1 ?
            field === "mac" ? "Copy MAC addresses" : "Copy SSIDs" : command(field)?.label);
      }
      item("preview", single, () => preview(row));
      item("draft", blocked || !devices.size && "No connected devices.", () => createDrafts(picked));
      item("review", single || !fixture.actions && "Actions unavailable.", () => review(row), { record: row?.id });
      for (const [port, draft] of drafts) {
        item("operate", draft.stale && "Identity changed. Create a new draft.",
          () => openDraft(port, draft), { port }, command("operate").label + " · " + port);
      }
      item("deselect", !picked.length && "No selection.", () => resetGrid([]));
      item("discard", !drafts.size && "No local drafts.", () => {
        drafts.clear();
        updateControls();
        feedback.textContent = "Local device drafts cleared.";
      });
      actions.setAttribute("aria-expanded", "true");
      menu.hidden = false;
      const rect = source.getBoundingClientRect();
      menu.style.left = Math.max(0, Math.min(rect.left, doc.documentElement.clientWidth - menu.offsetWidth)) + "px";
      menu.style.top = Math.max(0, Math.min(rect.bottom, doc.documentElement.clientHeight - menu.offsetHeight)) + "px";
      const first = menu.querySelector("button:enabled") || menu;
      first.tabIndex = 0;
      first.focus();
    }

    menu.onkeydown = e => {
      if (e.key === "Escape" || e.key === "Tab") {
        dismiss();
        if (e.key === "Escape") e.preventDefault();
        return;
      }
      const list = [...menu.querySelectorAll("button:enabled")];
      if (!list.length) return;
      const i = list.indexOf(e.target);
      const next = { ArrowDown: (i + 1) % list.length, ArrowUp: (i + list.length - 1) % list.length,
        Home: 0, End: list.length - 1 }[e.key];
      if (next == null) return;
      e.preventDefault();
      e.target.tabIndex = -1;
      list[next].tabIndex = 0;
      list[next].focus();
    };
    function outside(e) {
      if (!menu.hidden && !menu.contains(e.target) && e.target !== actions) dismiss();
    }
    doc.addEventListener("pointerdown", outside);
    function contextMenu(e) {
      const cell = e.target.closest('[role="gridcell"]');
      if (!cell || grid.state().status !== "ready" || reason("actions")) return;
      e.preventDefault();
      e.stopPropagation();
      if (cell.parentElement.getAttribute("aria-selected") !== "true") cell.click();
      resolve("actions");
      openMenu(table.querySelector('[role="gridcell"][tabindex="0"]'));
    }
    table.oncontextmenu = contextMenu;
    page.onkeydown = e => {
      if (dialog.open || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.isComposing) return;
      if (e.key === "ContextMenu" || e.key === "F10" && e.shiftKey) contextMenu(e);
      if (e.key === "/" && !e.target.matches("input,select,textarea") && pool.open && !content.hidden) {
        e.preventDefault();
        expression.focus();
      }
    };

    function reconcile() {
      const prior = grid?.state().keys || [];
      const keys = prior.filter(id => rows.has(id) && !rows.get(id).unavailable);
      let changed = keys.length !== prior.length;
      for (const [port, draft] of drafts) {
        if (draft.stale) continue;
        if (devices.get(port) !== draft.device || draft.records.some(r => !rows.has(r.id))) {
          draft.stale = changed = true;
        }
      }
      feedback.textContent = changed ? "Target or device identity changed. Select again." : "";
      total.textContent = rows.size + " targets";
      resetGrid(keys);
    }

    function deny(message) {
      dismiss();
      grid?.destroy();
      grid = null;
      rows.clear();
      devices.clear();
      drafts.clear();
      selection.replaceChildren();
      draftStatus.textContent = feedback.textContent = changes.textContent = count.textContent = total.textContent = "";
      search.value = channel.value = expression.value = "";
      recent.checked = false;
      content.hidden = true;
      notice.textContent = message;
    }

    function render(reload) {
      dismiss();
      if (reason("refresh")) return deny(reason("refresh"));
      if (!Array.isArray(fixture.rows) || !fixture.post) return deny("Target pool unavailable. Reopen the preview.");
      content.hidden = false;
      notice.textContent = "";
      if (reason("draft")) drafts.clear();
      devices = new Map(fixture.devices?.filter(d => d.connected).map(d =>
        [d.port, JSON.stringify([d.id, d.name, d.revision])]));
      rows = new Map(snapshot(fixture.rows).map(row => [row.id, row]));
      changes.textContent = ["Dropped " + (fixture.dropped ?? "Unknown"),
        fixture.removed_since_cleared && "Targets removed since last clear", reload && "Refreshed"]
        .filter(Boolean).join(" · ");
      reconcile();
    }

    render(false);
    return {
      get ready() { return ready; },
      update(next) {
        if (destroyed || next.documentId !== documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= revision) return false;
        ({ fixture = fixture, role = role, registry = registry, revision } = next);
        render(true);
        return true;
      },
      destroy() {
        destroyed = true;
        doc.removeEventListener("pointerdown", outside);
        doc.removeEventListener("cancelConfirmation", dismiss);
        observer.disconnect();
        dismiss();
        grid?.destroy();
        page.remove();
      }
    };
  }

  return { version: 1, createRegistry, mount, snapshot, csv };
});
