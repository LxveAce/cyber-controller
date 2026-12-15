(function (factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory;
  else window.CCLora = factory(document, window);
})(function mount(doc, env) {
  "use strict";

  const tabs = ["radio", "nodes", "chat", "packets", "operators"];
  const names = { meshtastic: "Meshtastic", meshcore: "MeshCore", lorawan: "LoRaWAN" };
  const network = row => names[row.network] || "Unknown";
  const key = row => row.network + ":" + row.node_id;
  const signal = point => point ? point.rssi + " dBm · " + point.snr + " dB SNR" : "—";
  const hops = point => !point || point.hops == null ? "Unknown" : point.hops === 0 ? "Direct" : String(point.hops);
  const place = p => p && p.lat != null && p.lon != null ? p.lat + ", " + p.lon : "Unknown";
  const stamp = t => new Date(t * 1000).toLocaleString();
  const errorText = result => typeof result.message === "string" ? result.message :
    result.reason || result.error || "Request failed";
  function age(t) {
    const seconds = Math.max(0, Math.floor(Date.now() / 1000 - t));
    if (seconds < 60) return seconds + "s";
    if (seconds < 3600) return Math.floor(seconds / 60) + "m";
    return stamp(t);
  }

  function el(tag, text, cls) {
    const node = doc.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function group(cls, ...children) {
    const box = el("div", null, cls);
    box.append(...children);
    return box;
  }
  function label(title, input) {
    const field = el("label", title);
    field.append(input);
    return field;
  }
  function checkbox() {
    const input = el("input");
    input.type = "checkbox";
    return input;
  }
  function button(title, action) {
    const b = el("button", title, "btn");
    b.type = "button";
    b.addEventListener("click", action);
    return b;
  }
  function options(select, pairs) {
    select.replaceChildren(...pairs.map(([value, text]) => {
      const opt = el("option", text);
      opt.value = value;
      return opt;
    }));
  }
  function notice() {
    const node = el("div", "", "field-note");
    node.setAttribute("role", "status");
    return node;
  }
  function table(headings, rows) {
    const grid = el("table", null, "field-table");
    function add(tag, values) {
      const tr = el("tr");
      values.forEach(value => {
        const cell = el(tag);
        if (value && value.tagName) cell.append(value);
        else cell.textContent = value == null ? "—" : value;
        tr.append(cell);
      });
      grid.append(tr);
    }
    add("th", headings);
    rows.forEach(row => add("td", row));
    return grid;
  }

  async function request(path, body) {
    const response = await env.fetch("/api/lora/" + path, body && {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": env.CSRF_TOKEN },
      body: JSON.stringify(body)
    });
    const result = await response.json();
    if (response.status === 409 && result.error === "confirm_required") return result;
    if (!response.ok || (body && result.ok === false)) throw new Error(errorText(result));
    return result;
  }

  const panels = {};
  tabs.forEach(tab => {
    const root = doc.getElementById("lora-" + tab + "-root");
    const status = el("p", "", "field-state");
    const warning = el("p", "", "field-warn");
    const body = group("field-card");
    panels[tab] = { root, status, warning, body };
    root.replaceChildren(status, warning, body);
  });

  const radio = el("select"), country = el("input"), plan = el("select"), wan = checkbox();
  country.maxLength = 2;
  country.size = 4;
  options(plan, [["all", "All"], ["longfast", "LongFast"], ["longturbo", "LongTurbo"], ["meshcore", "MeshCore"]]);
  const start = button("Listen", () => listen(true));
  const stop = button("Stop listening", () => listen(false));
  const radioNote = notice(), turns = el("ul");
  const choices = el("fieldset", null, "field-row");
  choices.append(label("USB radio", radio), label("Country code", country), label("Plan", plan), label("LoRaWAN", wan));
  panels.radio.body.append(choices, group("field-actions", start, stop), radioNote, turns);
  let changing = false, initialized = false, devices = "";
  choices.disabled = start.disabled = stop.disabled = true;

  async function listen(on) {
    changing = true;
    start.disabled = stop.disabled = choices.disabled = true;
    radioNote.textContent = on ? "Starting…" : "Stopping…";
    try {
      const result = await request(on ? "listen" : "listen/stop", on ? {
        radio_id: radio.value, country: country.value.trim().toUpperCase(),
        networks: [plan.value], lorawan: wan.checked
      } : {});
      radioNote.textContent = result.reason || (on ? "Listening started." : "Listening stopped.");
    } catch (err) {
      radioNote.textContent = err.message;
    } finally {
      changing = false;
      if (active === "radio") refresh();
    }
  }

  function showRadio(state, rows) {
    if (!initialized) {
      country.value = state.country || "";
      const preset = state.networks?.length === 1 ? state.networks[0] : "all";
      plan.value = preset === "meshtastic" ? "longfast" : preset;
      wan.checked = !!state.lorawan;
      initialized = true;
    }
    const inventory = JSON.stringify(rows);
    if (devices !== inventory) {
      const previous = radio.value;
      options(radio, [["auto", "Automatic"], ...rows.map(r => [r.id, r.label])]);
      radio.value = rows.some(r => r.id === previous) ? previous : "auto";
      devices = inventory;
    }
    const locked = changing || !state.available || state.session_id != null;
    choices.disabled = start.disabled = locked || state.running;
    stop.disabled = locked || !state.running;
    const current = state.current || {};
    turns.replaceChildren();
    for (const t of state.running ? state.turns || [] : []) {
      const now = t.freq_hz === current.freq_hz && t.network === current.network;
      const line = [now && "Now", network(t), t.label, t.freq_hz / 1e6 + " MHz",
        t.dwell_s && t.dwell_s + "s", t.receive_only && "Receive only"];
      turns.append(el("li", line.filter(Boolean).join(" · "), now ? "lora-current" : ""));
    }
    if (!state.running && !rows.length) turns.append(el("li", "No supported USB radio detected."));
    if (!state.running && !state.country) turns.append(el("li", "Set your country code to choose a regional plan."));
  }

  const aliases = { alias_mt: el("input"), short_mt: el("input"), alias_mc: el("input") };
  const sending = checkbox(), saved = notice(), identity = el("fieldset", null, "field-card");
  identity.disabled = true;
  let loaded = false;
  const save = button("Save preferences", async () => {
    identity.disabled = true;
    try {
      const data = { sending: sending.checked };
      for (const name in aliases) data[name] = aliases[name].value;
      const updated = await request("identity", data);
      for (const name in aliases) aliases[name].value = updated[name];
      saved.textContent = "Preferences saved.";
    } catch (err) {
      saved.textContent = err.message;
    } finally {
      identity.disabled = false;
    }
  });
  identity.append(el("legend", "Public identity"), group("field-row", label("Meshtastic", aliases.alias_mt),
    label("Short name", aliases.short_mt), label("MeshCore", aliases.alias_mc)),
    el("p", "Blank fields keep the saved names.", "field-note"),
    group("field-actions", label("Enable public sending", sending), save), saved);

  const target = el("select"), draft = el("textarea"), budget = el("p", "", "field-note");
  options(target, [["meshtastic", "Meshtastic"], ["meshcore", "MeshCore"]]);
  target.value = "meshtastic";
  draft.maxLength = 160;
  draft.rows = 3;
  const sendNote = notice(), cancelNote = notice();
  const send = button("Send", submit);
  const cancel = button("Stop sending", async () => {
    stopped = true;
    cancel.disabled = true;
    try {
      await request("chat/stop", {});
      cancelNote.textContent = "Stop requested. A transmission in progress may finish.";
    } catch (err) {
      cancelNote.textContent = err.message;
    } finally {
      cancel.disabled = false;
    }
  });
  const messages = group("field-card");
  panels.chat.body.append(group("field-row", label("Network", target), budget),
    label("Public message (160 characters)", draft), group("field-actions", send, cancel),
    sendNote, cancelNote);
  panels.chat.root.append(identity, messages);
  let busy = false, stopped = false, permissions = {};
  const reasons = {
    disabled: "Enable public sending in preferences.",
    radio: "Start listening outside a drive to send.",
    "no turn": "Wait for this network or change the listening plan.",
    "unavailable region": "Sending is unavailable in this region.",
    band: "This channel is receive only."
  };
  function updateBudget() {
    const p = permissions[target.value];
    budget.textContent = p ? [p.danger, p.frequency_hz && p.frequency_hz / 1e6 + " MHz",
      p.used_s.toFixed(2) + " of " + p.allowed_s + "s used this hour",
      reasons[p.reason] || p.reason].filter(Boolean).join(" · ") : "Sending unavailable";
    send.disabled = busy || !p || !p.ok || !draft.value.trim();
  }
  target.addEventListener("change", updateBudget);
  draft.addEventListener("input", updateBudget);
  updateBudget();

  async function submit() {
    const body = { network: target.value, text: draft.value };
    const run = generation;
    stopped = false;
    busy = true;
    updateBudget();
    sendNote.textContent = "Submitting…";
    cancelNote.textContent = "";
    try {
      let result = await request("chat", body);
      if (result.error === "confirm_required") {
        const prompt = [result.level, ...(result.notes || []), "Send publicly on " + network(body) + "?", body.text];
        if (stopped || run !== generation || draft.value !== body.text || target.value !== body.network ||
            !env.confirm(prompt.join("\n"))) {
          sendNote.textContent = "Message not sent.";
          return;
        }
        result = await request("chat", { ...body, confirm: true });
      }
      if (!result.ok) throw new Error(errorText(result));
      if (draft.value === body.text && target.value === body.network) draft.value = "";
      sendNote.textContent = [result.state, result.identity_notice].filter(Boolean).join(" · ");
    } catch (err) {
      sendNote.textContent = err.message;
    } finally {
      busy = false;
      updateBudget();
    }
  }

  let selected = null;
  const detail = el("div"), peers = el("div");
  panels.nodes.body.append(detail, peers);
  function showPeer(rows) {
    if (!selected) return;
    const peer = rows.find(row => key(row) === selected);
    const close = button("Close details", () => { selected = null; detail.replaceChildren(); });
    if (!peer) {
      detail.replaceChildren(el("p", "This node is no longer in the list."), close);
      return;
    }
    detail.replaceChildren(el("strong", [peer.name, peer.short_name, peer.node_id, peer.role].filter(Boolean).join(" · ")),
      el("p", "First heard " + stamp(peer.first_seen) + " · Last heard " + stamp(peer.last_seen) + " · Count " + peer.heard),
      el("p", "Reported position " + place(peer.reported) + " · Receiver at best signal " + place(peer.best)), close);
  }

  function render(tab, rows, page) {
    const out = panels[tab].body;
    if (tab === "chat") {
      permissions = page.permissions || {};
      updateBudget();
      const all = rows.concat(page.outgoing || []).sort((a, b) => b.time_utc - a.time_utc);
      messages.replaceChildren(...all.map(m => group("lora-message",
        el("strong", (m.mine ? "You" : m.sender) + " · " + network(m)),
        el("span", [age(m.time_utc), m.state, m.detail].filter(Boolean).join(" · "), "field-state"),
        el("p", m.text))));
      if (!all.length) messages.textContent = "No public messages yet.";
    } else if (tab === "nodes") {
      showPeer(rows);
      peers.replaceChildren(rows.length ? table(["Network", "Node", "Origin", "Hops", "Best signal", "Age"],
        rows.map(p => [network(p), button(p.name || p.node_id, () => { selected = key(p); showPeer(rows); }),
          p.origin + (p.via_mqtt ? " · MQTT" : ""), hops(p.best), signal(p.best), age(p.last_seen)]))
        : el("p", "No nodes heard yet."));
    } else if (tab === "packets") {
      out.replaceChildren(rows.length ? table(["Network", "Kind", "Source", "MHz", "Signal", "Age"],
        rows.map(p => [network(p), p.kind, p.name || p.node_id || p.decoded?.net_id, p.freq_hz / 1e6, signal(p), age(p.time_utc)]))
        : el("p", "No packets heard yet."));
    } else {
      out.replaceChildren(rows.length ? table(["LoRaWAN NetID", "Operator", "Match", "Count", "Best RSSI", "Age"],
        rows.map(o => [o.net_id, o.operator, o.exact ? "Exact" : "Estimate", o.count, o.rssi_best + " dBm", age(o.last_seen)]))
        : el("p", "No LoRaWAN operators heard yet."));
    }
  }

  let active, timer, generation = 0;
  function refresh() {
    env.clearTimeout(timer);
    const run = ++generation, tab = active;
    if (!tab) return;
    const panel = panels[tab];
    let cursor = 0, rows = [], tick = 0, source;
    const id = tab === "nodes" ? key : tab === "chat" ? row => row.id : row => row.seq;
    async function poll() {
      try {
        let s;
        if (tab === "radio" || tick % 2 === 0) {
          s = await request("state");
          if (run !== generation) return;
          const listening = s.running ? (s.session_id != null ? "Drive listening" : "Listening") : "Off";
          panel.status.textContent = [s.available ? listening : "LoRa unavailable", s.radio_id,
            s.waiting_for_fix ? "Waiting for position" : "", s.reason].filter(Boolean).join(" · ");
          const next = JSON.stringify([s.running, s.radio_id, s.session_id]);
          if (next !== source) cursor = 0;
          source = next;
        }
        if (tab === "radio") {
          const radios = await request("radios?cursor=0&limit=500");
          if (run !== generation) return;
          showRadio(s, radios.rows);
          panel.warning.textContent = "";
        } else {
          if (tab === "chat" && !loaded) {
            const settings = await request("identity");
            if (run !== generation) return;
            for (const name in aliases) aliases[name].value = settings[name] || "";
            sending.checked = settings.sending;
            loaded = true;
            identity.disabled = false;
          }
          if (tab === "operators" || tick % 10 === 0) cursor = 0;
          const page = await request(tab + "?cursor=" + cursor + "&limit=500");
          if (run !== generation) return;
          const reset = page.next_cursor < cursor;
          if (reset) cursor = 0;
          if (!cursor) rows = page.rows;
          else {
            const changed = new Set(page.rows.map(id));
            rows = page.rows.concat(rows.filter(row => !changed.has(id(row)))).slice(0, 500);
            if (tab === "nodes") rows.sort((a, b) => b.last_seen - a.last_seen);
          }
          cursor = reset ? 0 : page.next_cursor;
          panel.warning.textContent = page.dropped ? page.dropped + " updates omitted." : "";
          render(tab, rows, page);
        }
        tick++;
      } catch (err) {
        if (run === generation) panel.warning.textContent = err.message;
      } finally {
        if (run === generation) timer = env.setTimeout(poll, tab === "radio" ? 2000 : 1000);
      }
    }
    poll();
  }
  function syncVisibility() {
    const on = id => doc.getElementById(id).classList.contains("on");
    const tab = !doc.hidden && on("view-lora") && tabs.find(name => on("subpanel-lora-" + name));
    if (active === tab) return;
    active = tab;
    refresh();
  }
  doc.addEventListener("visibilitychange", syncVisibility);
  syncVisibility();
  return { syncVisibility };
});
