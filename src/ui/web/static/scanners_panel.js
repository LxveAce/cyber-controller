(function (mount) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = { mount };
  else window.CCScanners = mount(window);
})(function mount(win) {
  "use strict";

  const doc = win.document;
  const byId = id => doc.getElementById(id);
  const active = id => byId(id) && byId(id).classList.contains("on");
  const scanNote = "An active scan sends probe requests.";

  function add(parent, tag, text, cls) {
    const item = doc.createElement(tag);
    if (text != null) item.textContent = text;
    if (cls) item.className = cls;
    return parent.appendChild(item);
  }

  function card(parent, title) {
    const box = add(parent, "section", null, "field-card");
    add(box, "h3", title);
    return box;
  }

  function input(row, label, type, value) {
    const wrap = add(row, "label");
    add(wrap, "span", label);
    const field = add(wrap, "input");
    field.type = type;
    if (type === "checkbox") field.checked = !!value;
    else field.value = value;
    return field;
  }

  function button(row, label, click) {
    const b = add(row, "button", label, "btn sm");
    b.type = "button";
    b.addEventListener("click", click);
    return b;
  }

  async function request(path, body, method = body ? "POST" : "GET") {
    const response = await win.fetch("/api/scanners/" + path, {
      method, credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": win.CSRF_TOKEN || "" },
      body: JSON.stringify(body)
    });
    const data = await response.json();
    if (response.status === 409 && data.error === "confirm_required" && body && !body.confirm) {
      const reasons = [data.level, ...data.reasons, ...data.notes].filter(Boolean);
      if (!win.confirm(reasons.join("\n") + "\nProceed?")) return null;
      return request(path, { ...body, confirm: true }, method);
    }
    if (!response.ok || data.ok === false) {
      throw new Error(data.outcome || data.message || data.reason || data.detail || data.error || "Request failed.");
    }
    return data;
  }

  function planStatus(health) {
    const { plan_version: version, plan_state: state } = health;
    if (version == null || !state || state === "none") return "";
    if (state.startsWith("rejected:")) {
      return "Plan " + version + " rejected: the node refused " + state.slice("rejected:".length) + ".";
    }
    return "Plan " + version + " " + state + ".";
  }

  function hubRole(state, data) {
    const issue = data.discrepancies.find(d => d.kind === "hub_not_linked" || d.kind === "hub_role_unconfirmed");
    const id = issue ? issue.id : data.last_hub;
    if (!id) return null;
    const linked = state.links.some(link => link.node_id === id && link.state === "ready") &&
      state.nodes.some(node => node.id === id && node.link_state === "ready" && !node.via);
    if (!linked || issue?.kind === "hub_not_linked") {
      return { id, active: false, text: "Was the hub. Not linked now." };
    }
    if (issue) return { id, active: false, text: "Hub role not confirmed yet." };
    return { id, active: true, text: "Active hub." };
  }

  function board(parent, node, send) {
    const box = card(parent, node.name + " · " + node.id);
    const status = add(box, "div", "", "field-state");
    const health = add(box, "div", "", "field-note");
    const edit = add(box, "div", null, "field-row");
    const name = input(edit, "Name", "text", node.name);
    name.maxLength = 16;
    const ble = input(edit, "Bluetooth LE", "checkbox", node.ble_enabled);
    const light = node.led || {};
    const label = add(edit, "label", "Light");
    const kind = add(label, "select");
    for (const option of ["default", "none", "gpio", "ws2812"]) add(kind, "option", option);
    kind.value = light.kind || "default";
    const pin = input(edit, "GPIO", "number", light.gpio ?? "");
    pin.min = 0;
    pin.max = 48;
    const low = input(edit, "Active low", "checkbox", light.active_low);
    function led() {
      if (kind.value === "default") return null;
      if (kind.value === "none") return { kind: "none" };
      return { kind: kind.value, gpio: pin.valueAsNumber, active_low: low.checked };
    }
    const row = add(box, "div", null, "field-actions");
    const path = "nodes/" + encodeURIComponent(node.id);
    const control = (action, args) => send(path + "/control", { action, args });
    button(row, "Save", () => send("nodes", { id: node.id, name: name.value, ble: ble.checked, led: led() }));
    if (node.saved) button(row, "Remove", () => {
      if (win.confirm("Remove " + node.id + " from saved boards?")) send(path, {}, "DELETE");
    });
    button(row, "Identify", () => control("identify", {}));
    const apply = button(row, "Set light", () => control("light", led()));
    function lightChanged() { apply.disabled = kind.value === "default"; }
    kind.addEventListener("change", lightChanged);
    lightChanged();
    button(row, "Stop", () => control("stop", {}));
    button(row, "Restart", () => control("restart", {}));
    return function update(n, role) {
      const h = n.health;
      status.textContent = [n.board, n.port, n.via && "via " + n.via, n.link_state, h.run_state,
        role?.id === n.id && role.text, planStatus(h)].filter(Boolean).join(" · ");
      health.textContent = [h.sweeps + " sweeps", h.networks + " networks", h.devices + " devices",
        h.board_dropped + " dropped", h.seq_lost + " lost", h.bad_lines + " bad lines", h.last_note].filter(Boolean).join(" · ");
    };
  }

  function boards(root, send) {
    const ports = card(root, "USB links");
    add(ports, "p", scanNote, "field-warn");
    const links = add(ports, "div");
    const list = add(root, "div");
    const events = card(root, "Recent board activity");
    const log = add(events, "div", "Waiting for board activity.", "field-state");
    let identity, portsKey, updates;
    return {
      render(state, data) {
        const key = JSON.stringify([state.candidates, state.links.map(l => [l.port, l.state])]);
        if (portsKey !== key) {
          portsKey = key;
          links.replaceChildren();
          for (const link of state.links) {
            const row = add(links, "div", null, "field-row");
            add(row, "span", link.port + " · " + link.state);
            button(row, "Close", () => send("link", { action: "close", port: link.port }));
          }
          for (const port of state.candidates.filter(p => !p.linked)) {
            const row = add(links, "div", null, "field-row");
            add(row, "span", port.port);
            button(row, port.in_use ? "In use" : "Open", () => send("link", { action: "open", port: port.port })).disabled = port.in_use;
          }
          if (!links.children.length) add(links, "p", "Connect a scanner board by USB.");
        }
        const next = JSON.stringify(state.nodes.map(n => [n.id, n.saved, n.name, n.ble_enabled, n.led]));
        if (identity !== next) {
          identity = next;
          list.replaceChildren();
          updates = new Map();
          for (const saved of [true, false]) {
            const group = add(list, "div", null, "scanner-grid");
            add(group, "h3", saved ? "Saved boards" : "Found boards");
            const nodes = state.nodes.filter(n => n.saved === saved);
            if (!nodes.length) add(group, "p", saved ? "No boards saved." : "No new boards.", "field-note");
            for (const n of nodes) updates.set(n.id, board(group, n, send));
          }
        }
        const role = data && hubRole(state, data);
        for (const n of state.nodes) updates.get(n.id)(n, role);
      },
      events(page) {
        if (!page.rows.length && !page.dropped) return;
        log.replaceChildren();
        if (page.dropped) add(log, "div", page.dropped + " earlier events unavailable.");
        for (const event of page.rows) add(log, "div", [event.id, event.kind, event.detail].filter(Boolean).join(" · "));
      }
    };
  }

  function plan(root, send) {
    const box = card(root, "Survey plan");
    add(box, "p", scanNote, "field-warn");
    const row = add(box, "div", null, "field-row");
    const country = input(row, "Country", "text", "US");
    country.maxLength = 2;
    const low = input(row, "2.4 GHz", "checkbox", true);
    const high = input(row, "5 GHz", "checkbox", true);
    const ble = input(row, "Bluetooth LE", "checkbox", false);
    const options = () => ({ country: country.value.trim().toUpperCase(),
      bands: [low.checked && "2.4", high.checked && "5"].filter(Boolean), ble: ble.checked });
    const actions = add(box, "div", null, "field-actions");
    const status = add(box, "p", "", "field-state");
    const preview = card(root, "Preview");
    const assignments = add(preview, "div");
    const results = card(root, "Board responses");
    const states = add(results, "div");
    function show(data) {
      assignments.replaceChildren();
      for (const [id, p] of Object.entries(data.plans)) {
        add(assignments, "p", id + " · v" + p.version + " · " + p.country + (p.ble ? " · BLE" : "") +
          " · Channels " + (p.channels.join(", ") || "none"));
      }
      if (!assignments.children.length) add(assignments, "p", "No saved boards are ready.");
    }
    let custom = false;
    row.addEventListener("input", () => {
      custom = true;
      assignments.textContent = "Preview the changed settings.";
    });
    button(actions, "Preview", () => {
      custom = true;
      const selected = options();
      send("plan", selected, "POST", data => {
        if (JSON.stringify(selected) === JSON.stringify(options())) show(data);
      });
    });
    const start = button(actions, "Start run", () => send("run", { action: "start", ...options() }));
    const stop = button(actions, "Stop run", () => send("run", { action: "stop" }));
    return {
      needsPlan: () => !custom,
      render(state, data) {
        if (data && !custom) show(data);
        const run = state.run;
        status.textContent = !run ? "Scanner runs unavailable." :
          run.session_id ? "Running in Drive" : run.running ? "Running" : "Idle";
        start.disabled = !run || run.running;
        stop.disabled = !run || !run.running || !!run.session_id;
        states.replaceChildren();
        for (const n of state.nodes) {
          const result = (run && run.nodes[n.id]) || n.health;
          add(states, "p", [n.name, n.id, planStatus(n.health), result.run_state].filter(Boolean).join(" · "));
        }
        if (!state.nodes.length) add(states, "p", "No boards connected.");
      }
    };
  }

  function hub(root, send) {
    const box = card(root, "Radio hub");
    add(box, "p", "Scanner boards in a hub talk to each other by radio.", "field-warn");
    const wired = add(box, "div");
    const actions = add(box, "div", null, "field-actions");
    const members = card(root, "Members and requests");
    add(members, "p", "Live records from third-party hubs and 6 GHz bridge status are unsupported. " +
      'Neither the "foreign" label nor an imported log confirms partner compatibility or a live connection.');
    const rows = add(members, "div");
    function clear() {
      wired.replaceChildren();
      actions.replaceChildren();
      rows.replaceChildren();
    }
    return { clear, render(state, data) {
      const role = hubRole(state, data);
      clear();
      if (role) add(wired, "p", role.id + " · " + role.text, role.active ? "field-state" : "field-warn");
      if (role?.active) {
        button(actions, "Pair for 60 seconds", () => send("hub", { action: "pair", seconds: 60 }));
        button(actions, "Close pairing", () => send("hub", { action: "pair", seconds: 0 }));
      }
      for (const link of state.links.filter(l => l.state === "ready")) {
        if (role && link.node_id === role.id && !role.active) continue;
        const row = add(wired, "div", null, "field-row");
        add(row, "span", link.port + " · " + link.node_id);
        if (link.node_id !== role?.id) {
          button(row, "Make hub", () => send("hub", { action: "make", port: link.port }));
        }
        button(row, "Unpair board", () => send("hub", { action: "unpair", id: link.node_id }));
      }
      if (!wired.children.length) add(wired, "p", "Open a wired board on the Boards tab.");
      for (const m of data.members) {
        if (m.id === role?.id) continue;
        const row = add(rows, "div", null, "field-row");
        add(row, "span", [m.id, m.state, m.foreign && "foreign", m.rssi != null && m.rssi + " dBm"].filter(Boolean).join(" · "));
        if (!role?.active) continue;
        if (m.state === "pending") button(row, "Admit", () => send("hub", { action: "admit", id: m.id }));
        if (m.state === "admitted") button(row, "Check board", () => send("hub", { action: "hello", id: m.id }));
        button(row, "Forget", () => send("hub", { action: "forget", id: m.id }));
      }
      if (!rows.children.length) add(rows, "p", "No members or requests.");
      for (const d of data.discrepancies) {
        if (d.id !== role?.id) add(rows, "p", d.id + " · " + d.kind.split("_").join(" "), "field-warn");
      }
    } };
  }

  function firmware(root, send) {
    const box = card(root, "Scanner firmware");
    const info = add(box, "div");
    button(box, "Open flash list", () => {
      byId("railtab-device").click();
      byId("subtab-device-fw").click();
    });
    const check = card(root, "Verify local firmware");
    const row = add(check, "div", null, "field-row");
    const folder = input(row, "Folder", "text", "");
    const result = add(check, "p", "", "field-state");
    folder.addEventListener("input", () => { result.textContent = ""; });
    button(row, "Check folder", () => {
      const path = folder.value;
      send("firmware/folder", { folder: path }, "POST", data => {
        if (folder.value === path) result.textContent = data.name + " " + data.version + ": " +
          data.first.map(build => build.chip + " " + build.file).join(", ") + ". " +
          data.verification + " " + data.update.why;
      });
    });
    return { render(state) {
      const f = state.firmware;
      info.replaceChildren();
      add(info, "p", f.name + " " + f.version + " first install");
      for (const board of f.boards) {
        const build = f.builds.find(item => item.chip === board.chip);
        if (build) add(info, "p", board.name + " (" + board.chip + "): " +
          build.file + " at " + build.offset + ", SHA-256 " + build.sha256);
      }
      add(info, "p", "Pinned upstream source: " + f.provenance, "field-note");
      for (const n of state.nodes) add(info, "p", [n.name, n.firmware || "Unknown version", n.firmware_status].join(" · "));
      add(info, "p", f.installation, "field-note");
      add(info, "p", f.verification, "field-note");
      add(info, "p", f.return_to_service, "field-note");
      add(info, "p", f.first_install_note, "field-warn");
      add(info, "p", f.update_note, "field-note");
    } };
  }

  const tabs = { boards, plan, hub, firmware };
  const views = {};
  let current, timer, eventTimer, loaded, cursor = 0, generation = 0;

  function create(tab) {
    const root = byId("scanners-" + tab + "-root");
    const message = add(root, "div", "", "field-note");
    message.setAttribute("role", "status");
    let busy = false;
    async function send(path, body, method, show) {
      if (busy) return;
      busy = true;
      message.textContent = "Waiting for a response…";
      try {
        const data = await request(path, body, method);
        message.textContent = data ? data.outcome || data.detail || "Done." : "Cancelled.";
        if (data && show) show(data);
        if (data && !show && current === tab) syncVisibility(true);
      } catch (e) {
        message.textContent = e.message;
      } finally {
        busy = false;
      }
    }
    const error = add(root, "div", "", "field-warn");
    return { ...tabs[tab](root, send), error };
  }

  function syncVisibility(refresh) {
    const tab = !doc.hidden && active("view-scanners") &&
      Object.keys(tabs).find(key => active("subpanel-scanners-" + key));
    if (tab === current && refresh !== true) return;
    if (current === "hub") views.hub.clear();
    current = tab;
    const token = ++generation;
    win.clearTimeout(timer);
    win.clearTimeout(eventTimer);
    if (!tab) return;
    const view = views[tab] || (views[tab] = create(tab));
    async function events() {
      try {
        const page = await request("events?cursor=" + cursor + "&limit=25");
        if (generation !== token) return;
        view.events(page);
        cursor = page.next_cursor;
      } catch (e) {
        if (generation === token) view.error.textContent = e.message;
      }
      if (generation === token) eventTimer = win.setTimeout(events, 1000);
    }
    async function poll() {
      try {
        if (!loaded) {
          await request("nodes", { action: "load" });
          loaded = true;
        }
        if (generation !== token) return;
        let details;
        if (tab === "boards") details = request("hub").catch(() => null);
        if (tab === "hub" || (tab === "plan" && view.needsPlan())) details = request(tab);
        const [state, data] = await Promise.all([request("state"), details]);
        if (generation !== token) return;
        if (!state.available) throw new Error(state.message || "Scanner nodes are unavailable.");
        view.render(state, data);
        view.error.textContent = tab === "boards" && !data ? "Hub status unavailable." : "";
      } catch (e) {
        if (generation !== token) return;
        if (tab === "hub") view.clear();
        view.error.textContent = e.message;
      }
      if (generation === token) timer = win.setTimeout(poll, 2000);
    }
    if (tab === "boards") events();
    return poll();
  }

  doc.addEventListener("visibilitychange", syncVisibility);
  syncVisibility();
  return { syncVisibility };
});
