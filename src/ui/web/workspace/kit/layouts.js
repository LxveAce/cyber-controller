(function (win) {
  "use strict";

  const fixtures = {
    symbols: [
      ["devices", "scan", "capture", "analyze", "operate", "reports", "settings"],
      ["open", "save", "start", "stop", "restart", "find", "export", "detach", "stop-all"],
      ["filter", "valid", "warning", "collapsed", "expanded", "sort-up", "sort-down"]
    ],
    groups: [
      {id: "frame", label: "Device picker", keys: "F6 · Shift+F6", samples: [
        ["Connected", "Sample device · Updated 2 s ago", "valid"],
        ["Disconnected", "Sample device · Last known state", "warning"],
        ["No device", "Choose a device in Inventory."],
        ["ARMED", "Sample device reports an active rule.", "danger"],
        ["SAFE", "Sample devices report all clear.", "valid"],
        ["NOT SURE", "No recent status report.", "warning"]
      ]},
      {id: "menus", label: "Menu and palette", keys: "F10 · Ctrl+K · Shift+F10", samples: [
        ["Open", "File / Open recording"],
        ["Filtered", "Open recording matches “rec”."],
        ["Disabled", "Select a row to enable Export.", "warning"]
      ]},
      {id: "run-bar", label: "Run bar", keys: "F5 · Shift+F5 · Ctrl+Enter", samples: [
        ["Draft", "READ · Preview sample rows"],
        ["Custom", "READ · Show rows 1 and 2"],
        ["Invalid", "Select a recording first.", "danger"],
        ["Reviewed", "WRITES · Replace a sample label", "warning"],
        ["Frozen", "READ · Request 3 is read-only."]
      ]},
      {id: "grid", label: "Grid", keys: "Arrows · Home · End · Space", samples: [
        ["Sorted", "Lowest record number first"],
        ["Selected", "Row 2 of 3 selected"],
        ["Pinned", "Record number stays visible."],
        ["Hidden selection", "Show the selected row to use it.", "warning"],
        ["Appending", "3 rows shown · 2 new rows"]
      ]},
      {id: "tree-split", label: "Fields and bytes", keys: "Left · Right · Up · Down", samples: [
        ["Expanded", "Header / Kind · 01"],
        ["Collapsed", "Header · 2 fields"],
        ["Selected", "Byte 0 · Kind"],
        ["Derived", "Elapsed time from timestamps"],
        ["Truncated", "Last 2 bytes missing.", "warning"]
      ]},
      {id: "documents", label: "Splitter and tabs", keys: "Arrows · Ctrl+Page Up/Down", samples: [
        ["Active", "Sample recording · Details open"],
        ["Detached", "Sample recording in another window"],
        ["Unavailable", "Cannot open a second window.", "warning"]
      ]},
      {id: "filter", label: "Filter", keys: "/ · Enter · Esc", samples: [
        ["Valid", "id == 2 · 1 match", "valid"],
        ["Pending", "Checking id == 3"],
        ["Invalid", "Expected a number at character 7. Still showing id == 2.", "danger"],
        ["Last applied", "id == 2 · 1 of 3 shown"]
      ]},
      {id: "dialog", label: "Confirmation", keys: "Tab · Shift+Tab · Esc", samples: [
        ["Invalidated", "Selection changed. Review again.", "warning"],
        ["Cancelled", "Sample label unchanged."],
        ["Accepted", "WRITES · Sample revision accepted."]
      ]},
      {id: "dock", label: "Raw output and dock", keys: "Ctrl+F · End", samples: [
        ["Following", "Log · 3 sample records"],
        ["Paused", "Scrolling paused. Collection continues."],
        ["Stale", "Terminal offline. Reconnect to resume.", "warning"],
        ["Lost", "Alerts · 2 bytes missing", "danger"]
      ]},
      {id: "status", label: "Status and alerts", keys: "Tab · Enter", samples: [
        ["Current", "1 recording · 2 jobs · 1 warning"],
        ["Stale", "Last update 3 min ago. Refresh.", "warning"],
        ["Unknown", "Transmitting devices unknown.", "warning"]
      ]}
    ]
  };

  function arrangement(state, page) {
    const saved = state.layouts?.[page];
    const sizes = {};
    for (const key of ["details", "fields"]) {
      const ratio = saved?.ratios?.[key];
      if (Number.isFinite(ratio)) sizes[key] = Math.min(1, Math.max(0, ratio));
    }
    if (Number.isFinite(saved?.dockHeight)) sizes.dockHeight = Math.round(saved.dockHeight);
    return sizes;
  }

  function add(host, tag, text, className) {
    const node = host.ownerDocument.createElement(tag);
    if (className) node.className = className;
    if (text) node.textContent = text;
    if (tag === "button") node.type = "button";
    host.append(node);
    return node;
  }

  function direction(pad) {
    if (pad?.mapping !== "standard" || pad.connected === false) return 0;
    const held = [12, 13, 14, 15].filter(index => pad.buttons[index]?.pressed);
    return held.length === 1 ? (held[0] % 2 ? 1 : -1) : 0;
  }

  function navigation(doc, signal) {
    const drawer = doc.getElementById("drawer");
    const rail = doc.getElementById("rail");
    drawer.parentNode.addEventListener("click", event => {
      if (drawer.contains(event.target) && rail.classList.contains("open")) {
        (rail.querySelector("a[aria-current]") || rail.querySelector("a"))?.focus();
      }
    }, {signal});
    rail.addEventListener("keydown", event => {
      if (event.key === "Escape" && rail.classList.contains("open")) {
        event.preventDefault();
        drawer.click();
        drawer.focus();
      }
    }, {signal});

    const toggle = add(drawer.parentNode, "button", "Gamepad", "layout-gamepad");
    toggle.setAttribute("aria-pressed", "false");
    toggle.title = "Use the directional pad to move focus. Press Enter on the keyboard to activate.";
    toggle.disabled = !("getGamepads" in win.navigator);
    if (toggle.disabled) toggle.title = "Gamepad navigation is unavailable in this browser.";
    let frame;
    let previous;
    function stop() {
      win.cancelAnimationFrame(frame);
      frame = undefined;
      previous = undefined;
      toggle.setAttribute("aria-pressed", "false");
    }
    function move() {
      let step = 0;
      if (doc.hasFocus() && !doc.querySelector("dialog[open], .layout-preview")) {
        try {
          const pad = Array.from(win.navigator.getGamepads()).find(p => p?.mapping === "standard");
          step = direction(pad);
        } catch {
          stop();
          toggle.title = "The browser denied gamepad access.";
          return;
        }
      }
      if (step && previous === 0) {
        const controls = Array.from(doc.querySelectorAll(
          "button, a[href], input, select, textarea, summary, [tabindex]"
        )).filter(node => node.tabIndex >= 0 && !node.matches(":disabled") &&
          !node.closest("[inert]") && node.getClientRects().length);
        const index = controls.indexOf(doc.activeElement);
        controls[(index + step + controls.length) % controls.length]?.focus();
      }
      previous = step;
      frame = win.requestAnimationFrame(move);
    }
    toggle.onclick = () => {
      if (frame !== undefined) return stop();
      toggle.setAttribute("aria-pressed", "true");
      move();
    };
    signal.addEventListener("abort", stop);
  }

  function sample(doc, opener) {
    const host = doc.getElementById("document");
    const main = host.parentNode;
    const top = main.scrollTop;
    const section = add(main, "section", null, "layout-preview");
    section.setAttribute("aria-label", "Sample preview");
    const bar = add(section, "div", null, "layout-sizes");
    add(bar, "strong", "Sample preview");
    const narrow = add(bar, "button", "Narrow");
    const large = add(bar, "button", "Large desktop");
    const back = add(bar, "button", "Return to Settings");
    add(bar, "span", "Synthetic records only. Nothing here is saved or exported.", "ws-secondary");
    const stage = add(section, "div", null, "layout-stage");
    const view = win.CCWorkspaceContract.mount(stage, {
      documentId: "sample", revision: 1, fixtures,
      theme: doc.body.dataset.theme, density: doc.body.dataset.density
    });
    const kit = stage.querySelector(".kit-page");
    kit.querySelector("h1").textContent = "Sample controls";
    for (const stop of kit.querySelectorAll("button.ws-danger")) {
      stop.lastChild.textContent = "Simulate STOP ALL";
    }
    kit.querySelector("dialog h2").textContent = "Replace sample label? · WRITES · Simulation";
    function labelRows() {
      const caption = kit.querySelector(".kit-details .ws-caption");
      if (caption) caption.textContent = "SELECTED SAMPLE";
      for (const row of kit.querySelectorAll("tbody tr")) {
        row.cells[0].textContent = "Sample " + row.rowIndex;
      }
    }
    labelRows();
    kit.querySelector(".kit-preview select").addEventListener("change", labelRows);
    function size(compact) {
      stage.classList.toggle("layout-narrow", compact);
      narrow.setAttribute("aria-pressed", compact);
      large.setAttribute("aria-pressed", !compact);
    }
    function close() {
      view.destroy();
      section.remove();
      host.hidden = false;
      main.scrollTop = top;
      opener.focus();
    }
    narrow.onclick = () => size(true);
    large.onclick = () => size(false);
    back.onclick = close;
    section.onkeydown = event => {
      event.stopPropagation();
      if (event.isComposing || event.defaultPrevented || kit.querySelector("dialog[open]")) return;
      if (event.key === "Escape") {
        event.preventDefault();
        close();
      } else if (event.key === "F5" || (event.ctrlKey && ["s", "p", "k"].includes(event.key.toLowerCase()))) {
        event.preventDefault();
      }
    };
    host.hidden = true;
    size(false);
    main.scrollTop = 0;
    narrow.focus();
  }

  function results(grid, signal) {
    const raw = grid.parentNode.querySelector("pre");
    const box = add(grid.parentNode, "div", null, "layout-split");
    const tabs = add(box, "div", null, "layout-tabs");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Result panes");
    const panes = [grid, raw];
    const buttons = ["Rows", "Raw output"].map((name, index) => {
      const button = add(tabs, "button", name);
      button.id = "layout-tab-" + index;
      button.setAttribute("role", "tab");
      panes[index].id = "layout-pane-" + index;
      button.setAttribute("aria-controls", panes[index].id);
      button.onclick = () => choose(index);
      return button;
    });
    const bar = add(box, "div", null, "layout-resize");
    bar.tabIndex = 0;
    bar.setAttribute("role", "separator");
    bar.setAttribute("aria-label", "Raw output width");
    bar.setAttribute("aria-orientation", "vertical");
    bar.setAttribute("aria-controls", raw.id);
    bar.title = "Use arrows to resize. Double-click to reset. Save a default in Appearance.";
    box.append(grid, bar, raw);
    const style = win.getComputedStyle(box);
    const token = name => parseFloat(style.getPropertyValue("--ws-" + name));
    let active = 0;
    let ratio;
    let bounds;
    function resizeDetails(value) {
      ratio = Math.max(bounds.min, Math.min(bounds.max, value)) / bounds.available;
      paint();
    }
    bar.onkeydown = event => {
      if (!bounds || event.altKey || event.ctrlKey || event.shiftKey || event.metaKey) return;
      const step = token("splitter-step");
      const moves = {ArrowLeft: bounds.size + step, ArrowRight: bounds.size - step,
        Home: bounds.min, End: bounds.max};
      if (!Object.hasOwn(moves, event.key)) return;
      event.preventDefault();
      resizeDetails(moves[event.key]);
    };
    bar.ondblclick = () => {
      ratio = token("inventory-details") / 100;
      paint();
    };
    let origin;
    bar.onpointerdown = event => {
      if (!bounds || !event.isPrimary || event.button !== 0) return;
      bar.setPointerCapture(event.pointerId);
      origin = event.clientX + bounds.size;
    };
    bar.onpointermove = event => {
      if (bounds && bar.hasPointerCapture(event.pointerId)) resizeDetails(origin - event.clientX);
    };
    function choose(index) {
      active = index;
      paint();
      buttons[index].focus();
    }
    tabs.onkeydown = event => {
      if (event.altKey || event.metaKey || event.ctrlKey || event.shiftKey) return;
      const keys = {Home: 0, End: 1, ArrowLeft: 1 - active, ArrowRight: 1 - active};
      if (!Object.hasOwn(keys, event.key)) return;
      event.preventDefault();
      choose(keys[event.key]);
    };
    function paint() {
      const both = !!grid.querySelector("table") && !raw.hidden && !!raw.textContent;
      const preferred = parseFloat(style.getPropertyValue("--layout-details"));
      const fraction = ratio ?? (Number.isFinite(preferred) ? preferred : token("inventory-details")) / 100;
      bounds = !both || style.getPropertyValue("--ws-details-mode").trim() === "tabs" ? null :
        win.CCTreeSplit.layout(box.clientWidth, fraction, token("pane-min"),
          token("list-min"), token("splitter-target"));
      const compact = both && !bounds;
      const focused = grid.ownerDocument.activeElement;
      if (tabs.hidden && compact) active = raw.contains(focused) ? 1 : 0;
      tabs.hidden = !compact;
      bar.hidden = !bounds;
      box.classList.toggle("layout-columns", !!bounds);
      if (bounds) {
        box.style.setProperty("--layout-width", bounds.size + "px");
        bar.setAttribute("aria-valuemin", bounds.min);
        bar.setAttribute("aria-valuemax", bounds.max);
        bar.setAttribute("aria-valuenow", bounds.size);
        bar.setAttribute("aria-valuetext", bounds.size + " pixels");
        if (tabs.contains(focused)) bar.focus();
      } else if (compact && focused === bar) buttons[active].focus();
      panes.forEach((pane, index) => {
        buttons[index].tabIndex = index === active ? 0 : -1;
        buttons[index].setAttribute("aria-selected", index === active);
        pane.classList.toggle("layout-inactive", compact && index !== active);
        if (compact) {
          pane.setAttribute("role", "tabpanel");
          pane.setAttribute("aria-labelledby", buttons[index].id);
        } else {
          pane.removeAttribute("role");
          pane.removeAttribute("aria-labelledby");
        }
      });
    }
    const observer = new MutationObserver(paint);
    observer.observe(grid, {childList: true});
    observer.observe(raw, {childList: true, attributes: true, attributeFilter: ["hidden"]});
    const resize = new ResizeObserver(paint);
    resize.observe(box);
    win.addEventListener("resize", paint, {signal});
    grid.ownerDocument.addEventListener("layoutchange", paint, {signal});
    signal.addEventListener("abort", () => {
      observer.disconnect();
      resize.disconnect();
    });
    paint();
  }

  function install(doc, {route, hasTable}) {
    const host = doc.getElementById("document");
    const surface = doc.body;
    const life = new AbortController();
    const {signal} = life;
    win.addEventListener("pagehide", () => life.abort(), {once: true});
    surface.dataset.workspace = "";
    navigation(doc, signal);
    if (route.slug === "appearance") {
      const attach = () => {
        const picker = host.querySelector("#browser-theme");
        if (!picker || !win.CCStartup?.screen || !win.CCWindow?.shortcut ||
            !win.CCWorkspaceContract?.mount) return;
        observer.disconnect();
        const controls = add(host, "div", null, "layout-settings");
        host.querySelector(".work-results").after(controls);
        const open = add(controls, "button", "Sample preview");
        add(controls, "span", "Try controls and icons with synthetic records.", "ws-secondary");
        open.onclick = () => sample(doc, open);
      };
      const observer = new MutationObserver(attach);
      observer.observe(host, {childList: true, subtree: true});
      signal.addEventListener("abort", () => observer.disconnect());
      attach();
      return;
    }

    let saved = {};
    let dock;
    function fitDock() {
      if (!dock || saved.dockHeight === undefined) return;
      const style = win.getComputedStyle(dock);
      const min = parseFloat(style.getPropertyValue("--ws-dock-open"));
      const max = Math.max(min, win.innerHeight - parseFloat(style.getPropertyValue("--ws-pane-min")));
      const size = Math.min(max, Math.max(min, saved.dockHeight));
      dock.style.setProperty("--dock-height", size + "px");
      const handle = dock.querySelector(".dock-split");
      handle.setAttribute("aria-valuemax", max);
      handle.setAttribute("aria-valuenow", size);
    }
    function connect() {
      const grid = host.querySelector(".work-results > .cc-grid");
      if (grid) results(grid, signal);
      dock = doc.querySelector("#dock .ws-dock");
      if (dock) {
        fitDock();
        const handle = dock.querySelector(".dock-split");
        const changed = () => { saved.dockHeight = parseFloat(dock.style.getPropertyValue("--dock-height")); };
        for (const event of ["pointerup", "keydown", "dblclick"]) {
          handle.addEventListener(event, changed, {signal});
        }
      }
      if ((!hasTable || grid || host.querySelector(".layout-split")) &&
          (route.slug !== "inventory" || dock)) observer.disconnect();
    }
    const observer = new MutationObserver(connect);
    observer.observe(host, {childList: true});
    observer.observe(doc.getElementById("dock"), {childList: true});
    signal.addEventListener("abort", () => observer.disconnect());
    win.addEventListener("resize", fitDock, {signal});
    connect();
    win.fetch("/api/work/state", {method: "GET", credentials: "same-origin", cache: "no-store",
      redirect: "error", signal}).then(async response => {
      if (!response.ok) throw Error();
      const {version, state} = await response.json();
      if (signal.aborted || version !== 1) return;
      saved = arrangement(state, route.slug);
      if (["default", "compact", "touch"].includes(state.density)) surface.dataset.density = state.density;
      if (["light", "dark"].includes(state.theme)) surface.dataset.theme = state.theme;
      for (const key of ["details", "fields"]) {
        if (saved[key] !== undefined) surface.style.setProperty("--layout-" + key, saved[key] * 100 + "%");
      }
      doc.dispatchEvent(new Event("layoutchange"));
      fitDock();
    }).catch(() => {
      if (!signal.aborted) add(doc.querySelector("main > .caption"), "span",
        "Saved layout unavailable. Reopen to retry.", "ws-warning");
    });
  }

  if (typeof module === "object" && module.exports) module.exports = {arrangement, direction, fixtures};
  else win.document.addEventListener("DOMContentLoaded", () => {
    const config = win.document.getElementById("workspace-config");
    if (config) install(win.document, JSON.parse(config.textContent)[0]);
  }, {once: true});
})(globalThis);
