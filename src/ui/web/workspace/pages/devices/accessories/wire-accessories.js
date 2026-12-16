(function () {
  "use strict";

  const saved = "accessories.saved";
  const reference = "accessories.reference";
  const maxBytes = 45 * 1024;

  function add(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (text) node.textContent = text;
    if (style) node.className = style;
    parent.append(node);
    return node;
  }

  function field(parent, label, type = "text") {
    const wrap = add(parent, "label", label + " ");
    const input = add(wrap, "input");
    input.type = type;
    input.autocomplete = "off";
    if (type === "text") input.maxLength = 64;
    if (type === "datetime-local") input.step = "1";
    return input;
  }

  function showResult(panel, result) {
    panel.replaceChildren();
    if (result?.timeline) {
      const details = CCAccessories.reportDetails(result);
      add(panel, "h3", "Saved reports · " + details.coverage + " coverage");
      const facts = add(panel, "dl");
      for (const [label, value] of details.facts) {
        const pair = add(facts, "div");
        add(pair, "dt", label);
        add(pair, "dd", String(value));
      }
      add(panel, "p", result.interpretation, "ws-warning");
      for (const line of details.intervals) add(panel, "p", line, "ws-data");
    } else if (result?.devices) {
      if (!result.devices.length) add(panel, "p", "No registered device. Open Inventory to connect one.");
      for (const device of result.devices) {
        const state = device.connected ? "Connected" : "Disconnected · Last report";
        const caps = device.runtime_capabilities.join(", ") || "Capabilities unknown";
        add(panel, "p", [device.port, state, caps].join(" · "));
      }
    } else if (result?.control_ops) {
      add(panel, "p", CCAccessories.flipperStatus(result));
    } else if (result?.mismatch) {
      add(panel, "p", result.mismatch, "ws-warning");
    } else if (result?.kalcard) {
      for (const line of result.kalcard.split("\n")) add(panel, "p", line);
    } else if (result?.card || result?.links) {
      const card = result.card;
      if (card) {
        add(panel, "h3", card.name);
        add(panel, "p", card.description);
        add(panel, "p", card.licence.label + " · " + card.source.attribution);
      }
      for (const link of result.links || result.host_links) add(panel, "p", link.label);
    }
    panel.hidden = !panel.childElementCount;
  }

  function mount(root, initial) {
    const host = root.closest("#document");
    const raw = host.querySelector(".work-results pre");
    const {maxHeight, overflow} = raw.style;
    const page = add(root, "div", null, "accessories");
    page.dataset.workspace = "";
    raw.style.maxHeight = getComputedStyle(page).getPropertyValue("--ws-dock-open");
    raw.style.overflow = "auto";
    let release;

    function update(context) {
      release?.();
      const {requests, registry} = context;
      const controller = new AbortController();
      const {signal} = controller;
      const ids = [];
      release = () => {
        controller.abort();
        for (const id of ids) delete requests[id];
        if (!result.hidden) raw.textContent = "";
        page.replaceChildren();
      };
      const frame = root.closest("#workspace");
      page.dataset.theme = frame.dataset.theme || "dark";
      page.dataset.density = frame.dataset.density || "default";
      const result = add(page, "section", null, "acc-body");
      result.setAttribute("aria-live", "polite");
      result.hidden = true;
      host.addEventListener("result", event => showResult(result, event.detail), {signal});

      function action(parent, id) {
        const command = registry.commands.find(item => item.id === id);
        const reason = registry.reason(id, context);
        if (reason) {
          add(parent, "p", reason, "ws-warning");
          return null;
        }
        ids.push(id);
        requests[id] = {};
        const button = add(parent, "button", command.label);
        button.type = "button";
        button.addEventListener("click", async () => {
          const request = requests[id];
          button.disabled = true;
          try {
            await context.invoke(id, request);
          } finally {
            if (!signal.aborted && request === requests[id]) button.disabled = false;
          }
        }, {signal});
        return button;
      }

      const tools = add(page, "div", null, "acc-heading");
      action(tools, "accessories.capabilities");
      action(tools, "accessories.flipper.status");
      add(tools, "span", "No port scan or device changes.", "ws-secondary");
      const panels = add(page, "div", null, "acc-panels");
      function section(title) {
        const panel = add(panels, "section");
        add(add(panel, "div", null, "acc-heading"), "h3", title);
        return add(panel, "div", null, "acc-body");
      }

      const hardware = section("Board and expansion card");
      const board = add(add(hardware, "label", "Board "), "select");
      for (const name of ["Cardputer", "Cardputer-Adv", "Cardputer Zero", "KALCARD"]) {
        add(board, "option", name);
      }
      const revision = field(hardware, "Printed revision");
      const accessory = field(hardware, "Expansion card");
      const version = field(hardware, "Card revision");
      accessory.placeholder = "PALPack or CardConverter";
      version.placeholder = "1 or 2 for CardConverter";
      const lookup = action(add(hardware, "div", null, "acc-actions"), reference);
      function syncBoard() {
        const kal = board.value === "KALCARD";
        revision.parentElement.firstChild.textContent = kal ? "XIAO module " : "Printed revision ";
        revision.placeholder = kal ? "C5, C6 or S3" : "Exact board code";
        accessory.parentElement.hidden = version.parentElement.hidden = kal;
        requests[reference] = {board: board.value, revision: revision.value,
          accessory: kal ? "" : accessory.value, accessoryRevision: kal ? "" : version.value};
        lookup.disabled = false;
      }
      if (lookup) {
        hardware.addEventListener("input", syncBoard, {signal});
        syncBoard();
      }

      const reports = section("Saved rayhunter analysis");
      const files = add(reports, "div");
      const notice = add(reports, "p", "", "ws-secondary");
      notice.setAttribute("role", "status");
      const actions = add(reports, "div", null, "acc-actions");
      const review = action(actions, saved);
      if (!review) return;
      const more = add(actions, "button", "Add interval");
      const intervals = [];
      function syncReports() {
        const selected = intervals.filter(row => row.file.files.length);
        const size = selected.reduce((total, row) => total + row.file.files[0].size, 0);
        const ready = selected.length && selected.every(row =>
          row.data && row.start.value && row.end.valueAsNumber > row.start.valueAsNumber);
        const valid = ready && size <= maxBytes;
        notice.textContent = size > maxBytes ? "Choose smaller reports. The total limit is 45 KiB."
          : valid ? selected.length + " ready for local review."
            : "Choose NDJSON and enter each interval in UTC. Up to 45 KiB total.";
        review.disabled = !valid;
        requests[saved] = valid ? {reports: JSON.stringify(selected.map(row => ({
          start: row.start.value + "Z", end: row.end.value + "Z",
          daemon_version: row.version.value, data: row.data
        })))} : {};
      }
      function addInterval() {
        const group = add(files, "div", null, "acc-actions");
        const row = {file: field(group, "Report", "file"), start: field(group, "Start UTC", "datetime-local"),
          end: field(group, "End UTC", "datetime-local"), version: field(group, "Daemon version")};
        row.version.placeholder = "Optional";
        intervals.push(row);
        more.disabled = intervals.length >= 4;
        row.file.addEventListener("input", async () => {
          const file = row.file.files[0];
          row.data = null;
          syncReports();
          if (!file || file.size > maxBytes) return;
          try {
            const bytes = await file.arrayBuffer();
            if (signal.aborted || row.file.files[0] !== file) return;
            row.data = btoa(String.fromCharCode(...new Uint8Array(bytes)));
            syncReports();
          } catch {
            if (!signal.aborted && row.file.files[0] === file) {
              notice.textContent = "Cannot read this report. Choose another file.";
            }
          }
        }, {signal});
      }
      more.addEventListener("click", addInterval, {signal});
      files.addEventListener("input", syncReports, {signal});
      addInterval();
      syncReports();
    }

    update(initial);
    return {update, unmount() {
      release();
      Object.assign(raw.style, {maxHeight, overflow});
      page.remove();
    }};
  }

  WorkspaceRoutes.registerExtension("accessories", "wire-accessories", mount);
})();
