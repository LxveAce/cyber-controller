(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("../../kit/registry.js"));
  else root.CCNotifications = factory(root.CCCommandRegistry);
})(globalThis, function (commands) {
  "use strict";

  const lists = {
    watch: { title: "My alerts", limit: 8, width: 32, label: "Name, pattern or address" },
    skip: { title: "Silenced", limit: 32, width: 64, label: "Name or address" }
  };
  const grades = { low: "Low", medium: "Medium", high: "High" };
  const placements = { bottom: "Bottom", top: "Top" };
  const volumes = { high: "100%", kinda: "70%", medium: "45%", low: "20%", off: "Off" };
  const tones = ("siren yelp chirp caw shutter ping blip scream hilo sonar laser owl horn " +
    "whistle oolala powerup arcade sprinter boost beacon wrist").split(" ");
  const defaults = new Map([["axon", "siren"], ["flock", "caw"], ["glasses", "ping"], ["adult", "oolala"]]);

  function createRegistry({ slug, version, commands: items }) {
    if (slug !== "notifications") throw Error("Invalid Notifications page.");
    return commands.createRegistry({ version, commands: items, revision: "notifications-v1", disabled: {} }, {
      pages: [slug], contexts: ["document"], roles: ["operator"], capabilities: [],
      handlers: ["load", "save", "focus", "add", "replace", "remove", "preview", "upload",
        "removeSound", "quiet", "resume"].map(name => slug + "." + name)
    });
  }

  function addEntry(list, values, input) {
    const { width, limit } = lists[list];
    const entry = input.trim();
    if (!entry || [...entry].length > width || /[\p{C}\p{Zl}\p{Zp}]/u.test(entry)) {
      throw Error("Use 1 to " + width + " printable characters.");
    }
    if (values.some(value => value.toLowerCase() === entry.toLowerCase())) throw Error("Already listed.");
    if (list === "watch" && values.length >= limit) throw Error("My alerts holds eight entries.");
    const next = [entry, ...values];
    return { entry, oldest: next[limit], values: next.slice(0, limit) };
  }

  function validLists(data) {
    return Object.entries(lists).every(([key, { limit, width }]) => {
      const rows = data?.[key];
      return Array.isArray(rows) && rows.length <= limit && new Set(rows).size === rows.length &&
        rows.every(value => typeof value === "string" && value.trim() && [...value].length <= width);
    });
  }

  function validPreferences(data) {
    const { prefs, kinds } = data || {};
    if (!prefs || !Array.isArray(kinds) || !kinds.length ||
        !kinds.every(row => row && typeof row.key === "string" && row.key &&
          typeof row.label === "string" && row.label && typeof row.default === "boolean")) return false;
    const keys = new Set(kinds.map(row => row.key));
    return keys.size === kinds.length && typeof prefs.enabled === "boolean" && typeof prefs.tones === "boolean" &&
      Object.hasOwn(placements, prefs.placement) && Object.hasOwn(volumes, prefs.volume) &&
      Object.hasOwn(grades, prefs.recon_display_min) && Object.hasOwn(grades, prefs.recon_alert_min) &&
      [prefs.categories, prefs.mute].every(rows => Array.isArray(rows) && rows.every(key => keys.has(key))) &&
      !!prefs.sounds && typeof prefs.sounds === "object" && !Array.isArray(prefs.sounds) &&
      Object.entries(prefs.sounds).every(([key, tone]) => keys.has(key) && typeof tone === "string");
  }

  function mount(host, context) {
    let view = render(host, context);
    return {
      get ready() { return view?.ready; },
      updateQuiet(hours) { view?.updateQuiet(hours); },
      update(next) {
        if (!view || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return false;
        view.destroy();
        context = { ...context, ...next };
        view = render(host, context);
        return true;
      },
      destroy() {
        view?.destroy();
        view = null;
      }
    };
  }

  function render(host, context) {
    const { registry, documentId, revision, stopAll } = context;
    const current = { ...context, context: "document" };
    const doc = host.ownerDocument;
    const life = new AbortController();
    const { signal } = life;
    const banner = context.banner || globalThis.CCAlertBanner;
    let dialog, busy = false, dirty = false, stops = 0;
    let prefs, kinds, personal, clips, quiet, fields, rows;
    const panels = {};

    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.className = className;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "notifications");
    if (!host.closest("[data-workspace]")) {
      page.dataset.workspace = "";
      page.dataset.theme = doc.body.dataset.theme || "dark";
      page.dataset.density = doc.body.dataset.density || "default";
    }
    page.setAttribute("aria-label", "Notifications");
    const bar = add(page, "div", "", "notice-line notice-bar");
    add(bar, "h2", "Preferences");
    const status = add(bar, "p", "", "ws-status");
    status.setAttribute("role", "status");
    const body = add(page, "fieldset");

    function report(text, warning = false) {
      status.textContent = text;
      status.className = "ws-status " + (warning ? "ws-warning" : "ws-secondary");
    }

    function reason(key) {
      return registry.reason("notifications." + key, current);
    }

    function resolve(key, request = {}) {
      const id = "notifications." + key;
      const command = registry.resolve({ id, request, documentId, revision,
        registryRevision: registry.revision }, current);
      if (command.handler !== id || command.page !== "notifications") throw Error("Command unavailable.");
      return command;
    }

    function button(parent, label, action) {
      const control = add(parent, "button", label);
      control.type = "button";
      control.onclick = () => {
        if (signal.aborted) return;
        try { action(); } catch (error) { report(error.message, true); }
      };
      return control;
    }

    function command(parent, key, action, unavailable) {
      const id = "notifications." + key;
      const item = registry.commands.find(item => item.id === id);
      const control = button(parent, item?.menuPath.at(-1) || "Unavailable", () => {
        if (!busy && !dialog && !reason(key)) action();
      });
      control.dataset.command = id;
      const why = reason(key) || unavailable || (item?.confirmation === "required" &&
        (!context.csrf || !stopAll || context.readOnly) && "Open a writable operator session.");
      if (why) {
        control.disabled = true;
        control.title = why;
        control.setAttribute("aria-description", why);
      }
      return control;
    }

    function cancel() {
      if (!dialog) return;
      dialog.close();
      dialog.remove();
      dialog = null;
    }
    doc.addEventListener("cancelConfirmation", () => { stops += 1; cancel(); }, { signal });

    async function api(path, method = "GET", data) {
      signal.throwIfAborted();
      const init = { method, signal, credentials: "same-origin", cache: "no-store", redirect: "error" };
      if (method !== "GET") {
        const wav = path.startsWith("sounds?");
        init.headers = { "X-CSRF-Token": context.csrf, "Content-Type": wav ? "audio/wav" : "application/json" };
        init.body = wav ? data : JSON.stringify(data);
      }
      const response = await context.fetch("/api/alerts/" + path, init);
      if ([401, 403].includes(response.status)) throw Error("Access denied.");
      const result = await response.json();
      signal.throwIfAborted();
      if (!response.ok) {
        const error = Error(result?.error || "Alerts unavailable.");
        error.rejected = response.status < 500;
        throw error;
      }
      return result;
    }

    async function run(action, loading = false) {
      busy = true;
      let opener = doc.activeElement;
      body.disabled = reload.disabled = true;
      report(loading ? "Loading preferences…" : "Saving…");
      try {
        const target = await action();
        if (target) opener = target;
      } catch (error) {
        if (signal.aborted) return;
        if (error.message === "Access denied.") {
          dirty = false;
          body.replaceChildren();
          report("Access denied. Check your session and reload preferences.", true);
        } else if (error.rejected && !loading) report(error.message, true);
        else {
          report((loading ? "Preferences unavailable." : "Save status unknown.") + " Reload preferences to check.", true);
          body.inert = true;
        }
      } finally {
        busy = false;
        body.disabled = reload.disabled = false;
        if (!signal.aborted && doc.activeElement === doc.body && opener !== doc.body) {
          (opener?.isConnected && !body.inert ? opener : reload).focus();
        }
      }
    }

    function review(key, request, title, description, apply) {
      const item = resolve(key, request);
      if (item.confirmation !== "required" || !context.csrf || !stopAll || context.readOnly) return;
      const box = dialog = add(page, "dialog");
      box.setAttribute("aria-label", title);
      box.oncancel = event => { event.preventDefault(); cancel(); };
      const heading = add(box, "div", "", "notice-line");
      add(heading, "h2", title);
      button(heading, "STOP ALL", () => { cancel(); stopAll(); }).className = "emergency";
      add(box, "p", description);
      add(box, "small", "Revision " + revision + " · " + item.dangerClass.join(", "), "ws-secondary ws-status");
      const actions = add(box, "div", "", "notice-line");
      const back = button(actions, "Cancel", cancel);
      back.autofocus = true;
      button(actions, item.menuPath.at(-1), () => {
        if (box !== dialog) return;
        cancel();
        resolve(key, request);
        run(apply);
      });
      box.showModal();
      back.focus();
    }

    function group(parent, title) {
      const section = add(parent, "section");
      add(section, "h3", title);
      return add(section, "div", "", "notice-fields");
    }

    function field(parent, label, value, choices) {
      const line = add(parent, "label", label);
      const node = add(line, choices ? "select" : "input");
      if (choices) {
        node.setAttribute("aria-label", label);
        for (const [key, text] of Object.entries(choices)) add(node, "option", text).value = key;
        node.value = value;
      } else {
        node.type = "checkbox";
        node.checked = value;
        line.prepend(node);
      }
      return node;
    }

    function drawQuiet() {
      const panel = panels.quiet;
      panel.replaceChildren();
      if (!quiet || typeof quiet.quiet !== "boolean") {
        add(panel, "span", "Quiet state unknown. Reload preferences to check.", "ws-warning");
        return;
      }
      if (quiet.quiet_hours_until) {
        add(panel, "span", "Quiet hours on until " + quiet.quiet_hours_until, "ws-warning");
        if (!quiet.temporary_quiet) return;
      }
      const muted = quiet.temporary_quiet ?? quiet.quiet;
      const minutes = Math.ceil(quiet.quiet_seconds / 60);
      const left = muted && minutes > 0 ? " · " + minutes + " min left at last check" : "";
      add(panel, "span", (muted ? "Quiet on" : "Quiet off") + left, muted ? "ws-warning" : "");
      const key = muted ? "resume" : "quiet";
      command(panel, key, () => {
        const request = { quiet: !muted };
        review(key, request, muted ? "Resume notifications?" : "Quiet notifications for 10 minutes?",
          "Current faults stay visible in Alerts.", async () => {
            quiet = await api("quiet", "POST", request);
            drawQuiet();
            banner?.refresh?.();
            const changed = (quiet?.temporary_quiet ?? quiet?.quiet) === !muted;
            report(changed ? "Quiet setting updated." : "Quiet state unknown. Reload to check.", !changed);
            return panel.querySelector("button");
          });
      });
    }

    function preview(parent, choice, label) {
      const control = command(parent, "preview", async () => {
        const tone = choice();
        const volume = fields.volume.value;
        try {
          resolve("preview", { tone, volume });
          if (quiet?.quiet_hours_until) return report("Wait until quiet hours end before previewing.", true);
          if (quiet?.quiet) return report("Resume notifications before previewing.", true);
          if (tone === "silent" || !fields.tones.checked || volume === "off") {
            return report("Choose an audible tone and turn on Sounds and Volume.", true);
          }
          await banner.preview(tone, volume);
          if (!signal.aborted) report("Preview · " + label);
        } catch (error) {
          if (!signal.aborted) report(error.message || "Sound unavailable.", true);
        }
      }, !banner?.preview && "Sound preview unavailable in this host.");
      control.setAttribute("aria-label", "Preview " + label);
    }

    function toneOptions(row, selected) {
      const { tone, fallback } = row;
      tone.replaceChildren();
      add(tone, "option", "Default · " + fallback).value = "";
      for (const name of tones) add(tone, "option", name).value = name;
      for (const clip of clips) add(tone, "option", "My sound · " + clip.name).value = "my:" + clip.name;
      add(tone, "option", "Silent").value = "silent";
      tone.value = selected;
      if (tone.selectedIndex < 0) {
        add(tone, "option", "Unavailable · " + selected).value = selected;
        tone.value = selected;
      }
    }

    function drawPreferences(parent) {
      const settings = group(parent, "Notifications");
      const line = add(settings, "div", "", "notice-line");
      const gradesLine = add(settings, "div", "", "notice-line");
      add(gradesLine, "span", "Recon minimum grade", "ws-secondary");
      fields = {
        enabled: field(line, "Drive alerts", prefs.enabled),
        placement: field(line, "Placement", prefs.placement, placements),
        tones: field(line, "Sounds", prefs.tones),
        volume: field(line, "Volume", prefs.volume, volumes),
        recon_display_min: field(gradesLine, "Display", prefs.recon_display_min, grades),
        recon_alert_min: field(gradesLine, "Alert", prefs.recon_alert_min, grades)
      };
      const actions = add(settings, "div", "", "notice-line");
      command(actions, "save", () => run(save, true));
      const state = add(actions, "span", "Changes apply on the next drive or Recon session.", "ws-secondary ws-status");
      const categories = group(parent, "Categories");
      const header = add(categories, "div", "", "notice-category notice-labels ws-secondary");
      for (const title of ["Notify", "Sound"]) add(header, "span", title);
      rows = kinds.map(({ key, label, default: active }) => {
        const line = add(categories, "div", "", "notice-category");
        const selected = field(line, label, prefs.categories.length ? prefs.categories.includes(key) : active);
        const tone = add(line, "select");
        tone.setAttribute("aria-label", "Sound for " + label);
        const muted = field(line, "Mute", prefs.mute.includes(key));
        muted.setAttribute("aria-label", "Mute " + label);
        const fallback = defaults.get(key) || "blip";
        const row = { key, label, selected, tone, muted, fallback };
        toneOptions(row, prefs.sounds[key] || "");
        preview(line, () => tone.value || fallback, label);
        return row;
      });
      parent.onchange = () => {
        dirty = true;
        state.textContent = "Unsaved preferences";
        state.className = "ws-warning ws-status";
      };
      panels.saved = state;
    }

    async function save() {
      const before = stops;
      // STOP ALL can arrive during either read, when there is no dialog to close.
      const stopped = () => {
        if (before === stops) return false;
        report("Cancelled. Nothing was saved. Save again to review.", true);
        return true;
      };
      const latest = await api("prefs");
      if (stopped()) return;
      if (!validPreferences(latest)) throw Error();
      const saved = latest.prefs;
      const scalar = {};
      for (const [name, control] of Object.entries(fields)) {
        const value = control.type === "checkbox" ? control.checked : control.value;
        scalar[name] = value === prefs[name] ? saved[name] : value;
      }
      const categories = [], mute = [], sounds = {...saved.sounds};
      const selected = (list, row) => list.length ? list.includes(row.key) : row.default;
      for (const [index, row] of rows.entries()) {
        const {key} = row;
        const wasSelected = selected(prefs.categories, kinds[index]);
        const active = row.selected.checked === wasSelected ?
          selected(saved.categories, kinds[index]) : row.selected.checked;
        if (active) categories.push(key);
        const muted = row.muted.checked === prefs.mute.includes(key) ?
          saved.mute.includes(key) : row.muted.checked;
        if (muted) mute.push(key);
        if (row.tone.value !== (prefs.sounds[key] || "")) {
          if (row.tone.value) sounds[key] = row.tone.value;
          else delete sounds[key];
        }
      }
      if (scalar.enabled && !categories.length) return report("Choose a category or turn off drive alerts.", true);
      const request = { ...scalar, categories: JSON.stringify(categories), mute: JSON.stringify(mute),
        sounds: JSON.stringify(sounds) };
      const summary = [
        "Drive alerts " + (scalar.enabled ? "on" : "off") + " · " + placements[scalar.placement],
        "Sounds " + (scalar.tones ? "on" : "off") + " · Volume " + volumes[scalar.volume],
        "Display " + scalar.recon_display_min + " · Alert " + scalar.recon_alert_min,
        ...rows.map(row => row.label + " · " + (categories.includes(row.key) ? "Notify" : "Off") +
          " · " + (sounds[row.key] || "Default") + (mute.includes(row.key) ? " · Muted" : ""))
      ];
      review("save", request, "Save preferences?", summary.join("\n"), async () => {
        const current = await api("prefs");
        if (stopped()) return;
        if (JSON.stringify(current.prefs) !== JSON.stringify(saved)) {
          return report("Preferences changed during review. Save again to review the latest choices.", true);
        }
        const data = await api("prefs", "POST", { ...scalar, categories, mute, sounds });
        if (data?.ok !== true) throw Error();
        await load();
        panels.saved.textContent = "Saved. Detection changes apply on the next drive or Recon session.";
        panels.saved.className = "ws-valid ws-status";
        banner?.refresh?.();
        report("Preferences saved.");
      });
    }

    function drawList(key) {
      const { title, limit, width, label } = lists[key];
      const entries = personal[key];
      const root = panels[key];
      root.replaceChildren();
      const panel = group(root, title + " · " + entries.length + "/" + limit);
      if (personal.unreadable?.includes(key)) {
        add(panel, "p", title + " could not be read. The next list edit will replace its saved entries.", "ws-warning");
      }
      add(panel, "p", key === "watch" ? "Match a name prefix, use * or ?, or enter an address." :
        "Skip future notices. Saved alerts and WiGLE exclusions stay unchanged.", "ws-secondary");
      const line = add(panel, "div", "", "notice-line");
      const input = add(line, "input");
      input.placeholder = label;
      input.setAttribute("aria-label", label);
      input.maxLength = width;
      const replace = key === "skip" && entries.length === limit;

      async function write(next) {
        const latest = await api("lists");
        if (!validLists(latest) || JSON.stringify(latest[key]) !== JSON.stringify(entries)) {
          report(title + " changed. Reload preferences before editing.", true);
          return;
        }
        const saved = await api("lists", "POST", { [key]: next });
        if (!validLists(saved) || JSON.stringify(saved[key]) !== JSON.stringify(next)) throw Error();
        const reset = personal.unreadable || [];
        personal = saved;
        drawList(key);
        for (const other of reset) {
          if (key !== other) drawList(other);
        }
        report(title + " saved.");
        return panels[key].querySelector("input");
      }

      const submit = command(line, replace ? "replace" : "add", () => {
        const { entry, oldest, values } = addEntry(key, entries, input.value);
        if (replace) {
          review("replace", { list: key, entry, oldest }, "Replace the oldest silenced entry?",
            "Replace “" + oldest + "” with “" + entry + "”.", () => write(values));
        } else {
          review("add", { list: key, entry }, "Add to " + title + "?", entry, () => write(values));
        }
      });
      input.onkeydown = event => {
        if (event.key === "Enter" && !event.isComposing && !event.repeat) {
          event.preventDefault();
          submit.click();
        }
      };
      for (const entry of entries) {
        const row = add(panel, "div", "", "notice-line notice-entry");
        add(row, "bdi", entry);
        if (key === "watch") {
          const address = /^[a-f0-9]{2}([:-][a-f0-9]{2}){5}$/i.test(entry);
          add(row, "span", address ? "Address" : /[*?]/.test(entry) ? "Pattern" : "Name", "ws-secondary ws-status");
        }
        const remove = command(row, "remove", () => review("remove", { list: key, entry },
          "Remove this entry from the list?", title + " · " + entry, () => write(entries.filter(v => v !== entry))));
        remove.setAttribute("aria-keyshortcuts", "D");
        remove.setAttribute("aria-label", "Remove " + entry + " from " + title + " · ERASES");
      }
    }

    async function readSounds() {
      const { rows } = await api("sounds");
      if (!Array.isArray(rows) || !rows.every(clip => typeof clip?.name === "string" &&
          clip.name && Array.isArray(clip.used_by))) throw Error();
      return rows;
    }

    async function refreshSounds(removed) {
      clips = await readSounds();
      for (const row of rows) {
        toneOptions(row, removed && row.tone.value === "my:" + removed ? "" : row.tone.value);
      }
      drawSounds();
    }

    function drawSounds() {
      panels.sounds.replaceChildren();
      const panel = group(panels.sounds, "My sounds · " + clips.length + "/20");
      add(panel, "p", "Uncompressed WAV up to 2 MiB. The first six seconds play in mono.", "ws-secondary");
      const line = add(panel, "div", "", "notice-line");
      const input = add(line, "input");
      input.type = "file";
      input.accept = ".wav,audio/wav";
      input.setAttribute("aria-label", "WAV clip");
      command(line, "upload", () => {
        const file = input.files[0];
        if (!file || !/\.wav$/i.test(file.name) || !file.size || file.size > 2097152) {
          return report("Choose a WAV up to 2 MiB.", true);
        }
        const name = file.name.slice(0, -4);
        review("upload", { name, bytes: file.size }, "Add sound?", file.name + " · " + file.size + " bytes",
          async () => {
            const saved = await api("sounds?name=" + encodeURIComponent(name), "POST", file);
            if (saved?.name !== name) throw Error();
            await refreshSounds();
            banner?.refresh?.();
            report("Sound added.");
            return panels.sounds.querySelector("input");
          });
      });
      for (const { name, used_by } of clips) {
        const row = add(panel, "div", "", "notice-line notice-entry");
        const text = add(row, "div");
        add(text, "bdi", name);
        const labels = used_by.map(key => kinds.find(kind => kind.key === key)?.label || key);
        const usage = labels.length ? "Used by " + labels.join(", ") : "Unused";
        add(text, "p", usage, "ws-secondary ws-status");
        preview(row, () => "my:" + name, name);
        const remove = command(row, "removeSound", () => review("removeSound", { name },
          "Remove this clip and restore its assignments to defaults?", name + " · " + usage, async () => {
            const latest = (await readSounds()).find(clip => clip.name === name);
            if (!latest || JSON.stringify(latest.used_by) !== JSON.stringify(used_by)) {
              return report("Sound assignments changed. Reload preferences before removing this clip.", true);
            }
            const saved = await api("sounds/" + encodeURIComponent(name), "DELETE", {});
            if (saved?.ok !== true) throw Error();
            await refreshSounds(name);
            banner?.refresh?.();
            report("Sound removed. Its assignments now use defaults.");
            return panels.sounds.querySelector("input");
          }));
        remove.setAttribute("aria-label", "Remove sound " + name + " · ERASES");
      }
    }

    async function load() {
      resolve("load");
      const [data, entries, sounds, state] = await Promise.all([
        api("prefs"), api("lists"), readSounds(), api("state").catch(error => {
          if (error.message === "Access denied.") throw error;
          return null;
        })
      ]);
      if (signal.aborted) return;
      if (!validPreferences(data) || !validLists(entries)) throw Error();
      ({ prefs, kinds } = data);
      personal = entries;
      clips = sounds;
      quiet = state?.available ? state : null;
      dirty = false;
      body.inert = false;
      body.replaceChildren();
      const left = add(body, "div", "", "notice-column");
      const right = add(body, "div", "", "notice-column");
      drawPreferences(left);
      panels.quiet = add(group(right, "Quiet mode"), "div", "", "notice-line");
      drawQuiet();
      for (const key of Object.keys(lists)) {
        panels[key] = add(right, "div");
        drawList(key);
      }
      panels.sounds = add(right, "div");
      drawSounds();
      add(right, "p", "A focuses My alerts. Enter adds an entry. D reviews removal on a focused Remove button.",
        "ws-secondary ws-status");
      report("Preferences loaded.");
    }

    const unavailable = reason("load") || (!context.fetch && "Alerts unavailable in this host.");
    const reload = command(bar, "load", () => {
      if (dirty && !body.inert) return report("Save your preference changes before reloading.", true);
      run(load, true);
    }, unavailable);
    page.onkeydown = event => {
      if (dialog || busy || body.inert || !body.firstChild || event.defaultPrevented || event.repeat ||
          event.isComposing || event.ctrlKey || event.metaKey || event.altKey ||
          event.target.closest("input, textarea, select, [contenteditable], [role=textbox]")) return;
      const key = event.key.toLowerCase();
      if (key === "a" && !reason("focus")) {
        resolve("focus");
        panels.watch.querySelector("input").focus();
      } else if (key === "d" && event.target.dataset.command === "notifications.remove") {
        event.target.click();
      } else return;
      event.preventDefault();
    };

    if (unavailable) report(unavailable, true);
    return {
      ready: unavailable ? Promise.resolve() : run(load, true),
      updateQuiet({active, nextChangeLocal}) {
        if (!quiet) return;
        quiet.quiet_hours_until = active ? nextChangeLocal : null;
        drawQuiet();
      },
      destroy() {
        life.abort();
        cancel();
        page.remove();
      }
    };
  }

  return Object.freeze({ version: 1, createRegistry, mount, addEntry, validPreferences, validLists });
});
