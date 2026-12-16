(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("./tokens.js"));
  else root.CCWorkspaceContract = factory(root.CCWorkspaceTokens);
})(globalThis, function (tokens) {
  "use strict";

  const conditions = {
    Ready: "",
    Loading: "Waiting for the recording. Choose Ready to see the rows.",
    "No device": "Choose a device in Inventory.",
    "No rows": "Open a recording that contains records.",
    "No matches": "Clear the filter to see all three records.",
    Unavailable: "Choose another recording while the reader is unavailable.",
    Denied: "Choose a recording you can access.",
    Stale: "Refresh the snapshot before selecting a row.",
    Failed: "The reader stopped. Reopen the recording."
  };
  const themes = ["Dark", "Light"];
  const densities = ["Default", "Compact", "Touch"];

  function freeze(value) {
    if (value && typeof value === "object") {
      Object.values(value).forEach(freeze);
      Object.freeze(value);
    }
    return value;
  }

  const table = freeze({
    rowKey: "id", cursor: null, total: 3, sort: [{ id: "id", direction: "asc" }],
    fields: [
      { id: "id", label: "Record", type: "integer", unit: null, cardinality: "one", nullable: false },
      { id: "kind", label: "Kind", type: "string", unit: null, cardinality: "one", nullable: false },
      { id: "elapsed", label: "Elapsed", type: "number", unit: "ms", cardinality: "one", nullable: true }
    ],
    rows: [
      { id: 1, kind: "Header", elapsed: 0 },
      { id: 2, kind: "Reading", elapsed: 24 },
      { id: 3, kind: "Summary", elapsed: null }
    ]
  });

  function element(parent, tag, text, style) {
    const node = parent.ownerDocument.createElement(tag);
    if (style) node.className = style;
    if (text != null) node.textContent = text;
    parent.append(node);
    return node;
  }

  function choice(parent, label, names, change) {
    const field = element(parent, "label", label);
    const select = element(field, "select");
    for (const name of names) element(select, "option", name);
    select.onchange = () => change(select.value, select.selectedIndex);
    return select;
  }

  function button(parent, label, action) {
    const control = element(parent, "button", label);
    control.type = "button";
    control.onclick = action;
    return control;
  }

  function appearance(node, { theme, density }) {
    if (themes.some(name => name.toLowerCase() === theme)) node.dataset.theme = theme;
    if (densities.some(name => name.toLowerCase() === density)) node.dataset.density = density;
  }

  function mountPreview(root, context) {
    const pane = element(root, "section", null, "kit-preview");
    pane.dataset.workspace = "";
    pane.setAttribute("aria-label", "Synthetic layout preview");
    const header = element(pane, "div", null, "kit-line");
    element(header, "h2", "Recording 04");
    element(header, "span", "Synthetic data", "ws-secondary");
    const body = element(pane, "div", null, "kit-content");
    const status = element(pane, "div", "", "kit-line ws-status");
    status.setAttribute("role", "status");
    let selected = table.rows[0].id;

    function show(state) {
      body.replaceChildren();
      if (state !== "Ready") {
        status.textContent = state;
        element(body, "div", conditions[state], "kit-message");
        status.className = "kit-line ws-status " +
          (["Denied", "Failed"].includes(state) ? "ws-danger" : "ws-warning");
        return;
      }
      status.className = "kit-line ws-status";
      const grid = element(body, "table");
      grid.setAttribute("role", "grid");
      grid.setAttribute("aria-label", "Sample records");
      grid.setAttribute("aria-rowcount", table.total + 1);
      const heading = element(element(grid, "thead"), "tr");
      heading.setAttribute("aria-rowindex", 1);
      for (const field of table.fields) {
        const name = field.unit ? field.label + " (" + field.unit + ")" : field.label;
        const th = element(heading, "th", name, field.type === "string" ? "" : "ws-number");
        if (field.id === table.rowKey) th.setAttribute("aria-sort", "ascending");
      }
      const rows = element(grid, "tbody");
      const details = element(body, "div", null, "kit-details");
      element(details, "span", "SELECTED RECORD", "ws-caption");
      const title = element(details, "h3");
      const elapsed = element(details, "div", null, "ws-data");
      function select(index, focus) {
        const row = table.rows[index];
        selected = row.id;
        Array.from(rows.children).forEach((tr, i) => {
          tr.tabIndex = i === index ? 0 : -1;
          tr.setAttribute("aria-selected", String(i === index));
        });
        title.textContent = row.kind + " · " + row.id;
        elapsed.textContent = row.elapsed == null ? "Elapsed time unknown" : row.elapsed + " ms elapsed";
        status.textContent = "Record " + row.id + " of " + table.total + " · Use Up and Down to select a row";
        if (focus) rows.children[index].focus();
      }
      table.rows.forEach((row, index) => {
        const tr = element(rows, "tr");
        tr.setAttribute("aria-rowindex", index + 2);
        for (const field of table.fields) {
          const value = row[field.id];
          const cell = element(tr, "td", value ?? "Unknown", field.type === "string" ? "" : "ws-number ws-data");
          if (value == null) cell.classList.add("ws-warning");
        }
        tr.onclick = () => select(index, true);
        tr.onkeydown = event => {
          if (event.ctrlKey || event.altKey || event.metaKey || event.shiftKey) return;
          const last = table.rows.length - 1;
          const targets = { ArrowUp: Math.max(0, index - 1), ArrowDown: Math.min(last, index + 1),
            Home: 0, End: last, PageUp: 0, PageDown: last, " ": index };
          if (!Object.hasOwn(targets, event.key)) return;
          event.preventDefault();
          select(targets[event.key], true);
        };
      });
      select(table.rows.findIndex(row => row.id === selected), false);
    }

    const picker = choice(header, "State", Object.keys(conditions), show);
    function render(snapshot) {
      appearance(pane, snapshot);
      if (Object.hasOwn(conditions, snapshot.state) && picker.value !== snapshot.state) {
        picker.value = snapshot.state;
        show(picker.value);
      }
    }
    appearance(pane, context);
    if (Object.hasOwn(conditions, context.state)) picker.value = context.state;
    show(picker.value);
    return { update: revisions(pane, context, render), destroy: () => pane.remove() };
  }

  function revisions(node, { documentId, revision }, render) {
    return snapshot => {
      if (!node.parentNode || snapshot.documentId !== documentId ||
          !Number.isSafeInteger(snapshot.revision) || snapshot.revision <= revision) return;
      revision = snapshot.revision;
      render(snapshot);
    };
  }

  function samples(parent, groups) {
    const gallery = element(parent, "section", null, "kit-gallery");
    element(gallery, "h2", "Component states");
    for (const { id, label, samples, keys } of groups) {
      const line = element(gallery, "div", null, "kit-sample");
      line.dataset.component = id;
      const select = choice(line, label, samples.map(([name]) => name), (_, index) => {
        const [, example, tone] = samples[index];
        output.textContent = example;
        output.className = tone ? "ws-" + tone : "";
      });
      const output = element(line, "output");
      element(line, "span", keys, "ws-secondary ws-status");
      select.onchange();
    }
  }

  function symbols(parent, groups) {
    const pane = element(parent, "section", null, "kit-symbols");
    element(pane, "h2", "Symbols");
    for (const names of groups) {
      const list = element(pane, "div", null, "kit-symbol-list");
      for (const name of names) {
        const item = element(list, "span");
        item.append(tokens.symbol(name, { document: parent.ownerDocument }));
        item.append(name === "stop-all" ? "STOP ALL" :
          name[0].toUpperCase() + name.slice(1).replace("-", " "));
      }
    }
  }

  function mount(root, context) {
    const page = element(root, "div", null, "kit-page");
    page.dataset.workspace = "";
    const bar = element(page, "div", null, "kit-line kit-toolbar");
    element(bar, "h1", "Workspace kit");
    element(bar, "span", "Simulation only", "ws-warning");
    const stop = button(bar, "STOP ALL", stopPreview);
    stop.className = "ws-danger";
    stop.prepend(tokens.symbol("stop-all", { document: root.ownerDocument }));
    const theme = choice(bar, "Theme", themes, refresh);
    const density = choice(bar, "Density", densities, refresh);
    const review = button(bar, "Review sample · WRITES", () => {
      dialog.showModal();
      cancel.focus();
    });
    const result = element(page, "div", "", "kit-result ws-status");
    result.setAttribute("role", "status");
    const preview = mountPreview(page, context);
    const catalog = element(page, "div", null, "kit-catalog");
    samples(catalog, context.fixtures.groups);
    symbols(catalog, context.fixtures.symbols);

    const dialog = element(page, "dialog");
    dialog.setAttribute("aria-label", "Review sample");
    element(dialog, "h2", "Replace sample label? · WRITES", "ws-danger");
    const request = element(dialog, "p", "Recording 04 · Record 2 · Revision " + context.revision);
    element(dialog, "p", "This simulates replacing the label. No changes are saved.");
    const actions = element(dialog, "div", null, "kit-line");
    const emergency = button(actions, "STOP ALL", stopPreview);
    emergency.className = "ws-danger";
    const cancel = button(actions, "Cancel", () => finish("Review cancelled."));
    cancel.autofocus = true;
    const accept = button(actions, "Simulate replacement", () => finish("Sample accepted. Nothing was saved."));
    dialog.onkeydown = event => {
      if (event.key !== "Tab") return;
      if (event.shiftKey ? event.target === emergency : event.target === accept) {
        event.preventDefault();
        (event.shiftKey ? accept : emergency).focus();
      }
    };
    dialog.oncancel = event => {
      event.preventDefault();
      finish("Review cancelled.");
    };

    function finish(message) {
      if (dialog.open) {
        dialog.close();
        review.focus();
      }
      result.textContent = message;
    }
    function stopPreview() {
      finish("Simulated stop requested. Delivery unknown.");
    }
    function shortcut(event) {
      if (event.ctrlKey && event.shiftKey && !event.altKey && !event.metaKey && event.key === "F12") {
        event.preventDefault();
        stopPreview();
      }
    }
    const keyTarget = root.ownerDocument.body.classList.contains("kit-specimen") ? root.ownerDocument : page;
    keyTarget.addEventListener("keydown", shortcut);
    function refresh() {
      const options = { theme: theme.value.toLowerCase(), density: density.value.toLowerCase() };
      appearance(page, options);
      appearance(page.querySelector(".kit-preview"), options);
    }
    function sync(snapshot) {
      appearance(page, snapshot);
      theme.value = themes.find(name => name.toLowerCase() === page.dataset.theme) ?? themes[0];
      density.value = densities.find(name => name.toLowerCase() === page.dataset.density) ?? densities[0];
    }
    sync(context);
    return {
      update: revisions(page, context, snapshot => {
        if (dialog.open) finish("Revision changed. Review the sample again.");
        request.textContent = "Recording 04 · Record 2 · Revision " + snapshot.revision;
        preview.update(snapshot);
        sync(snapshot);
      }),
      destroy() {
        keyTarget.removeEventListener("keydown", shortcut);
        if (dialog.open) dialog.close();
        preview.destroy();
        page.remove();
      }
    };
  }

  return Object.freeze({ version: 1, mount, table, preview: Object.freeze({ version: 1, mount: mountPreview }) });
});
