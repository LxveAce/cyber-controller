(function (mount) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = { mount };
    return;
  }
  const root = document.getElementById("hostradio-root");
  if (!root) return;
  window.CCHostRadio = mount(document, root, {
    fetch: (url, options) => window.fetch(url, options),
    csrf: () => window.CSRF_TOKEN || "",
    setTimeout: (fn, ms) => window.setTimeout(fn, ms),
    clearTimeout: id => window.clearTimeout(id),
    visible: () => !document.hidden && !!document.querySelector("#view-drive.on #subpanel-drive-sources.on"),
  });
  document.addEventListener("visibilitychange", window.CCHostRadio.syncVisibility);
  window.CCHostRadio.syncVisibility();
})(function mount(doc, root, deps) {
  "use strict";

  function el(tag, text = "", cls = "") {
    const node = doc.createElement(tag);
    node.textContent = text;
    node.className = cls;
    return node;
  }

  function row(...children) {
    const line = el("div", "", "field-row");
    line.append(...children);
    return line;
  }

  function label(text, input) {
    const name = el("label", text + " ");
    name.append(input);
    return name;
  }

  function button(text, click) {
    const control = el("button", text);
    control.type = "button";
    control.addEventListener("click", click);
    return control;
  }

  function choices(select, names) {
    const previous = select.value;
    select.replaceChildren(...names.map(name => {
      const option = el("option", name);
      option.value = name;
      return option;
    }));
    select.value = names.includes(previous) ? previous : names[0] || "";
  }

  const info = el("p", "", "field-state");
  const notice = el("p", "", "field-note");
  notice.setAttribute("role", "status");
  const table = el("table", "", "field-table");
  const headings = el("tr");
  for (const column of ["Adapter", "Bands", "Role", "Activity", "Deep scan"]) {
    headings.append(el("th", column));
  }
  const head = el("thead");
  const rows = el("tbody");
  head.append(headings);
  table.append(head, rows);
  const refresh = button("Refresh adapters", () => post("refresh", {}));
  const wifi = el("p", "", "field-state");
  const adapter = el("select");
  const sweep = button("Sweep now", () => post("sweep", { adapter: adapter.value }));
  const ble = el("span", "", "field-state");
  const bluetooth = button("Start Bluetooth", () => post("ble", { action: state.ble.running ? "off" : "on" }));
  const deep = el("p", "", "field-state");
  const plan = el("select");
  choices(plan, ["balanced", "flock"]);
  const monitor = el("select");
  const scan = button("Start deep scan", () => post("deepscan", state.deepscan.running
    ? { action: "stop" } : { action: "start", adapter: monitor.value, plan: plan.value }));
  const program = el("p", "", "field-note");
  const path = el("input");
  path.type = "text";
  path.placeholder = "Full path on this computer";
  const save = button("Save path", () => {
    if (path.value.trim()) post("programs", { path: path.value.trim() });
    else notice.textContent = "Enter the full path to tshark.";
  });
  const clear = button("Clear path", () => post("programs", { path: "" }));
  const card = el("section", "", "field-card");
  card.append(el("h3", "Host radios"), info, row(refresh, wifi), table,
    el("p", "An active scan sends probe requests.", "field-note"),
    row(label("Wi-Fi adapter", adapter), sweep),
    el("h4", "Bluetooth LE"), row(bluetooth, ble),
    el("h4", "Deep scan"), deep, row(label("Plan", plan), label("Adapter", monitor), scan),
    program, row(label("tshark", path), save, clear), notice);
  root.replaceChildren(card);

  let state = { adapters: [], capabilities: [], wifi: {}, ble: {}, deepscan: {} };
  let pending = false;
  const join = (...parts) => parts.filter(Boolean).join(" · ");

  function controls() {
    const blocked = pending || !state.local;
    refresh.disabled = blocked || !state.wifi.available;
    adapter.disabled = sweep.disabled = blocked || !state.wifi.available || !adapter.value;
    bluetooth.disabled = blocked || (!state.ble.available && !state.ble.running);
    const canStart = state.deepscan.available && state.adapters.length > 0;
    monitor.disabled = plan.disabled = blocked || !canStart || state.deepscan.running;
    scan.disabled = blocked || (!canStart && !state.deepscan.running);
    path.disabled = save.disabled = blocked;
    clear.disabled = blocked || !state.tshark_configured;
  }

  function activity(worker, listener) {
    if (listener) {
      const { frames, dropped, frames_per_s, cpu, channels, error } = listener;
      const total = frames + dropped;
      const share = total > 0 ? (100 * dropped / total).toFixed(1) + "%" : "share unavailable";
      return join(frames_per_s + " frames/s", frames != null && frames + " accepted", dropped + " dropped (" + share + ")",
        cpu != null && cpu + "% CPU", channels ? channels + " channels" : "Current channel", error);
    }
    if (worker) return join(worker.method, worker.sweeps + " sweeps", worker.sweep_seconds + " s",
      worker.count + " observations", worker.freshness, worker.error, worker.fallback);
    return "";
  }

  function render(data) {
    state = { ...state, ...data };
    const { adapters, capabilities, deepscan: d, ble: b, wifi: w } = state;
    info.textContent = state.local ? "" : "Controls are available only at this computer.";
    const workers = w.workers || [];
    const listeners = d.listeners || [];
    if (data.adapters) {
      const names = adapters.map(a => a.interface);
      choices(adapter, names);
      choices(monitor, ["auto", ...names]);
    }
    const radios = new Map([...workers, ...listeners, ...adapters].map(a => [a.interface, a]));
    rows.replaceChildren();
    for (const [name, radio] of radios) {
      const worker = workers.find(a => a.interface === name);
      const listener = listeners.find(a => a.interface === name);
      const capability = capabilities.find(a => a.interface === name);
      const role = listener ? (d.running && !listener.error ? "Listening" : "Stopped")
        : worker ? "Sweeping" : radio.connected ? "Connected" : "Idle";
      const item = el("tr");
      const eligibility = capability ? capability.reason || (capability.available && "Ready") : state.capabilities_reason;
      for (const value of [join(name, radio.label), radio.band_label || (radio.bands || []).join(", "),
        role, activity(worker, listener) || radio.reason, listener ? d.plan : eligibility]) {
        item.append(el("td", value || "—"));
      }
      rows.append(item);
    }
    table.hidden = !radios.size;
    const inventory = w.adapters_checked === false ? "Refresh to check Wi-Fi adapters and deep scan support."
      : !radios.size && w.available && "No Wi-Fi adapters found.";
    wifi.textContent = join(inventory, w.reason, w.fallback);
    bluetooth.textContent = b.running ? "Stop Bluetooth" : "Start Bluetooth";
    ble.textContent = join(b.running ? "Listening" : "Off", b.reason,
      b.observations != null && b.observations + " observations", b.restarts != null && b.restarts + " restarts");
    scan.textContent = d.running ? "Stop deep scan" : "Start deep scan";
    deep.textContent = join(d.requested && "Requested " + d.plan, d.running ? "Listening" : "Off",
      d.reason || d.error, d.fallback);
    program.textContent = state.tshark_configured
      ? "Deep scan uses the configured TShark path." : "Deep scan looks for tshark on PATH.";
    controls();
  }

  let timer, reading = false, visible = false, brief = 0, generation = 0;

  async function poll() {
    if (!visible || pending || reading) return;
    const current = generation;
    reading = true;
    try {
      const response = await deps.fetch("/api/hostradio/state" + (brief ? "?brief=1" : ""), { credentials: "same-origin" });
      const data = await response.json();
      if (!response.ok) throw new Error(data.message || "Host radios unavailable.");
      if (current === generation) {
        render(data);
        brief = (brief + 1) % 15;
      }
    } catch (error) {
      if (current === generation) info.textContent = "Could not refresh host radios. " + error.message;
    } finally {
      reading = false;
      if (visible && !pending) {
        if (current !== generation) poll();
        else timer = deps.setTimeout(poll, 2000);
      }
    }
  }

  async function post(route, body) {
    generation++;
    pending = true;
    controls();
    deps.clearTimeout(timer);
    notice.textContent = "Working…";
    try {
      const response = await deps.fetch("/api/hostradio/" + route, {
        method: "POST", credentials: "same-origin", body: JSON.stringify(body),
        headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf() },
      });
      const result = await response.json();
      if (!response.ok || result.ok === false) throw new Error(result.message || result.reason || "Request refused.");
      if (route === "programs") path.value = "";
      notice.textContent = route === "sweep" ? join(result.count + " observations", result.method, result.freshness,
        result.fallback) : result.message || "Done.";
    } catch (error) {
      notice.textContent = error.message;
    } finally {
      pending = false;
      controls();
      brief = 0;
      poll();
    }
  }

  function syncVisibility() {
    const next = deps.visible();
    if (visible === next) return;
    visible = next;
    generation++;
    deps.clearTimeout(timer);
    brief = 0;
    if (visible) poll();
  }

  controls();
  return { syncVisibility, render };
});
