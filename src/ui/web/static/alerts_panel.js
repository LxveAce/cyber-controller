(function (browser) {
  "use strict";

  function entryKind(value) {
    if (/^[a-f0-9]{2}([:-][a-f0-9]{2}){5}$/i.test(value)) return "Address";
    return /[*?]/.test(value) ? "Pattern" : "Name";
  }

  function addEntry(rows, value, list) {
    const entry = value.trim();
    const width = list === "watch" ? 32 : 64;
    if (!entry || entry.length > width) throw new Error("Enter 1 to " + width + " characters.");
    if (rows.some(row => row.toLowerCase() === entry.toLowerCase())) throw new Error("Already listed.");
    if (list === "watch" && rows.length >= 8) throw new Error("My alerts holds eight entries.");
    return [entry, ...rows].slice(0, list === "watch" ? 8 : 32);
  }

  if (!browser) {
    module.exports = { entryKind, addEntry };
    return;
  }

  const doc = browser.document;
  const feed = doc.getElementById("alerts-feed-root");
  const recon = doc.getElementById("alerts-recon-root");
  const prefs = doc.getElementById("alerts-prefs-root");
  if (!feed || !recon || !prefs) return;
  const banner = () => browser.CCAlertBanner;
  const signal = value => Number.isFinite(value) ? value + " dBm" : "No signal reading";
  const when = value => new Date(value * 1000).toLocaleString();
  let active, timer, version = 0;

  function el(tag, text, className) {
    const node = doc.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  }

  function row(...items) {
    const box = el("div", null, "field-row");
    box.append(...items);
    return box;
  }

  function label(text, control) {
    const node = el("label", text);
    node.append(control);
    return node;
  }

  function check(on) {
    const node = el("input");
    node.type = "checkbox";
    node.checked = on;
    return node;
  }

  function select(options, selected) {
    const node = el("select");
    for (const [value, text] of Object.entries(options)) {
      const option = el("option", text);
      option.value = value;
      node.append(option);
    }
    node.value = selected;
    return node;
  }

  function message(root, text, problem = false) {
    const out = root.querySelector(".alerts-message");
    out.classList.toggle("field-warn", problem);
    out.textContent = text;
  }

  function button(text, action) {
    const node = el("button", text);
    let problem;
    node.type = "button";
    node.addEventListener("click", async () => {
      const root = node.closest(".alerts-panel");
      node.disabled = true;
      problem?.remove();
      message(root, "");
      try { await action(); }
      catch (error) {
        if (error.listConflict) {
          problem = el("span", error.message, "field-warn");
          problem.setAttribute("role", "alert");
          node.parentNode.append(problem);
        } else message(root, error.message, true);
      }
      finally { node.disabled = false; }
    });
    return node;
  }

  async function request(path, body, method = "POST") {
    const options = { mode: "same-origin" };
    if (body !== undefined) {
      options.method = method;
      const wav = body instanceof browser.File;
      options.headers = { "X-CSRF-Token": browser.CSRF_TOKEN, "Content-Type": wav ? "audio/wav" : "application/json" };
      options.body = wav ? body : JSON.stringify(body);
    }
    const response = await browser.fetch("/api/alerts/" + path, options);
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(result.error || result.reason || "Alerts unavailable. Check your session.");
      error.listConflict = path === "lists" && response.status === 409;
      throw error;
    }
    return result;
  }

  function exportForm(source) {
    const form = el("form", null, "field-row alerts-export");
    form.action = "/api/alerts/evidence/export";
    const hidden = el("input");
    hidden.type = "hidden";
    hidden.name = "source";
    hidden.value = source;
    const format = select({ jsonl: "JSON lines", csv: "CSV" }, "jsonl");
    format.name = "format";
    const addresses = check(false);
    addresses.name = "addresses";
    addresses.value = "1";
    form.append(hidden, label("Format", format), label("Include addresses and private details", addresses),
      el("button", "Export recent alerts"));
    return form;
  }

  for (const root of [feed, recon, prefs]) {
    root.classList.add("alerts-panel");
    const output = el("p", "", "alerts-message");
    output.setAttribute("role", "status");
    root.replaceChildren(output);
  }

  function evidence(item) {
    const box = el("div", null, "alerts-facts");
    const sources = (item.sources || []).map(s => [s.family, s.id, s.via].filter(Boolean).join(" · "));
    const entries = [
      ["Evidence", (item.evidence || []).join(" · ") || "No evidence supplied"],
      ["Name", item.name], ["Vendor", item.vendor], ["Owner", item.owner],
      ["Identifier", item.address || item.key], ["Transport", item.transport],
      ["Peak", signal(item.rssi_peak ?? item.best_rssi)], ["Observations", item.count],
      ["First seen", when(item.first_seen)], ["Last seen", when(item.last_seen)],
      ["Sources", sources.join(", ")], ["Receiver", item.receiver && item.receiver.lat + ", " + item.receiver.lon],
      ["Incident", item.incident], ["State", item.state]
    ];
    for (const [title, value] of entries) {
      if (value == null || value === "") continue;
      const line = el("div");
      line.append(el("span", title), el("bdi", String(value)));
      box.append(line);
    }
    return box;
  }

  const summary = el("p", "", "field-note");
  const schedule = el("p", "", "field-note");
  const notices = el("div");
  let quiet = false;
  const quietButton = button("Quiet 10 min", async () => {
    updateQuiet(await banner().setQuiet(!quiet));
  });
  function updateQuiet(data) {
    quiet = data.temporary_quiet ?? data.quiet;
    schedule.hidden = !data.quiet_hours_until;
    schedule.textContent = schedule.hidden ? "" : "Quiet hours on until " + data.quiet_hours_until + ".";
    const left = data.quiet_seconds;
    quietButton.textContent = quiet ? "Resume · " + Math.floor(left / 60) + ":" + String(left % 60).padStart(2, "0") : "Quiet 10 min";
  }
  feed.append(row(el("h3", "Recent drive alerts"), quietButton), schedule, summary, notices, exportForm("drive"));

  async function silence(item, permanent) {
    if (permanent) {
      const lists = await request("lists");
      const skip = addEntry(lists.skip, item.key, "skip");
      if (lists.skip.length === 32 && !browser.confirm("Replace the oldest silenced entry?")) return;
      await request("lists", { skip });
    } else {
      await request("lists", { silence: item.id });
    }
    message(feed, permanent ? "Added to the silenced list." : "Silenced for this drive.");
  }

  function notice(item) {
    const details = el("details", null, "alerts-item");
    details.dataset.id = item.id;
    const top = el("summary");
    const info = el("div");
    const actions = row();
    const dismiss = button("Dismiss", async () => {
      await request(encodeURIComponent(item.id) + "/dismiss", {});
      refresh();
    });
    actions.append(dismiss);
    if (!item.incident && !item.key.startsWith("flood:")) {
      const mute = button("Silence this drive (N)", () => silence(item, false));
      mute.className = "alerts-silence";
      actions.append(mute, button("Add to silenced list", () => silence(item, true)));
    }
    details.append(top, info, actions);
    details.update = current => {
      const snapshot = JSON.stringify(current);
      if (details.snapshot === snapshot) return;
      details.snapshot = snapshot;
      item = current;
      dismiss.hidden = item.state === "dismissed";
      top.replaceChildren(el("strong", item.label), el("span", item.confidence),
        el("span", signal(item.rssi_peak)), el("span", "× " + item.count),
        el("span", when(item.time_utc)), el("span", item.state));
      if (details.open) info.replaceChildren(evidence(item));
    };
    details.addEventListener("toggle", () => {
      if (details.open) {
        for (const other of notices.querySelectorAll("details[open]")) if (other !== details) other.open = false;
        info.replaceChildren(evidence(item));
      }
    });
    return details;
  }

  function renderFeed(data) {
    updateQuiet(data);
    summary.textContent = (data.rows.length ? data.rows.length + " most recent · " + data.session_id : "No drive alerts yet") +
      " · " + data.dropped + " older · " + data.input_dropped + " missed · " + data.errors + " errors";
    const old = new Map(Array.from(notices.children, node => [node.dataset.id, node]));
    for (const [index, item] of data.rows.slice().reverse().entries()) {
      const node = old.get(item.id) || notice(item);
      old.delete(item.id);
      node.update(item);
      if (notices.children[index] !== node) notices.insertBefore(node, notices.children[index] || null);
    }
    for (const node of old.values()) node.remove();
  }

  const view = select({ flagged: "Flagged", all: "All devices" }, "flagged");
  const sort = select({ threat: "Threat", signal: "Signal", recent: "Most recent" }, "threat");
  const activity = el("p", "", "field-note");
  const devices = el("div", null, "alerts-devices");
  const detail = el("div");
  const sources = { hostradio: check(false), boards: check(false), scanners: check(false) };
  let running = false, offset = 0;
  const start = button("Start Recon", async () => {
    const selected = Object.keys(sources).filter(key => sources[key].checked);
    if (!running && !selected.length) throw new Error("Select a source first.");
    await request("recon", running ? { action: "stop" } : { action: "start", sources: selected });
    offset = 0;
    nextStatus = 0;
    detail.className = "";
    detail.replaceChildren();
    refresh();
  });
  const previous = button("Previous", () => { offset = Math.max(0, offset - 50); refresh(); });
  const next = button("Next", () => { offset += 50; refresh(); });
  previous.disabled = next.disabled = true;
  const position = el("span");
  for (const control of [view, sort]) control.addEventListener("change", () => { offset = 0; refresh(); });
  const sourceCard = el("div", null, "field-card");
  sourceCard.append(row(label("This computer", sources.hostradio), label("Boards", sources.boards),
    label("Scanner nodes", sources.scanners), start),
    el("p", "Use authorized sources only. Active scans can send ordinary station traffic.", "field-note"), activity);
  recon.append(sourceCard, row(label("Show", view), label("Order", sort), previous, position, next),
    detail, devices, exportForm("recon"));

  function renderDevices(data) {
    const { rows, total } = data;
    previous.disabled = !offset;
    next.disabled = offset + rows.length >= total;
    position.textContent = rows.length ? (offset + 1) + "–" + (offset + rows.length) + " of " + total : "No devices";
    const before = devices.querySelector("button:focus")?.dataset.key;
    const table = el("table", null, "field-table");
    const titles = el("tr");
    for (const name of ["Device", "Kind", "Grade", "Signal", "Last seen"]) titles.append(el("th", name));
    table.append(titles);
    for (const item of rows) {
      const line = el("tr");
      const open = button(item.name || item.address, async () => {
        const selected = await request("recon/devices/" + encodeURIComponent(item.key));
        detail.className = "field-card";
        detail.replaceChildren(row(el("strong", selected.label), button("Close details", () => {
          detail.className = "";
          detail.replaceChildren();
        })), evidence(selected));
      });
      open.dataset.key = item.key;
      const cell = el("td");
      cell.append(open);
      line.append(cell, el("td", item.label), el("td", item.confidence), el("td", signal(item.rssi)),
        el("td", when(item.last_seen)));
      table.append(line);
    }
    devices.replaceChildren(table);
    if (before) Array.from(table.querySelectorAll("button")).find(b => b.dataset.key === before)?.focus({ preventScroll: true });
  }

  const personal = el("div", null, "alerts-lists");
  const settings = el("div", null, "field-card");
  const sounds = el("div", null, "field-card");
  prefs.append(settings, personal, sounds);

  function renderLists(lists) {
    personal.replaceChildren();
    for (const key of ["watch", "skip"]) {
      const watch = key === "watch";
      const values = lists[key], input = el("input");
      input.maxLength = watch ? 32 : 64;
      input.placeholder = watch ? "Name, pattern or address" : "Name or address";
      input.setAttribute("aria-label", input.placeholder);
      if (watch) input.id = "alerts-watch";
      const box = el("div", null, "field-card");
      const save = async entries => {
        renderLists(await request("lists", { [key]: entries }));
        message(prefs, "List saved.");
      };
      const add = button("Add", async () => {
        const entries = addEntry(values, input.value, key);
        if (!watch && values.length === 32 && !browser.confirm("Replace the oldest silenced entry?")) return;
        await save(entries);
      });
      input.addEventListener("keydown", event => {
        if (event.key === "Enter") { event.preventDefault(); add.click(); }
      });
      box.append(el("h3", (watch ? "My alerts" : "Silenced") + " · " + values.length + (watch ? "/8" : "/32")),
        el("p", watch ? "Match the start of a name, use * or ?, or enter an address." :
          "Skip future notices. Saved alerts and WiGLE exclusions stay unchanged.", "field-note"),
        row(input, add));
      for (const entry of values) {
        const remove = button("Remove", async () => {
          if (browser.confirm("Remove this entry from the list?")) await save(values.filter(v => v !== entry));
        });
        remove.className = "alerts-remove";
        box.append(row(el("bdi", entry), el("span", watch ? entryKind(entry) : "", "field-state"), remove));
      }
      personal.append(box);
    }
  }

  function renderPrefs(data, clips) {
    const { prefs: saved, kinds } = data;
    const enabled = check(saved.enabled), tones = check(saved.tones);
    const placement = select({ bottom: "Bottom", top: "Top" }, saved.placement);
    const volume = select({ high: "100%", kinda: "70%", medium: "45%", low: "20%", off: "Off" }, saved.volume);
    const grades = { low: "Low", medium: "Medium", high: "High" };
    const display = select(grades, saved.recon_display_min), alert = select(grades, saved.recon_alert_min);
    const choices = Object.fromEntries(banner().tones.map(tone => [tone, tone]));
    for (const clip of clips) choices["my:" + clip.name] = "My sound · " + clip.name;
    choices.silent = "Silent";
    const table = el("table", null, "field-table");
    const header = el("tr");
    for (const title of ["Notify", "Sound", "Mute", ""]) header.append(el("th", title));
    table.append(header);
    const controls = kinds.map(kind => {
      const key = kind.key;
      const selected = check(saved.categories.length ? saved.categories.includes(key) : kind.default);
      const muted = check(saved.mute.includes(key));
      muted.setAttribute("aria-label", "Mute " + kind.label);
      const fallback = banner().defaultTone(key);
      const tone = select({ "": "Default · " + fallback, ...choices }, saved.sounds[key] || "");
      tone.setAttribute("aria-label", "Sound for " + kind.label);
      const line = el("tr");
      for (const control of [label(kind.label, selected), tone, muted,
        button("Preview", () => banner().preview(tone.value || fallback, volume.value))]) {
        const cell = el("td");
        cell.append(control);
        line.append(cell);
      }
      table.append(line);
      return { key, selected, muted, tone };
    });
    const save = button("Save preferences", async () => {
      const categories = controls.filter(c => c.selected.checked).map(c => c.key);
      if (enabled.checked && !categories.length) throw new Error("Choose a kind or turn off drive alerts.");
      const assignments = Object.fromEntries(controls.filter(c => c.tone.value).map(c => [c.key, c.tone.value]));
      await request("prefs", {
        enabled: enabled.checked, placement: placement.value, tones: tones.checked, volume: volume.value,
        categories, mute: controls.filter(c => c.muted.checked).map(c => c.key), sounds: assignments,
        recon_display_min: display.value, recon_alert_min: alert.value
      });
      banner().refresh();
      message(prefs, "Saved. Detection settings apply when the next drive or Recon session starts.");
      renderSounds((await request("sounds")).rows, volume);
    });
    settings.replaceChildren(row(el("h3", "Notifications"), label("Drive alerts", enabled),
      label("Placement", placement), label("Sounds", tones), label("Volume", volume)),
      row(el("span", "Recon minimum grade"), label("Display", display), label("Alert", alert)),
      table, save);
    renderSounds(clips, volume);
  }

  function renderSounds(clips, volume) {
    const input = el("input");
    input.type = "file";
    input.accept = ".wav,audio/wav";
    input.setAttribute("aria-label", "WAV clip");
    const upload = button("Add sound", async () => {
      const file = input.files[0];
      if (!file || !/\.wav$/i.test(file.name) || file.size > 2097152) throw new Error("Choose a WAV up to 2 MiB.");
      await request("sounds?name=" + encodeURIComponent(file.name.slice(0, -4)), file);
      await updateChoices();
      message(prefs, "Sound added.");
    });
    async function updateChoices() {
      const library = (await request("sounds")).rows;
      for (const picker of settings.querySelectorAll("td select")) {
        const value = picker.value;
        for (const option of Array.from(picker.options)) if (option.value.startsWith("my:")) option.remove();
        for (const clip of library) {
          const option = el("option", "My sound · " + clip.name);
          option.value = "my:" + clip.name;
          picker.insertBefore(option, picker.lastChild);
        }
        picker.value = value;
        if (picker.selectedIndex < 0) picker.value = "";
      }
      renderSounds(library, volume);
      banner().refresh();
    }
    sounds.replaceChildren(el("h3", "My sounds · " + clips.length + "/20"),
      el("p", "Uncompressed WAV, up to 2 MiB. The first six seconds play in mono.", "field-note"),
      row(input, upload));
    for (const clip of clips) {
      const usage = clip.used_by.length ? "Used by " + clip.used_by.join(", ") : "Unused";
      const remove = button("Remove", async () => {
        if (!browser.confirm("Remove this clip and restore its assignments to defaults?")) return;
        await request("sounds/" + encodeURIComponent(clip.name), {}, "DELETE");
        await updateChoices();
        message(prefs, "Sound removed.");
      });
      sounds.append(row(el("bdi", clip.name), el("span", usage, "field-note"),
        button("Preview", () => banner().preview("my:" + clip.name, volume.value)), remove));
    }
  }

  async function refresh() {
    browser.clearTimeout(timer);
    const ticket = ++version;
    if (!active) return;
    try {
      if (active === feed) {
        const data = await request("feed?cursor=0&limit=100");
        if (ticket === version) renderFeed(data);
      } else if (active === prefs) {
        const [data, lists, library] = await Promise.all([request("prefs"), request("lists"), request("sounds")]);
        if (ticket !== version) return;
        renderPrefs(data, library.rows);
        renderLists(lists);
      } else {
        const query = new URLSearchParams({ view: view.value, sort: sort.value, cursor: offset, limit: 50 });
        const data = await request("recon/devices?" + query);
        if (ticket !== version) return;
        renderDevices(data);
        if (Date.now() >= nextStatus) {
          const state = await request("recon/state");
          if (ticket !== version) return;
          nextStatus = Date.now() + 1900;
          running = state.running;
          start.textContent = running ? "Stop Recon" : "Start Recon";
          for (const control of Object.values(sources)) control.disabled = running;
          activity.textContent = (running ? "Running" : "Stopped") + " · " + state.devices + " devices · " +
            state.flagged + " flagged · " + state.logged + " logged · " + state.dropped + " retired · " +
            state.log_errors + " log errors " + state.errors.join(" ");
        }
      }
    } catch (error) {
      if (ticket === version) message(active, error.message, true);
    }
    if (ticket === version && active !== prefs) timer = browser.setTimeout(refresh, 1000);
  }

  let nextStatus = 0;
  function syncVisibility() {
    const visible = !doc.hidden && doc.querySelector("#view-alerts.on .sub.on .alerts-panel");
    if (visible === active) return;
    active = visible;
    nextStatus = 0;
    refresh();
    banner()?.syncVisibility();
  }

  doc.addEventListener("keydown", event => {
    if (!active || event.defaultPrevented || event.repeat || event.isComposing || event.altKey || event.metaKey ||
        event.ctrlKey || doc.querySelector('dialog[open], [aria-modal="true"]:not([hidden])') ||
        event.target.closest?.("input, textarea, select, [contenteditable], [role=textbox]")) return;
    const key = event.key.toLowerCase();
    if (key === "n" && active === feed) notices.querySelector("details[open] .alerts-silence")?.click();
    else if (key === "a" && active === prefs) doc.getElementById("alerts-watch")?.focus();
    else if (key === "d" && active === prefs) event.target.closest(".alerts-remove")?.click();
    else return;
    event.preventDefault();
  });
  doc.addEventListener("visibilitychange", syncVisibility);
  browser.CCAlerts = { syncVisibility };
  syncVisibility();
})(typeof window === "undefined" ? null : window);
