(function (root) {
  "use strict";

  // Draws a panel from its description and sends its commands. A page writes nothing for a
  // described panel unless it wants another arrangement (arrange) or a drawing the kit does
  // not have (view). This file sends only through context.send, keeps no ticket, reads no
  // other panel's state and never turns text from the server into markup.

  // Every described poll on a page together, so a page of many panels cannot flood the app.
  const POLLS_PER_10S = 30;
  const MIN_AGAIN_S = 1;
  const EDIT_DELAY_MS = 300;
  const GRADES = {"": "plain", "lab-only": "lab only", "illegal-tx": "illegal TX"};
  const SUFFIX_GRADES = {Lab: "lab-only", Illegal: "illegal-tx"};
  const NO_FILE = "Choosing a file is not available here yet.";
  const CHANGED = "Done. This panel has changed since, so the result is not shown.";

  const views = new Map();
  const specs = new Map();
  const mounted = new Map();
  const owners = new Map();
  const polls = new Set();

  /** A drawing the kit does not have. `mount(host, api)` gives `{update(value, meta)}`, and `destroy()` if it holds anything. */
  function view(name, mount) {
    if (typeof name !== "string" || !name || views.has(name) || typeof mount !== "function") {
      throw new TypeError("Invalid or duplicate view: " + name);
    }
    views.set(name, mount);
  }

  /** Another arrangement for one panel. Checked against the description when the panel mounts. */
  function arrange(page, panel, spec) {
    const key = page + "/" + panel;
    if (specs.has(key)) throw new TypeError("Duplicate arrangement: " + key);
    if (!spec || !Array.isArray(spec.parts)) throw new TypeError("An arrangement lists its parts.");
    specs.set(key, Object.freeze({
      parts: Object.freeze([...spec.parts]),
      verifySelection: spec.verifySelection,
      folders: Object.freeze([...(spec.folders || [])]),
      checks: Object.freeze({...spec.checks}),
      steps: Object.freeze((spec.steps || []).map(step =>
        Object.freeze(Array.isArray(step) ? [...step] : [step]))),
      draft: spec.draft,
      replaces: spec.replaces,
      stopOnLeave: spec.stopOnLeave,
      localFile: spec.localFile,
      privateResults: !!spec.privateResults,
      says: Object.freeze({...spec.says}),
      unknown: Object.freeze({...spec.unknown})
    }));
  }

  /**
   * Pure. Where each field of one request comes from, in this order:
   *   fixed    the offer settles it
   *   edit     the person typed or chose it in this panel
   *   carried  the last select or follow offer taken for this command settles it
   *   default  the field may be null and nothing above gave it
   *   open     nothing gives it, so the control is disabled and says which field
   * A source lower in the order that also had a value is named in `shadowed`.
   */
  function resolve(command, offer, edits, carried, problems = {}) {
    const request = {};
    const sources = {};
    const open = [];
    for (const field of command.request) {
      const name = field.name;
      const had = [];
      const from = (source, value, why) => {
        if (name in sources) had.push(source);
        else {
          request[name] = value;
          sources[name] = {from: source, why};
        }
      };
      if (offer && Object.prototype.hasOwnProperty.call(offer.fixed, name)) from("fixed", offer.fixed[name], offer.path);
      if (Object.prototype.hasOwnProperty.call(problems, name) && problems[name]) {
        if (!(name in sources)) open.push(name);
        from("open", undefined, problems[name]);
      } else if (Object.prototype.hasOwnProperty.call(edits, name)) {
        if (field.type === "sift") from("table", edits[name], "table");
        else from("edit", edits[name], "field " + name);
      }
      if (carried && Object.prototype.hasOwnProperty.call(carried.fixed, name)) {
        from("carried", carried.fixed[name], carried.path + " at display revision " + carried.revision);
      }
      if (!(name in sources) && field.type === "secret" && field.low === 0) from("default", "", "may be empty");
      if (!(name in sources) && field.nullable) from("default", null, "may be empty");
      if (!(name in sources)) {
        sources[name] = {from: "open", why: field.missing};
        open.push(name);
      }
      if (had.length) sources[name].shadowed = had;
    }
    return {request: open.length ? null : request, sources, open};
  }

  // The command a path starts with, and the names after it. Command ids hold dots themselves,
  // so the longest id that prefixes the path wins.
  function split(path, commands) {
    if (typeof path !== "string") return null;
    let found = null;
    for (const command of commands) {
      if ((path === command.id || path.startsWith(command.id + ".")) &&
          (!found || command.id.length > found.id.length)) found = command;
    }
    if (!found) return null;
    return {command: found, names: path === found.id ? [] : path.slice(found.id.length + 1).split(".")};
  }

  // The type a path of names reaches inside a result type, walking into list elements.
  function typeAt(type, names) {
    let at = type;
    for (const name of names) {
      while (at && ["list", "paged"].includes(at.type)) at = at.of;
      if (at?.type !== "record") return null;
      at = at.fields.find(field => field.name === name)?.of;
    }
    return at || null;
  }

  const element = type => ["list", "paged"].includes(type?.type) ? type.of : null;
  const rows = type => element(type)?.type === "record";

  const needsRow = command => command.request.some(field => field.hidden && !field.nullable);

  function present(spec, panel) {
    const commands = [...panel.commands, ...(panel.absent || []).map(id => ({id}))];
    const allowed = part => {
      const path = part?.press || part?.field || part?.choose || part?.offer || part?.omit ||
        part?.result || part?.table || part?.facts || part?.notes || part?.of;
      return !panel.absent?.includes(split(path, commands)?.command.id);
    };
    return (spec?.parts || []).filter(allowed).flatMap(part => {
      if (!Array.isArray(part?.row)) return [part];
      const row = part.row.filter(allowed);
      if (!row.length || (part.row.some(item => item?.press) && !row.some(item => item?.press || item?.offer))) return [];
      return [{row}];
    });
  }

  /**
   * Pure. The parts of an arrangement the description of `panel` does not have, each named.
   * Empty when every part can be placed.
   */
  function check(spec, panel, lane = () => null) {
    const problems = [];
    const commands = panel.commands;
    const result = path => {
      const found = split(path, commands);
      return found && typeAt(found.command.result, found.names);
    };
    for (const part of present(spec, panel)) {
      const name = JSON.stringify(part, (key, value) => typeof value === "function" ? "text" : value);
      const bad = () => problems.push(name);
      if (!part || typeof part !== "object") bad();
      else if ("omit" in part) {
        const command = commands.find(item => item.id === part.omit);
        if (!command || (!needsRow(command) && lane(part.omit) === "stop")) bad();
      } else if ("row" in part) {
        if (!Array.isArray(part.row)) bad();
        else for (const item of part.row) {
          if (!item || typeof item !== "object") bad();
          else if ("press" in item) { if (!commands.some(command => command.id === item.press)) bad(); }
          else if ("offer" in item) {
            const found = split(item.offer, commands);
            const parent = found && typeAt(found.command.result, found.names.slice(0, -1));
            const type = result(item.offer);
            if (type?.type !== "offer" || (item.of === "current" && !rows(parent))) bad();
          } else if ("choose" in item) {
            const type = result(item.choose);
            if (!rows(type) || typeAt(element(type), [item.by])?.type !== "offer") bad();
          } else if ("field" in item) {
            const found = split(item.field, commands);
            if (!found || found.names.length !== 1 ||
                !found.command.request.some(field => field.name === found.names[0])) bad();
          } else bad();
        }
      } else if ("table" in part) { if (!rows(result(part.table))) bad(); }
      else if ("facts" in part) { if (result(part.facts)?.type !== "record") bad(); }
      else if ("notes" in part) {
        const type = result(part.notes);
        if (type?.type !== "list" || type.of?.type !== "string") bad();
      } else if ("result" in part) { if (!commands.some(command => command.id === part.result)) bad(); }
      else if ("view" in part) { if (typeof part.view !== "string" || !result(part.of)) bad(); }
      else if ("text" in part) { if (typeof part.text !== "function") bad(); }
      else bad();
    }
    return problems;
  }

  function spelling(type, value, fallback = value) {
    return type.words && Object.prototype.hasOwnProperty.call(type.words, value) ? type.words[value] : fallback;
  }

  function choiceText(type, value) {
    const label = String(value).replace(/([a-z])([A-Z])/g, "$1 $2")
      .replace(/[_.]+|-(?![a-z0-9])|(?<![a-z0-9])-/gi, " ");
    return spelling(type, value, value === "" ? "plain" : label.charAt(0).toUpperCase() + label.slice(1));
  }

  function words(name) {
    const text = String(name).replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_.-]+/g, " ");
    return text.charAt(0).toUpperCase() + text.slice(1);
  }

  // A page's polls share one budget: every interval stretches by the same factor once the
  // polls together would ask more often than POLLS_PER_10S allows.
  function stretch() {
    let rate = 0;
    for (const poll of polls) rate += 10 / poll.seconds;
    return Math.max(1, rate / POLLS_PER_10S);
  }

  /**
   * What the loader calls in place of a registered extension. Gives `mount(root, context)`
   * with the lifecycle every extension has: `{update(snapshot), unmount()}`.
   */
  function mounter(description, slug, name) {
    return (host, context) => mountDescribed(host, context, description, slug, name);
  }

  function mountDescribed(host, context, description, slug, name) {
    const key = slug + "/" + name;
    const doc = host.ownerDocument;
    const win = doc.defaultView;
    let desc = description.panels.find(panel => panel.name === name);
    if (!desc) throw new TypeError("No description for panel " + key);
    if (mounted.has(key)) throw new TypeError("Panel already mounted: " + key);
    let revision = context.revision;
    let closed = false;
    const listeners = new AbortController();
    const families = new Map();
    const commands = new Map();
    const waiting = new Map(), presses = new Map(), tables = new WeakMap();
    let lastPointer, activating, stoppedAt = 0, settling = false;

    function pressing() {
      if (settling) return true;
      for (const press of presses.values()) if (press.timer != null) return true;
      return false;
    }

    function flush() {
      if (pressing() || !waiting.size) return;
      const batch = {refresh: false};
      for (const args of waiting.values()) took(...args, batch);
      waiting.clear();
      if (batch.refresh) refreshReads();
    }

    // The sequence also distinguishes a STOP ALL between the two clicks that open a row.
    function cancelConfirmation() {
      stoppedAt = tick();
      if (leave) retireResults(leave);
      for (const family of families.values()) {
        for (const made of family.inputs.values()) made.stopRead?.();
      }
    }

    function warn(place, words) {
      place.className = "ws-warning";
      place.textContent = words;
    }

    function checkPress(press, button = press.button) {
      const cancelled = press.at < stoppedAt && !press.stop;
      if (cancelled || press.button !== button || press.command !== button.dataset.command) {
        const words = cancelled ? "Not sent. Cancelled." : "This control changed. Nothing was sent. Press again.";
        if (press.table) press.table.warn(words);
        else {
          const command = declaredNow(press.command) || declaredNow(button.dataset.command);
          if (command) {
            press.warning = {place: familyOf(command).outcome, words};
            warn(press.warning.place, words);
          }
        }
        return false;
      }
      return !press.table || press.table.matches(press);
    }

    function snapshot(target) {
      const table = tables.get(target.closest?.(".cc-table"));
      const owner = table && target.closest("tr[data-path], .ct-runs .ws-run");
      const button = target.closest?.("button[data-command]") || owner?.querySelector("[data-open-row]");
      if (!button || button.disabled) return {target};
      const command = button.dataset.command;
      const press = {button, target, command, stop: lane(command) === "stop", at: tick()};
      if (owner) {
        const row = owner.entry?.row || owner.row;
        Object.assign(press, {table, owner, run: owner.run, id: row.id, identity: table.identity(row)});
      }
      return press;
    }

    function remember(event) {
      const {key, target} = event;
      if (key !== "Enter" && key !== " ") return;
      const press = snapshot(target);
      if (!press.button || (target !== press.button && !(target === press.owner && key === "Enter"))) return;
      event.preventDefault();
      event.stopPropagation();
      if (event.repeat) return;
      press.table?.activity();
      presses.set(key, press);
      checkPress(press);
    }

    function activatePress(press) {
      if (!checkPress(press)) return;
      activating = press;
      try { press.button.click(); }
      finally { activating = null; }
    }

    function keyUp(event) {
      const press = presses.get(event.key);
      if (!press) return;
      presses.delete(event.key);
      event.preventDefault();
      if (event.target === press.target) activatePress(press);
    }

    function endPress(press) {
      win.clearTimeout(press.timer);
      presses.delete(press.pointerId);
      // Include sends whose promises already resolved before the lift or click.
      settling = true;
      win.queueMicrotask(() => {
        settling = false;
        if (closed) return;
        flush();
        // An older reply in the same family may have replaced the cancellation.
        if (press.warning) warn(press.warning.place, press.warning.words);
      });
    }

    function discardLifted(event) {
      for (const press of presses.values()) {
        if (press.lifted || press.pointerId === event.pointerId) endPress(press);
      }
    }

    function press(event) {
      lastPointer = event.pointerId;
      const held = snapshot(event.target);
      held.pointerId = lastPointer;
      presses.set(lastPointer, held);
      if (held.button) checkPress(held);
      // A long hold can let the display catch up without forgetting the original job.
      held.timer = win.setTimeout(() => {
        held.timer = null;
        flush();
      }, 2000);
    }

    function release(event) {
      const press = presses.get(event.pointerId);
      if (!press) return;
      if (event.type === "pointercancel" || !event.composedPath().includes(host)) return endPress(press);
      // Touch clicks can arrive in a later task. Only abandon a lift that never gets a click.
      win.clearTimeout(press.timer);
      press.lifted = true;
      press.timer = win.setTimeout(() => endPress(press), 1000);
    }

    function pointerPress(event) {
      if (!event.detail) return;
      if (event.pointerId != null) return presses.get(event.pointerId);
      const press = presses.get(lastPointer);
      // A click with no ID on a different command must not consume a held press.
      const button = event.target.closest?.("button[data-command]");
      if (!button || button === press?.button || button.dataset.command === press?.command) return press;
    }

    function clicked(event) {
      const press = pointerPress(event);
      if (press) endPress(press);
    }

    function allowClick(event, button) {
      // Voice and switch activation may produce a click with no preceding down event.
      const press = activating || pointerPress(event) || snapshot(button);
      if (!checkPress(press, button)) return false;
      press.table?.clear(press);
      return true;
    }

    const ends = ["pointerup", "pointercancel"];
    win.addEventListener("pointerdown", discardLifted, {capture: true});
    host.addEventListener("pointerdown", press, {capture: true});
    host.addEventListener("click", clicked);
    host.addEventListener("keydown", remember, {capture: true});
    win.addEventListener("keyup", keyUp, {capture: true});
    doc.addEventListener("cancelConfirmation", cancelConfirmation);
    for (const event of ends) win.addEventListener(event, release, {capture: true});
    // Orders edits and sends. Two of them can share a millisecond, so no clock is read.
    let ticks = 0;
    const tick = () => ++ticks;
    // The tick of each family's last edit. It outlives the family, which a new description
    // replaces while a send may still be on its way.
    const edited = new Map();
    let unhear = () => {};
    let unwatch = () => {};
    let lastSent = null;
    let raw;

    function add(parent, tag, text, className) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      if (className) node.className = className;
      parent?.append(node);
      return node;
    }

    function item(id) {
      return context.registry?.commands?.find(entry => entry.id === id) || null;
    }

    function lane(id) {
      const found = item(id);
      return found ? root.CCTickets.laneOf(found) : null;
    }

    function boards() {
      return (context.live?.state?.().boards || []).filter(board => board.connected !== false);
    }

    function masked(field, value) {
      if (field.hidden && field.type === "key" && specs.get(key)?.privateResults) return "[withheld]";
      return ["secret", "line"].includes(field.type) && typeof value === "string"
        ? "[" + value.length + " characters]" : value;
    }

    function maskRequest(command, request) {
      if (!request) return request;
      const shown = {};
      for (const field of command.request) {
        if (Object.prototype.hasOwnProperty.call(request, field.name)) shown[field.name] = masked(field, request[field.name]);
      }
      return shown;
    }

    // Inputs, by the field's type. Each gives {node, read(), clear(), focus(), boards()}.
    // read() is the edit, or undefined while the field has none. `blocked` says why nothing a
    // person does here can fill the field.
    function input(field, path, family) {
      const made = makeInput(field, path, family);
      if (field.unit) add(made.node, "span", field.unit);
      const node = made.node.dataset.field ? made.node : made.node.querySelector("[data-field]");
      const problem = made.problem || (() => "");
      let message;
      made.problem = () => {
        const why = problem();
        if (node && why) {
          if (!message) {
            message = add(made.node, "span", "", "ws-warning");
            message.id = key + "." + family.id + "." + path + ".problem";
          }
          message.textContent = why;
          node.setAttribute("aria-invalid", "true");
          node.setAttribute("aria-describedby", message.id);
        } else if (message) {
          message.remove();
          message = null;
          node.removeAttribute("aria-invalid");
          node.removeAttribute("aria-describedby");
        }
        return why;
      };
      return made;
    }

    function fileList(field, path, family) {
      const node = add(null, "div", null, "ws-field ws-file");
      const input = add(node, "input");
      input.type = "file";
      input.multiple = true;
      input.hidden = true;
      input.dataset.field = path;
      input.setAttribute("aria-label", field.label);
      const folder = specs.get(key)?.folders.includes(family.id);
      const unsupported = folder && !("webkitdirectory" in input);
      if (folder) input.webkitdirectory = true;
      const choose = add(node, "button", field.label);
      const cancel = add(node, "button", "Cancel");
      const retry = add(node, "button", "Retry failed files");
      const proceed = add(node, "button", "Continue without failed files");
      const limit = Math.min(100, field.high ?? 100);
      const hint = add(node, "span", unsupported ? "Open the folder in Choose files and select the files together."
        : field.totalBytes ? "Up to " + limit + " files, " + field.totalBytes / 1048576 + " MiB combined."
        : "Up to " + limit + " files, " + field.of.high / 1048576 + " MiB each.");
      const progress = add(node, "progress");
      progress.setAttribute("aria-label", "Upload progress");
      const status = add(node, "span");
      status.setAttribute("role", "status");
      const errors = add(node, "ul");
      let files = [], leader, abort, expiry, generation = 0, ready = false, skipped = 0;
      const denied = () => unsupported || !!context.registry?.reason?.(family.id, context);
      const good = () => files.filter(item => item.key);
      function show(message) {
        choose.disabled = denied() || !!abort;
        choose.textContent = files.length ? (folder ? "Replace folder" : "Replace files") : field.label;
        progress.hidden = !abort;
        cancel.hidden = !abort && (!files.length || steps[0]?.length > 1);
        cancel.textContent = abort ? "Cancel" : "Clear selection";
        retry.hidden = ready || !!abort || !files.some(item => item.error);
        proceed.hidden = retry.hidden || !leader;
        hint.hidden = !!files.length;
        errors.hidden = !errors.childElementCount;
        status.textContent = (skipped ? "Subfolders skipped (" + skipped + " files). " : "") + message;
      }
      function discard() {
        family.notice.textContent = "";
        ++generation;
        abort?.();
        win.clearTimeout(expiry);
        leader?.clear();
        leader = abort = null;
        files = [];
        skipped = 0;
        ready = false;
        errors.replaceChildren();
        show("");
      }
      function reset(message) {
        discard();
        show(message);
        edit(family);
      }
      function finish() {
        ready = true;
        show(good().length + " of " + files.length + " files ready.");
        edit(family);
      }
      function upload() {
        const stamp = generation;
        errors.replaceChildren();
        const queue = files.filter(item => !item.key);
        function next() {
          if (stamp !== generation || closed) return;
          const item = queue.shift();
          if (!item) {
            abort = null;
            if (good().length === files.length) return finish();
            show(good().length + " of " + files.length + " files arrived.");
            return;
          }
          const file = item.file;
          function fail(message) {
            item.error = message;
            add(errors, "li", file.name + " — " + message);
            next();
          }
          if (!file.size) return fail("Choose a nonempty file.");
          if (file.size > field.of.high) return fail("Choose a file up to " + field.of.high / 1048576 + " MiB.");
          progress.max = file.size;
          progress.value = 0;
          abort = context.transfer(family.id, path, file, loaded => {
            if (generation === stamp) progress.value = loaded;
          }, (reply, clear) => {
            if (generation !== stamp || closed) return;
            if (reply.error === "Rate limited.") {
              queue.unshift(item);
              const timer = win.setTimeout(next, 2000);
              abort = () => win.clearTimeout(timer);
              show("Rate limited. Waiting to resume.");
              return;
            }
            if (reply.error) return fail(reply.error);
            leader ||= {key: reply.key, clear};
            item.key = reply.key;
            item.error = "";
            next();
          }, leader?.key);
          show("Uploading " + file.name + " (" + file.size + " bytes). " + good().length + " ready.");
        }
        next();
      }
      choose.onclick = () => input.click();
      input.onchange = () => {
        const choice = Array.from(input.files);
        input.value = "";
        if (choose.disabled || !choice.length) return;
        reset("");
        const direct = choice.filter(file => !folder || file.webkitRelativePath.split("/").length === 2);
        skipped = choice.length - direct.length;
        if (!direct.length) return show("No files in this folder.");
        if (direct.length > limit) return show("Choose up to " + limit + " files at a time. Split larger groups into separate recordings.");
        if (field.totalBytes && direct.reduce((sum, file) => sum + file.size, 0) > field.totalBytes) {
          return show("Choose up to " + field.totalBytes / 1048576 + " MiB in total. Split larger groups into separate recordings.");
        }
        files = direct.map(file => ({file}));
        expiry = win.setTimeout(() => reset("The selection expired after ten minutes. Choose the files again."), 600000);
        upload();
      };
      retry.onclick = upload;
      proceed.onclick = finish;
      cancel.onclick = () => { reset(abort ? "Upload cancelled." : "Selection cleared."); choose.focus(); };
      show("");
      return {node, clear() {}, discard, retire: discard, focus: () => choose.focus(),
        read: () => ready ? good().map(item => item.key) : undefined,
        consumed(values) {
          if (good().some(item => Object.values(values).includes(item.key))) reset("");
        },
        fill() {
          if (denied() && files.length) reset("");
          choose.disabled = denied() || !!abort;
        }};
    }

    function fileInput(field, path, family) {
      const node = add(null, "div", null, "ws-field ws-file");
      const verify = specs.get(key)?.verifySelection === family.id + "." + path;
      const picker = add(node, "input");
      picker.type = "file";
      picker.dataset.field = path;
      picker.setAttribute("aria-label", field.label);
      const choose = add(node, "button", field.label);
      const cancel = add(node, "button", "Cancel");
      const clear = add(node, "button", "Clear");
      for (const button of [choose, cancel, clear]) button.type = "button";
      picker.hidden = true;
      const hint = add(node, "span", "Drop one file here, up to " + field.high / 1048576 + " MiB.");
      const progress = add(node, "progress");
      progress.setAttribute("aria-label", "Upload progress");
      const status = add(node, "span");
      status.setAttribute("role", "status");
      let current, abort, generation = 0, expiry;
      function show(message) {
        const denied = context.registry?.reason?.(family.id, context);
        choose.disabled = !!abort || !!denied;
        choose.textContent = current ? "Replace" : field.label;
        progress.hidden = !abort;
        cancel.hidden = !abort && !current?.file;
        if (verify) cancel.textContent = "Stop reading";
        clear.hidden = !current && !(verify && abort);
        hint.hidden = !!abort || !!current;
        status.textContent = message;
      }
      function reset(message, release = true, retire = false) {
        const stamp = ++generation;
        win.clearTimeout(expiry);
        abort?.();
        abort = null;
        const previous = current;
        current = null;
        picker.value = "";
        if (release && previous) previous.clear().then(ok => {
          if (!ok && stamp === generation) show("Could not clear the copy. It expires within ten minutes.");
        });
        family.result = null;
        family.region.replaceChildren();
        family.outcome.textContent = "";
        show(message);
        if (!closed && !retire && (release || verify)) edit(family);
        else if (!closed) mark(family);
      }
      function start(files) {
        if (choose.disabled || !files.length) return;
        const file = files[0];
        picker.value = "";
        if (files.length !== 1) return reset("Choose one file with a simple name.");
        if (!file.size) return reset("Choose a nonempty file.");
        if (file.size > field.high) return reset("Choose a file up to " + field.high / 1048576 + " MiB.");
        reset("");
        const stamp = generation;
        progress.max = file.size;
        progress.value = 0;
        abort = context.transfer(family.id, path, file, loaded => {
          if (stamp === generation) progress.value = loaded;
        }, (reply, clearCopy) => {
          if (stamp !== generation || closed) return;
          const returnFocus = doc.activeElement === cancel;
          abort = null;
          if (reply.error) reset(verify && reply.error.startsWith("The file did not arrive")
            ? "The file changed or could not be read. Choose it again." : reply.error, false);
          else {
            current = {key: reply.key, clear: clearCopy};
            if (verify) Object.assign(current, {file, digest: reply.sha256});
            show(reply.name + " (" + reply.size + " bytes)");
            edit(family);
          }
          if (returnFocus) choose.focus();
        });
        show("Uploading…");
        expiry = win.setTimeout(() => {
          reset("The selection expired after ten minutes. Choose the file again.", false);
        }, 600000);
      }
      choose.onclick = () => picker.click();
      picker.onchange = () => start(Array.from(picker.files));
      node.ondragover = event => event.preventDefault();
      node.ondrop = event => {
        event.preventDefault();
        if (choose.disabled) return;
        if (Array.from(event.dataTransfer.items).some(item => item.webkitGetAsEntry?.()?.isDirectory))
          return reset("Choose one file with a simple name.");
        start(Array.from(event.dataTransfer.files));
      };
      function stop() {
        if (abort || current?.file) reset(verify ? "Reading stopped." : "Upload cancelled.");
      }
      cancel.onclick = () => { stop(); choose.focus(); };
      async function verifyRead(value, done) {
        const picked = current;
        if (!picked?.file || picked.key !== value) return;
        let matches = false;
        if (done) {
          try {
            const bytes = await picked.file.arrayBuffer();
            const hash = await win.crypto.subtle.digest("SHA-256", bytes);
            matches = Array.from(new Uint8Array(hash), n => n.toString(16).padStart(2, "0")).join("") === picked.digest;
          } catch {
            // The file picker snapshot can disappear while the server reads its copy.
          }
        }
        if (closed || picked !== current) return;
        if (done && !matches) return reset("The file changed or disappeared. Choose it again.");
        delete picked.file;
        show(status.textContent);
      }
      clear.onclick = () => { reset("Selection cleared."); choose.focus(); };
      show("");
      return {node, read: () => current?.key, clear() {}, focus: () => choose.focus(),
        verifyRead: verify ? verifyRead : undefined,
        stopRead: verify ? stop : undefined,
        retire: verify ? () => reset("", true, true) : undefined,
        discard() { ++generation; abort?.(); win.clearTimeout(expiry); },
        consumed(values) {
          if (!verify && current && Object.values(values).includes(current.key)) reset("", false);
        },
        fill() {
          if (context.registry?.reason?.(family.id, context) && (current || abort)) reset("", false);
          show(status.textContent);
        }};
    }

    function makeInput(field, path, family) {
      const changed = () => edit(family);
      const label = field.label || words(field.name);
      const wrap = add(null, "label", null, "ws-field");
      const control = (tag, type) => {
        add(wrap, "span", label);
        const node = add(wrap, tag);
        if (type) node.type = type;
        node.dataset.field = path;
        // Not "change": a text field also sends that when it is left, with nothing edited.
        node.addEventListener("input", changed, {signal: listeners.signal});
        return node;
      };
      const checklist = (choices, labelOf) => {
        const set = add(null, "fieldset", null, "ws-field");
        set.dataset.field = path;
        add(set, "legend", label);
        const boxes = [];
        const fill = list => {
          if (list.length === boxes.length && list.every((choice, i) => choice === boxes[i].value)) return;
          const before = new Set(boxes.filter(box => box.checked).map(box => box.value));
          for (const box of boxes) box.parentElement.remove();
          boxes.length = 0;
          for (const choice of list) {
            const option = add(set, "label");
            const box = add(option, "input");
            box.type = "checkbox";
            box.value = choice;
            box.checked = before.has(choice);
            box.addEventListener("change", changed, {signal: listeners.signal});
            add(option, "span", labelOf(choice));
            boxes.push(box);
          }
        };
        fill(choices);
        return {node: set, refill: fill, read: () => boxes.filter(box => box.checked).map(box => box.value),
          clear() {}, focus: () => (boxes[0] || set).focus()};
      };
      const unavailable = why => {
        const button = control("button", "button");
        button.textContent = why;
        button.disabled = true;
        button.dataset.control = field.type;
        wrap.tabIndex = -1;
        return {node: wrap, blocked: why, read: () => undefined, clear() {}, focus: () => wrap.focus()};
      };
      const of = field.of;
      switch (field.type) {
        case "board": {
          const select = control("select");
          const fill = list => {
            const before = select.value;
            select.replaceChildren();
            add(select, "option", field.missing).value = "";
            for (const board of list) {
              add(select, "option", board.port + (board.firmware ? " · " + board.firmware : "")).value = board.port;
            }
            const chosen = context.live?.state?.().board?.port;
            select.value = list.some(board => board.port === before) ? before
              : list.some(board => board.port === chosen) ? chosen : "";
          };
          fill(boards());
          return {node: wrap, fill: () => fill(boards()), read: () => select.value || undefined,
            clear() {}, focus: () => select.focus(), boards: true};
        }
        case "file":
          return field.high && context.transfer ? fileInput(field, path, family) : unavailable(NO_FILE);
        case "line":
        case "text":
        case "secret": {
          const secret = field.type === "secret";
          const draft = specs.get(key)?.draft;
          if (secret && draft?.field === family.id + "." + path) {
            context.showDraft?.(family.id, path);
            const box = control("textarea");
            box.rows = 3;
            box.autocomplete = "off";
            box.spellcheck = false;
            const count = add(wrap, "output");
            const encoder = new TextEncoder();
            function problem() {
              const size = encoder.encode(box.value).length;
              count.textContent = size + "/" + field.high + " UTF-8 bytes";
              return size > field.high ? "This message is too long." : "";
            }
            function completed(result) {
              if (draft.spent(result)) {
                box.value = "";
                mark(family);
              }
            }
            return {node: wrap, read: () => box.value || undefined, focus: () => box.focus(),
              problem, completed, clear() {}};
          }
          const file = specs.get(key)?.localFile;
          if (secret && file?.field === family.id + "." + path) {
            context.showDraft?.(family.id, path);
            const node = add(null, "div", null, "ws-row");
            node.append(wrap);
            const input = control("input", "text");
            input.autocomplete = "off";
            input.spellcheck = false;
            input.maxLength = field.high;
            const browse = add(node, "button", "Browse");
            browse.type = "button";
            const hint = add(node, "span", "Find the program in your file manager. Copy its full path and paste it here.");
            let serial = 0;
            function fill() {
              input.disabled = !!context.registry?.reason?.(family.id, context);
              browse.hidden = input.disabled || context.host !== "qtwebengine" || typeof win.ccbridge?.pick !== "function";
              hint.hidden = !browse.hidden;
              if (input.disabled) input.value = "";
            }
            win.addEventListener("ccbridge-ready", fill, {signal: listeners.signal});
            fill();
            browse.onclick = () => {
              const ticket = ++serial, before = edited.get(family.id), version = revision;
              win.ccbridge.pick(file.kind, value => {
                if (closed || !value || input.disabled || ticket !== serial || version !== revision ||
                    before !== edited.get(family.id)) return;
                input.value = value;
                changed();
              });
            };
            return {node, fill, read: () => input.value || undefined, focus: () => input.focus(),
              clear() { ++serial; }};
          }
          const text = control("input", secret ? "password" : "text");
          text.autocomplete = "off";
          return {node: wrap, read: () => text.value === "" ? undefined : text.value,
            clear() { if (secret) text.value = ""; }, focus: () => text.focus(),
            problem() {
              const size = [...text.value].length;
              if (field.high == null || size <= field.high) return "";
              return "Use at most " + field.high + " characters." + (secret ? "" : " This has " + size + ".");
            }};
        }
        case "key": {
          add(wrap, "span", label);
          const shown = add(wrap, "output", "missing");
          shown.dataset.field = path;
          return {node: wrap, read: () => undefined, clear() {}, focus: () => shown.focus(),
            show(value) { shown.textContent = value == null ? "missing" : String(value); }};
        }
        case "consent": {
          const box = control("input", "checkbox");
          return {node: wrap, read: () => box.checked ? true : undefined,
            clear() { box.checked = false; }, focus: () => box.focus()};
        }
        case "choice": {
          const choices = field.choices || [];
          if (choices.length <= 4) {
            const set = add(null, "fieldset", null, "ws-field");
            set.dataset.field = path;
            add(set, "legend", label);
            const radios = choices.map(choice => {
              const option = add(set, "label");
              const radio = add(option, "input");
              radio.type = "radio";
              radio.name = key + "/" + path;
              radio.value = choice;
              radio.addEventListener("change", changed, {signal: listeners.signal});
              add(option, "span", choiceText(field, choice));
              return radio;
            });
            return {node: set, read: () => radios.find(radio => radio.checked)?.value,
              clear() {}, focus: () => (radios[0] || set).focus()};
          }
          const select = control("select");
          add(select, "option", field.missing).value = "\u0000";
          for (const choice of choices) add(select, "option", choiceText(field, choice)).value = choice;
          return {node: wrap, read: () => select.value === "\u0000" ? undefined : select.value,
            clear() {}, focus: () => select.focus()};
        }
        case "boolean": {
          const box = control("input", "checkbox");
          return {node: wrap, read: () => box.checked, clear() {}, focus: () => box.focus()};
        }
        case "integer":
        case "number": {
          const number = control("input", "number");
          if (field.low != null) number.min = String(field.low);
          if (field.high != null) number.max = String(field.high);
          number.step = field.type === "integer" ? "1" : "any";
          return {node: wrap, focus: () => number.focus(), clear() {},
            problem: () => number.validity.badInput ? "Enter a number." : "",
            read() {
              if (number.value === "") return undefined;
              const value = Number(number.value);
              return Number.isFinite(value) ? value : undefined;
            }};
        }
        case "list": {
          if (of?.type === "file") return of.high && context.transfer ? fileList(field, path, family) : unavailable(NO_FILE);
          const source = specs.get(key)?.checks[family.id + "." + path];
          if (source) {
            const set = add(null, "fieldset", null, "ws-checks");
            set.dataset.field = path;
            const legend = add(set, "legend", label);
            let rows;
            const selected = () => Array.from(set.querySelectorAll("input:checked"), box => Number(box.value));
            function count() {
              const n = selected().length;
              legend.textContent = label + " · " + n + " selected, " + (rows.length - n) + " excluded";
            }
            set.onchange = () => {
              const reset = family.inputs.get(source.reset);
              if (reset) reset.node.querySelector("input").checked = false;
              count();
              if (source.onPress) mark(family);
              else changed();
            };
            return {node: set, clear() {}, read() {
              const values = selected();
              return source.onPress && !values.length ? undefined : values;
            }, focus: () => set.querySelector("input:enabled")?.focus(),
              populate(results) {
                const next = source.rows(results);
                if (next === rows) return;
                rows = next;
                set.replaceChildren(legend);
                if (!rows) return;
                for (const [position, row] of rows.entries()) {
                  const option = add(set, "label");
                  const box = add(option, "input");
                  box.type = "checkbox";
                  const index = typeof row === "string" ? position + 1 : row.index;
                  box.value = index;
                  box.disabled = row.eligible === false;
                  box.checked = !box.disabled && (source.checked?.(results) ?? true);
                  add(option, "span", index + ". " + (row.name ?? row) + (row.reason ? " — " + row.reason : ""));
                }
                count();
              }};
          }
          if (of?.type === "choice") return checklist(of.choices || [], choice => choiceText(of, choice));
          if (of?.type === "board") {
            const list = checklist(boards().map(board => board.port), port => port);
            return {...list, fill: () => list.refill(boards().map(board => board.port)), boards: true};
          }
          const text = control("input", "text");
          text.placeholder = "Separate with commas";
          const numeric = ["integer", "number"].includes(of?.type);
          const parts = () => text.value.trim() ? text.value.split(",").map(part => part.trim()) : [];
          return {node: wrap, focus: () => text.focus(), clear() {},
            read: () => numeric ? parts().map(Number) : parts(),
            problem: () => numeric && parts().some(part => !part || !Number.isFinite(Number(part)))
              ? "Enter numbers with commas between." : ""};
        }
        case "record": {
          const set = add(null, "fieldset", null, "ws-field");
          set.dataset.field = path;
          add(set, "legend", label);
          const inner = (Array.isArray(of) ? of : []).map(sub => [sub, input(sub, path + "." + sub.name, family)]);
          for (const [sub, part] of inner) if (!sub.hidden) set.append(part.node);
          return {node: set, inner,
            problem: () => inner.map(([, part]) => part.problem()).find(Boolean) || "",
            blocked: inner.find(([sub, part]) => part.blocked && !sub.nullable)?.[1].blocked,
            read() {
              const value = {};
              for (const [sub, part] of inner) {
                const got = sub.hidden ? undefined : part.read();
                if (got === undefined) {
                  if (!sub.nullable) return undefined;
                  value[sub.name] = null;
                } else value[sub.name] = got;
              }
              return value;
            },
            clear() { for (const [, part] of inner) part.clear(); },
            focus: () => (inner[0]?.[1] || {focus: () => set.focus()}).focus(),
            fill() { for (const [, part] of inner) part.fill?.(); }};
        }
      }
      const unknown = add(null, "p", label + ": this kind of field cannot be drawn.", "ws-warning");
      unknown.dataset.field = path;
      return {node: unknown, read: () => undefined, clear() {}, focus() {}};
    }

    // The commands of one graded command share their fields: they differ only in grade.
    function familyOf(command) {
      if (!families.has(command.family)) {
        const family = {id: command.family, commands: [], inputs: new Map(), carried: null,
          result: null, loop: null, debounce: null, notice: add(null, "p", "", "ws-warning"),
          fields: add(null, "div", null, "ws-fields"), controls: add(null, "div", null, "ws-controls"),
          outcome: add(null, "p"), region: add(null, "div", null, "ws-described-result"),
          placed: new Set(), tables: new Set()};
        family.outcome.setAttribute("aria-live", "polite");
        family.region.dataset.result = command.family;
        family.region.tabIndex = -1;
        family.fields.dataset.family = command.family;
        family.controls.dataset.family = command.family;
        family.outcome.dataset.family = command.family;
        for (const field of command.request) {
          if (field.type === "sift") { family.filter = field.name; family.sift = null; continue; }
          if (field.hidden) continue;
          const made = input(field, field.name, family);
          family.inputs.set(field.name, made);
          family.fields.append(made.node);
        }
        families.set(command.family, family);
      }
      return families.get(command.family);
    }

    function edits(family) {
      const found = family.filter ? {[family.filter]: family.sift} : {};
      for (const [name, made] of family.inputs) {
        const value = made.read();
        if (value !== undefined) found[name] = value;
      }
      return found;
    }

    function resolved(command, offer = null) {
      const family = familyOf(command);
      const problems = {};
      for (const [name, made] of family.inputs) {
        const why = made.problem();
        if (why) problems[name] = why;
      }
      const found = resolve(command, offer, edits(family), family.carried, problems);
      for (const name of found.open) {
        const why = family.inputs.get(name)?.blocked;
        if (why) found.sources[name].why = why;
      }
      return found;
    }

    // The open field to name. One that cannot be filled goes first, so nobody fills the rest
    // for a command that still could not be sent.
    function needed(command, {sources, open}) {
      const inputs = familyOf(command).inputs;
      const name = open.find(entry => inputs.get(entry)?.blocked) ?? open[0];
      return {name, why: sources[name].why};
    }

    const onceFields = command => command.result.fields?.filter(field => field.of.type === "once") || [];
    const hidden = command => command.request.some(field => ["secret", "line"].includes(field.type))
      || onceFields(command).length > 0;

    function controlText(id, offer) {
      const found = item(id);
      const parts = [offer?.label || found?.label || words(id)];
      if (found?.confirmation === "required") parts.push(found.dangerClass.join(" + "));
      const family = commands.get(id)?.command.family;
      const grade = offer?.grade || found?.qualifiers?.[0] || SUFFIX_GRADES[id.slice(family?.length)];
      if (grade) parts.push(GRADES[grade] ?? grade);
      return parts.join(" · ");
    }

    const fileField = field => field.type === "file" || field.of?.type === "file";
    const picker = command => command.load === "edit" && command.request.length === 1
      && fileField(command.request[0]);

    // Marks every field with its source, fills the shell's slots, and says why a control
    // cannot be pressed.
    function mark(family) {
      const first = family.commands[0];
      const found = resolved(first);
      const {request, sources, open} = found;
      for (const [name, made] of family.inputs) {
        const node = made.node.dataset.field ? made.node : made.node.querySelector("[data-field]");
        const source = sources[name];
        if (!node || !source) continue;
        node.dataset.from = source.from;
        node.dataset.why = source.why;
        if (source.shadowed) node.dataset.shadowed = source.shadowed.join(" ");
        else delete node.dataset.shadowed;
        if (first.request.find(field => field.name === name)?.type === "key") {
          made.show(source.from === "open" ? null : request?.[name] ?? null);
        }
      }
      for (const command of family.commands) {
        const button = commands.get(command.id).button;
        const reason = context.registry?.reason?.(command.id, context) || "";
        const missing = open.length ? needed(first, found).why : "";
        button.dataset.open = open.join(" ");
        button.disabled = !!(reason || missing);
        button.title = reason || missing;
        const slots = context.requests;
        if (!slots) continue;
        // Menus target the picker. Only the panel sends the staged key.
        if (picker(command)) slots[command.id] = {[command.request[0].name]: command.request[0].type === "list" ? [] : ""};
        else if (!open.length && !hidden(command)) slots[command.id] = JSON.parse(JSON.stringify(request));
        else delete slots[command.id];
      }
    }

    // A later read in a sequence depends on the selection in each earlier one.
    // Retire its pending reply as well as the offers already drawn from it.
    const steps = specs.get(key)?.steps || [];
    const depth = id => steps.findIndex(group => group.includes(id));
    const dependent = level => level > 0 || (level === 0 && steps[0].length > 1);
    function resetSteps(id) {
      const start = depth(id);
      if (start < 0) return;
      for (const family of families.values()) {
        const level = depth(family.id);
        const retire = level >= start && (dependent(level) || family.commands.some(picker));
        const sourced = depth(family.carried?.step) >= start;
        if (sourced || (retire && family.id !== id && family.carried)) {
          family.carried = null;
          mark(family);
        }
        if (!sourced && !retire) continue;
        if (retire && family.id !== id) {
          win.clearTimeout(family.debounce);
          family.notice.textContent = "";
          for (const made of family.inputs.values()) made.retire?.();
        }
        clearResult(family);
      }
      showFields();
      showRaw();
    }

    function clearResult(family) {
      family.reading = null;
      family.result = null;
      family.outcome.textContent = "";
      reconcile(family.region, () => {});
      for (const slot of placements) if (slot.family === family) drawPlaced(slot);
    }

    // Independent steps can replace an earlier result only on success. A stop
    // retires the affected replies immediately, even while a read is pending.
    const exit = specs.get(key)?.stopOnLeave;
    const leave = exit?.id;
    function stopOnLeave() {
      if (exit?.when.some(id => families.get(id)?.result || families.get(id)?.reading))
        context.stopOnLeave?.(leave, exit.request, result => !!result);
    }
    function retireResults(id, result) {
      const replaced = specs.get(key)?.replaces?.(id, result);
      if (!replaced) return;
      for (const name of replaced) {
        const family = families.get(name);
        if (!family) continue;
        family.retired = tick();
        clearResult(family);
      }
      for (const slot of placements) if (slot.part.text) drawPlaced(slot);
      showFields();
      showRaw();
    }

    function edit(family) {
      resetSteps(family.id);
      edited.set(family.id, tick());
      for (const made of family.inputs.values()) {
        for (const node of [made.node, ...made.node.querySelectorAll("[aria-invalid]")]) {
          node.removeAttribute?.("aria-invalid");
        }
      }
      context.edited?.();
      stale(family);
      mark(family);
      for (const command of family.commands) {
        if (command.load !== "edit" || lane(command.id) !== "read") continue;
        win.clearTimeout(family.debounce);
        family.debounce = win.setTimeout(() => ask(command, command.id, "edit"), EDIT_DELAY_MS);
      }
    }

    // A result asked for before the last edit of its command's fields no longer matches them,
    // however late its reply came.
    function stale(family) {
      const result = family.result;
      const old = !!result && (result.expired || result.sent.at < (edited.get(family.id) ?? 0));
      for (const node of [family.region, ...family.placed]) {
        if (old) {
          node.dataset.stale = "true";
          node.style.opacity = node.querySelector(".ct-stops:not([hidden])") ? "" : "0.5";
        } else {
          delete node.dataset.stale;
          node.style.opacity = "";
        }
        for (const control of node.querySelectorAll("[data-offer]")) {
          const disabled = !!control.dataset.blocked || (old && lane(control.dataset.command) !== "stop");
          if (disabled) giveFocus(control, control.dataset.offer);
          control.disabled = disabled;
        }
      }
    }

    // A read asks with what resolve gives now. An act goes only from a press.
    async function ask(command, op, auto) {
      if (closed) return;
      if (auto && hidden(command)) return;
      const {request, sources, open} = resolved(command);
      if (open.length) return;
      return send(command, request, sources, op, null, auto);
    }

    async function send(command, request, sources, op, at, auto) {
      const family = familyOf(command);
      const sent = sending(command, request, auto);
      sent.auto = auto;
      if (auto === "open") family.initial = sent;
      if (at != null) sent.at = at;
      if (!auto || !lastSent) lastSent = {command: command.id, op, request: maskRequest(command, request), sources};
      showRaw();
      const button = commands.get(command.id)?.button;
      const opener = !auto && button === doc.activeElement;
      button?.setAttribute("aria-busy", "true");
      for (const made of family.inputs.values()) made.clear();
      let outcome;
      try {
        outcome = await context.send(command.id, request, op);
        if (family.reading === sent) {
          for (const [name, made] of family.inputs) {
            if (made.verifyRead) await made.verifyRead(request[name], outcome?.state === "done");
          }
        }
      } finally {
        button?.removeAttribute("aria-busy");
        const now = declaredNow(command.id);
        if (now) mark(familyOf(now));
      }
      took(command.id, outcome, sent);
      if (opener && !closed && (doc.activeElement === doc.body || (button.disabled && doc.activeElement === button)))
        (button.disabled ? family.region : button).focus({preventScroll: true});
      return outcome;
    }

    // What a reply is judged by when it lands: when it was asked for, the result the command
    // declared then, and the non-sensitive fields that identify the request.
    function sending(command, request, auto) {
      if (!auto) resetSteps(command.family);
      if (lane(command.id) === "stop") retireResults(command.id);
      const fields = command.request.filter(field => field.type !== "sift");
      const values = {...request};
      for (const field of fields) if (["secret", "line"].includes(field.type)) values[field.name] = "";
      const sent = {at: tick(), declared: JSON.stringify(command.result), values,
        once: onceFields(command), generation, action: lane(command.id) !== "read",
        request: JSON.stringify(fields.map(field => values[field.name] ?? null))};
      if (lane(command.id) === "read") familyOf(command).reading = sent;
      return sent;
    }

    // A reply can land after the panel was closed, or drawn again from a description that has
    // the command changed or no longer has it.
    function declaredNow(id) {
      return closed ? null : commands.get(id)?.command;
    }

    function sentence(id, outcome) {
      if (outcome.state === "refused") return "Refused. " + outcome.reason;
      const spec = specs.get(key);
      if (outcome.state === "unknown") return spec?.unknown[id] || "State unknown. Check the log before trying again.";
      return spec?.says[id]?.(outcome.result) ?? "Done.";
    }

    let generation = 0;
    const revealed = new Map();
    function hide(node) {
      node.querySelector("code").textContent = "";
      node.remove();
      revealed.delete(node);
    }
    function forgetCodes() {
      generation++;
      for (const node of revealed.keys()) hide(node);
    }
    function reveal(field) {
      const node = add(null, "div", null, "ws-once");
      add(node, "p", field.of.shown?.label || words(field.name));
      const code = add(node, "code");
      code.style.fontFamily = "var(--ws-font-data)";
      code.style.overflowWrap = "anywhere";
      code.style.display = "block";
      const copy = add(node, "button", "Copy");
      const dismiss = add(node, "button", "Hide");
      copy.type = dismiss.type = "button";
      const notice = add(node, "p");
      dismiss.onclick = () => {
        const next = Array.from(host.querySelectorAll("button:enabled, input:enabled, select:enabled, summary"))
          .find(el => el.tabIndex >= 0 && el.getClientRects().length && (dismiss.compareDocumentPosition(el) & 4));
        hide(node);
        next?.focus();
      };
      copy.onclick = async () => {
        try {
          await win.navigator.clipboard.writeText(code.textContent);
          notice.textContent = "Copied. Other programs can read the clipboard. Clear it when you have written it down.";
        } catch {
          if (!node.isConnected) return;
          const range = doc.createRange(), selection = win.getSelection();
          range.selectNodeContents(code);
          selection.removeAllRanges();
          selection.addRange(range);
          notice.textContent = "Select the text and press Ctrl+C.";
        }
      };
      return node;
    }

    function moveCodes(outcome, sent) {
      if (outcome.state !== "done" || !sent?.action) return;
      const current = !closed && generation === sent.generation;
      if (current) for (const node of revealed.keys()) hide(node);
      for (const field of sent.once) {
        const value = outcome.result?.[field.name];
        if (typeof value !== "string") continue;
        outcome.result[field.name] = "[" + [...value].length + " characters]";
        if (current) {
          const node = reveal(field);
          node.querySelector("code").textContent = value;
          revealed.set(node, sent);
        }
      }
    }

    function took(id, outcome, sent, batch) {
      if (!batch && outcome) moveCodes(outcome, sent);
      if (!outcome) return;
      const command = declaredNow(id);
      if (!command) return;
      const family = familyOf(command);
      const read = lane(id) === "read";
      const step = dependent(depth(command.family));
      if (sent?.at < family.retired || (step && family.reading !== sent)) return;
      if (read && sent && command.request.some(fileField)
          && sent.at < (edited.get(family.id) ?? 0)) {
        if (family.reading === sent) family.reading = null;
        return;
      }
      if (outcome.state === "lost") {
        if (read && sent && family.reading === sent) afterRead(family, command, sent, outcome);
        return;
      }
      if (pressing()) {
        if (outcome.state === "done" && sent?.declared === JSON.stringify(command.result)) {
          for (const observe of family.tables) observe(id, outcome.result);
        }
        waiting.set(read ? id : sent, [id, outcome, sent]);
        return;
      }
      if (read && sent?.declared === JSON.stringify(command.result)) {
        if (afterRead(family, command, sent, outcome)) return;
      } else if (!read && (["done", "unknown"].includes(outcome.state) ||
          ["conflict", "stale"].includes(outcome.code))) {
        if (batch) batch.refresh = true;
        else refreshReads();
      }
      if (sent && ((!read && outcome.state === "done") || outcome.code === "missing"
          || (!read && outcome.code === "stale"))) {
        for (const group of families.values()) {
          for (const made of group.inputs.values()) made.consumed?.(sent.values);
        }
      }
      const place = family.outcome;
      if (outcome.state === "refused") {
        place.className = "ws-warning";
        place.textContent = sentence(id, outcome);
        if (outcome.field) {
          const name = outcome.field.split(".")[0];
          const made = family.inputs.get(name);
          const node = made && (made.node.querySelector(`[data-field="${CSS.escape(outcome.field)}"]`) ||
            made.node.querySelector("[data-field]") || made.node);
          if (node) {
            node.setAttribute("aria-invalid", "true");
            if (!sent?.auto) (node.focus ? node : made).focus();
          }
        }
        return;
      }
      if (outcome.state === "unknown") {
        place.className = "ws-warning";
        place.textContent = sentence(id, outcome);
        return;
      }
      if (sent?.declared !== JSON.stringify(command.result)) {
        place.textContent = CHANGED;
        return;
      }
      if (lane(id) !== "stop") retireResults(id, outcome.result);
      if (sent.auto !== "repeat") {
        place.className = "";
        place.textContent = sentence(id, outcome);
      }
      if (!read && sent.at >= (edited.get(family.id) ?? 0)) {
        for (const made of family.inputs.values()) made.completed?.(outcome.result);
      }
      const result = family.result = {value: outcome.result, command: command.id, sent, expired: false};
      redraw(family);
      if (step) {
        for (const [name, offer] of Object.entries(outcome.result)) {
          const target = commands.get(offer?.$offer)?.command;
          if (!target || reasonFor(offer)) continue;
          const next = familyOf(target);
          next.carried = {fixed: offer.fixed, path: id + "." + name, revision, step: family.id};
          mark(next);
        }
        if (!doc.querySelector("dialog[open]")) family.region.focus();
      }
      if (read) repeat(family);
      for (const [node, owner] of revealed) if (owner === sent) family.region.append(node);
      follow(outcome.result, command.result, command.id, command);
      if (typeof outcome.expires === "number") {
        win.setTimeout(() => {
          result.expired = true;
          if (!closed && family.result === result) stale(family);
        }, outcome.expires * 1000);
      }
    }

    // A run in a new result carries its follow offer to the command it names. A run followed
    // by polling is asked once here, and its own `again` keeps it going; a socket is not polled.
    function follow(value, type, path, from) {
      if (value === null || value === undefined || !type) return;
      if (type.type === "run" && value.follow) {
        const target = split(value.follow.$offer, desc.commands)?.command;
        if (!target || target.id !== value.follow.$offer) return;
        const family = familyOf(target);
        family.carried = {fixed: value.follow.fixed, path: path + ".follow", revision};
        mark(family);
        if (value.how === "poll" && lane(target.id) === "read" && target.family !== from.family &&
            JSON.stringify(family.loop?.sent.values) !== JSON.stringify(resolved(target).request))
          ask(target, path + ".follow", "follow");
        return;
      }
      if (type.type === "record") {
        for (const field of type.fields) follow(value[field.name], field.of, path + "." + field.name, from);
      }
    }

    function stopLoop(family) {
      const loop = family.loop;
      if (!loop) return;
      win.clearTimeout(loop.timer);
      polls.delete(loop);
      family.loop = null;
      family.notice.textContent = "";
    }

    function schedule(family, command, sent, seconds, wait = 0) {
      stopLoop(family);
      const loop = family.loop = {command, sent, seconds, wait, due: false};
      polls.add(loop);
      loop.timer = win.setTimeout(() => {
        loop.due = true;
        repeat(family);
      }, (wait || seconds * stretch()) * 1000);
    }

    function repeat(family) {
      const loop = family.loop;
      if (closed || family.reading || doc.visibilityState === "hidden") return;
      if (!family.refresh && !loop?.due) return;
      const command = family.refresh || loop.command;
      family.refresh = null;
      const sent = loop?.sent || family.result?.sent || family.initial;
      if (!sent?.values) return;
      if (loop) {
        loop.due = false;
        win.clearTimeout(loop.timer);
      }
      const request = {...sent.values};
      if (family.filter) request[family.filter] = family.sift;
      send(command, request, resolved(command).sources, command.id, sent.at, "repeat");
    }

    function afterRead(family, command, sent, outcome) {
      if (family.reading === sent) family.reading = null;
      const loop = family.loop;
      if (command.request[0]?.of?.type === "file" && outcome.reason === "Rate limited.") {
        family.notice.textContent = "Rate limited. Waiting to preview.";
        win.clearTimeout(family.debounce);
        family.debounce = win.setTimeout(() => {
          if (sent.at >= (edited.get(family.id) ?? 0)) ask(command, command.id, "edit");
        }, 2000);
        return true;
      }
      const retry = outcome.state === "unknown" || ["rate", "offline", "unavailable"].includes(outcome.code);
      const automatic = sent.auto === "repeat" || (!loop && sent.auto === "open");
      const lost = outcome.state === "lost";
      if (outcome.state === "done") {
        family.notice.textContent = "";
        stopLoop(family);
        if (typeof outcome.again === "number" && !hidden(command))
          schedule(family, command, sent, Math.max(MIN_AGAIN_S, outcome.again));
      } else if (automatic) {
        if (lost || retry) {
          const seconds = loop?.seconds || 2;
          const wait = loop && retry ? Math.max(seconds, Math.min(30, 2 * (loop.wait || seconds))) : seconds;
          schedule(family, command, sent, seconds, wait);
          if (retry) family.notice.textContent = (outcome.reason || "State unknown.") + " Asked again in " + wait + " s.";
        } else stopLoop(family);
      }
      // A successful read must become the current result before a waiting refresh uses it.
      if (outcome.state !== "done") repeat(family);
      return retry && automatic;
    }

    function refreshReads() {
      for (const command of desc.commands) {
        if (command.load === "press" || hidden(command) || lane(command.id) !== "read"
            || command.request.some(fileField)) continue;
        const family = familyOf(command);
        family.refresh = command;
        repeat(family);
      }
    }

    function takeOffer(offer, path) {
      const target = split(offer.$offer, desc.commands)?.command;
      if (!target || target.id !== offer.$offer) return;
      const family = familyOf(target);
      if (offer.select) {
        family.carried = {fixed: offer.fixed, path, revision, step: familyOfPath(path)?.id};
        mark(family);
        stale(family);
        if (lane(target.id) === "read") return ask(target, path);
        return;
      }
      const found = resolved(target, {fixed: offer.fixed, path});
      const {request, sources, open} = found;
      if (open.length) {
        const {name, why} = needed(target, found);
        if (target.request.find(field => field.name === name)?.type === "secret") family.inputs.get(name)?.clear();
        family.outcome.className = "ws-warning";
        family.outcome.textContent = why;
        family.inputs.get(name)?.focus();
        return;
      }
      return send(target, request, sources, path);
    }

    function familyOfPath(path) {
      const found = split(path, desc.commands);
      return found ? familyOf(found.command) : null;
    }

    const absent = offer => desc.absent?.includes(offer?.$offer);
    const reasonFor = offer => offer.blocked || (commands.has(offer.$offer)
      ? context.registry?.reason?.(offer.$offer, context) : "This press belongs to another panel.");
    const offerText = offer => controlText(offer.$offer, offer);

    function giveFocus(node, path) {
      if (!node.contains(doc.activeElement)) return;
      const entry = commands.get(split(path, desc.commands)?.command.id);
      const control = entry?.button;
      const target = node.closest("tr") || (control?.isConnected && !control.disabled ? control
        : entry && familyOf(entry.command).region);
      target?.focus({preventScroll: true});
    }

    function activate(button, offer, path) {
      const row = button.closest("tr"), grid = row?.closest("table");
      const key = row?.key;
      const restore = () => {
        if (doc.activeElement !== doc.body || closed) return;
        const region = familyOfPath(path)?.region;
        const table = grid?.closest(".cc-table");
        const target = grid ? Array.from(grid.rows).find(tr => tr.key === key) ||
          table?.querySelector(".ws-empty:not([hidden])") || grid : button;
        const focus = target?.isConnected && !target.disabled ? target : region;
        if (focus && !focus.matches("button, tr")) focus.tabIndex = -1;
        focus?.focus({preventScroll: true});
      };
      const afterClose = () => win.setTimeout(restore, 0);
      doc.addEventListener("close", afterClose, true);
      const message = button.closest(".cc-table")?.querySelector("[data-message]");
      const before = message?.textContent;
      return Promise.resolve(takeOffer(offer, path)).then(outcome => {
        if (message && message.textContent === before && outcome && outcome.state !== "lost") {
          // The family announces the outcome. This copy is for the person looking at the row.
          message.firstChild.textContent = "";
          message.lastChild.textContent = sentence(offer.$offer, outcome);
          message.className = outcome.state === "done" ? "" : "ws-warning";
        }
      }).finally(() => {
        doc.removeEventListener("close", afterClose, true);
        restore();
      });
    }

    const runText = (title, run) => title + ": " + run.state;

    const offers = new WeakMap();
    function updateOffer(button, offer, path) {
      const target = commands.get(offer.$offer)?.command;
      offers.set(button, offer);
      const caption = offerText(offer);
      if (button.textContent !== caption) button.textContent = caption;
      button.type = "button";
      button.dataset.command = offer.$offer;
      button.dataset.offer = path;
      if (target) button.dataset.open = resolved(target, {fixed: offer.fixed, path}).open.join(" ");
      const blocked = reasonFor(offer);
      if (blocked) button.dataset.blocked = blocked;
      else delete button.dataset.blocked;
      button.title = blocked || caption;
      const disabled = !!blocked || (lane(offer.$offer) !== "stop" && !!familyOfPath(path)?.region.dataset.stale);
      if (disabled) giveFocus(button, path);
      button.disabled = disabled;
      if (offer.select && offer.current) button.setAttribute("aria-pressed", "true");
      else button.removeAttribute("aria-pressed");
      if (offer.select && target && lane(target.id) === "read") button.dataset.openRow = "true";
      else delete button.dataset.openRow;
      button.onclick = event => {
        if (allowClick(event, button) && target && !reasonFor(offer)) activate(button, offer, path);
      };
    }

    const partsOf = new WeakMap();
    const offerType = {type: "offer"};
    function dispose(entry) {
      giveFocus(entry.node, entry.path);
      for (const child of partsOf.get(entry.node)?.values() || []) dispose(child);
      entry.destroy?.();
      entry.node.remove();
    }

    function reconcile(parent, draw) {
      const previous = partsOf.get(parent) || new Map(), next = new Map();
      let after = null;
      draw((value, type, path, label) => {
        if (type.type === "once" && !type.shown?.view) return;
        if (type.type === "list" && !type.shown?.view && type.shown?.empty === "" && value?.length === 0) return;
        if (type.shown?.hidden || (type.type === "offer" && (value == null || absent(value)))) return;
        const entry = render(previous.get(path), value, type, path, label, parent, after);
        after = entry.node;
        next.set(path, entry);
      });
      for (const [path, entry] of previous) if (!next.has(path)) dispose(entry);
      partsOf.set(parent, next);
    }

    function render(before, value, type, path, label, parent, after) {
      const shown = type.shown || {};
      const title = label ?? shown.label ?? "";
      const kind = value === "[withheld]" ? "string" : shown.view ? "view:" + shown.view : value == null ? "empty" : rows(type) ? "rows" : type.type;
      if (before && before.kind !== kind) { dispose(before); before = null; }
      const entry = before || {...make(kind, type, path, title, shown), kind, path};
      // A table can scroll to the current row only after its ancestors are attached.
      if (parent && entry.node.parentNode !== parent) {
        parent.insertBefore(entry.node, after ? after.nextSibling : parent.firstChild);
      }
      entry.update(value);
      return entry;
    }

    function make(kind, type, path, title, shown) {
      const node = add(null, kind === "offer" ? "button" : kind === "record" ? "section" : "div");
      node.dataset.path = path;
      if (kind.startsWith("view:")) return customView(node, shown.view, title);
      if (kind === "offer") return {node, update: value => updateOffer(node, value, path)};
      if (kind === "rows") return listView(node, type, path, title);
      if (kind === "record") {
        node.className = "ws-record";
        if (title) add(node, "h3", title);
        const body = add(node, "div");
        return {node, update: value => reconcile(body, put => {
          for (const field of type.fields) {
            const at = path + "." + field.name;
            if (!placedPaths.has(at)) put(value[field.name], field.of, at);
          }
        }), destroy: () => reconcile(body, () => {})};
      }
      if (kind === "run") {
        node.className = "ws-run";
        const status = add(node, "span");
        const stop = add(node, "span");
        return {node, update(value) {
          status.textContent = status.title = runText(title, value);
          reconcile(stop, put => put(value.stop, offerType, path + ".stop"));
        }, destroy: () => reconcile(stop, () => {})};
      }
      if (kind === "list") {
        const heading = title && add(node, "span", title);
        const none = add(node, "p", shown.empty || "None.", "ws-empty");
        const list = add(node, type.of.type === "string" ? "ul" : "div", null, shown.tone && "ws-" + shown.tone);
        list.dataset.path = path;
        list.setAttribute("aria-label", title);
        delete node.dataset.path;
        return {node, update(value) {
          if (heading) heading.hidden = type.of.type === "string" && !!value.length;
          none.hidden = !!value.length;
          list.hidden = !value.length;
          if (!value.length) { node.dataset.path = path; delete list.dataset.path; }
          else { list.dataset.path = path; delete node.dataset.path; }
          if (type.of.type !== "string") {
            reconcile(list, put => value.forEach((item, i) => put(item, type.of, path + "." + i)));
            return;
          }
          while (list.childElementCount > value.length) list.lastChild.remove();
          value.forEach((line, i) => {
            const li = list.children[i] || add(list, "li");
            const text = spelling(type.of, line);
            if (li.textContent !== text) li.textContent = text;
          });
        }, destroy: () => reconcile(list, () => {})};
      }
      node.className = "ws-fact";
      if (title) add(node, "span", title + " ", "ws-fact-label");
      const valueBox = add(node, "span");
      let meter;
      if (kind !== "empty" && shown.low != null && shown.high != null) {
        meter = add(valueBox, "meter");
        meter.min = shown.low;
        meter.max = shown.high;
        meter.setAttribute("aria-label", title);
      }
      const output = add(valueBox, "output");
      if (shown.unit && kind !== "empty") add(valueBox, "span", " " + shown.unit);
      return {node, update(value) {
        if (meter) meter.value = value;
        const text = value == null ? shown.empty || "None." : typeof value === "boolean" ? (value ? "Yes" : "No") : spelling(type, value, String(value));
        if (output.textContent !== text) output.textContent = text;
      }};
    }

    function bindPresses({box, body, fields, actions, path, message, tell, activity}) {
      const strip = add(box, "div", null, "ct-stops");
      const countRuns = add(strip, "div"), runs = add(strip, "div", null, "ct-runs");
      box.prepend(strip);
      strip.hidden = true;
      // A reply can replace a job while the grid is still holding the old drawing.
      const jobs = fields.filter(field => field.of.type === "run");
      const controls = new Map();
      let latest = [], firstClick, doublePress;
      const changed = "This row changed while you pressed. Nothing was sent. Press again.";
      const offerKey = offer => offer && [offer.$offer, offer.fixed, offer.select, offer.grade, offer.blocked || ""];
      const identity = row => row && JSON.stringify([row.id, row.board, row.port, jobs.length && row.name,
        ...jobs.map(({name}) => [row[name]?.$run, offerKey(row[name]?.stop)]),
        ...actions.map(({name}) => offerKey(row[name]))]);
      const table = {
        activity, identity,
        warn(words) { tell(words, "warning"); },
        changed() { tell(changed, "warning"); },
        matches(press) {
          const row = press.run ? controls.get(press.run)?.row : latest.find(row => row.id === press.id);
          if (!press.cancelled && identity(row) === press.identity) return true;
          press.cancelled = true;
          press.owner.setAttribute("aria-description", changed);
          table.changed();
          return false;
        },
        clear(press) {
          press.owner.removeAttribute("aria-description");
          if (message.textContent === changed) tell("");
        }
      };
      tables.set(box, table);
      box.addEventListener("click", event => {
        if (!event.detail || event.target.closest("button") || !event.target.closest("tr[data-path]")) return;
        const press = pointerPress(event);
        if (event.detail === 1) {
          // Some input sources restart the click count at the same point mid-gesture.
          const {clientX: x, clientY: y, timeStamp: time} = event;
          if (!firstClick || time - firstClick.time > 500 || firstClick.x !== x || firstClick.y !== y)
            firstClick = {x, y, time, press};
        }
        if (event.detail === 2) {
          doublePress = firstClick?.press && firstClick.press.identity === press?.identity ? press : null;
          if (doublePress) doublePress.first = firstClick.press;
          firstClick = null;
        }
      }, true);

      function live(rows, partial) {
        if (rows === latest) return;
        latest = rows;
        if (jobs.length) {
          const seen = new Set();
          for (const row of rows) for (const {name} of jobs) {
            const job = row[name], key = JSON.stringify([row.id, name]);
            seen.add(key);
            let control = controls.get(key);
            if (!job?.stop) {
              control?.remove();
              controls.delete(key);
              continue;
            }
            if (!control) {
              control = add(runs, "div", null, "ws-run");
              control.run = key;
              add(control, "span");
              add(control, "button");
              controls.set(key, control);
            }
            control.row = row;
            const board = row.board ?? row.port ?? row.name ?? job.stop.fixed.board ?? row.id;
            const label = [board, job.$run].filter(value => value != null).join(" · ");
            control.firstChild.textContent = control.firstChild.title = label;
            const button = control.lastChild;
            updateOffer(button, job.stop, path + "." + row.id + "." + name + ".stop");
            button.setAttribute("aria-label", button.textContent + " " + label);
          }
          // A server filter says nothing about jobs outside its page.
          if (!partial) for (const [key, control] of controls) if (!seen.has(key)) {
            control.remove();
            controls.delete(key);
          }
          strip.hidden = !controls.size;
          countRuns.textContent = controls.size + (controls.size === 1 ? " live run" : " live runs");
        }
        for (const press of presses.values()) if (press.table === table) checkPress(press);
      }

      body.oncopy = event => {
        const tr = doc.activeElement.closest("tr");
        if (!body.contains(tr) || !win.getSelection().isCollapsed) return;
        const text = Array.from(tr.cells, td => td.firstChild?.dataset?.offer ?
          Array.from(td.children, node => node.textContent).join("\t") : td.textContent);
        event.clipboardData.setData("text/plain", text.join("\t"));
        event.preventDefault();
      };
      body.ondblclick = e => {
        const row = e.target.closest("tr");
        const press = doublePress;
        doublePress = null;
        if (!row?.entry || e.target.closest("button") || !row.querySelector("[data-open-row]")) return;
        if (!press || row !== press.owner) return table.changed();
        if (checkPress(press.first)) activatePress(press);
      };
      return {live, destroy() {
        tables.delete(box);
        for (const press of presses.values()) if (press.table === table) press.cancelled = true;
      }};
    }

    function listView(node, type, path, title) {
      const family = familyOfPath(path);
      const command = commands.get(family.result.command).command;
      const sift = type.type === "paged" && command.request.find(field => field.type === "sift");
      const next = add(node, "div");
      delete node.dataset.path;
      const table = root.CCTable.mount(node, {path, title, columns: type.of.fields, bind: bindPresses, absent,
        caption(value, field) {
          if (!value) return "";
          if (field.of.type === "offer") return offerText(value);
          return runText(field.of.shown?.label || "", value);
        },
        cell(td, row, fields, saved) {
          reconcile(td, put => {
            for (const {name, of} of fields) {
              const value = row[name];
              if (value == null && !of.shown?.view) continue;
              const at = of.type === "offer" ? path : path + "." + row.id;
              put(of.type === "run" && value?.stop ? {...value, stop: null} : value, of, at + "." + name);
            }
          });
          for (const button of td.querySelectorAll("button")) {
            button.tabIndex = button === doc.activeElement ? 0 : -1;
            if (saved) {
              if (button === doc.activeElement) td.parentNode.focus({preventScroll: true});
              if (button.dataset.offer) button.dataset.blocked = "This row is gone.";
              else saved.set(button, {disabled: button.disabled, title: button.title});
              button.disabled = true;
              button.title = "This row is gone.";
            }
          }
        },
        release: td => reconcile(td, () => {}),
        change: sift ? value => { family.sift = value; mark(family); } : null,
        ask: sift && !hidden(command) ? value => {
          const sent = family.result.sent;
          const request = {...sent.values, [sift.name]: value};
          return send(command, request, resolved(command).sources, path, sent.at);
        } : null});
      const names = split(path, desc.commands).names;
      function observe(id, result) {
        const value = id === command.id ? names.reduce((part, name) => part?.[name], result) : null;
        const list = value?.rows ?? value ?? [];
        table.live(list, list.length < (value?.all ?? value?.total));
      }
      family.tables.add(observe);
      node.append(next);
      return {node, update(value) {
        const list = type.type === "paged" ? value.rows : value;
        table.update({rows: list, found: value.total ?? list.length, all: value.all,
          part: family.result.sent.request, empty: type.shown?.empty});
        reconcile(next, put => put(value.next, offerType, path + ".next"));
      }, destroy() {
        if (sift) { family.sift = null; mark(family); }
        family.tables.delete(observe);
        table.destroy();
        reconcile(next, () => {});
      }};
    }

    function customView(node, name, title) {
      const mount = views.get(name);
      if (!mount) {
        node.className = "ws-warning";
        node.textContent = "No view named " + name + " is loaded. " + title + " is shown in Raw.";
        return {node, update() {}};
      }
      const released = [], children = new Map();
      function child(value, type, key) {
        const part = render(children.get(key), value, type, node.dataset.path + "." + key);
        children.set(key, part);
        return part.node;
      }
      const api = Object.freeze({
        el(tag, props = {}) {
          const el = doc.createElement(tag);
          for (const [key, value] of Object.entries(props)) {
            if (/^(inner|outer)HTML$/i.test(key) || /^on/i.test(key)) throw new TypeError("Invalid view property: " + key);
            if (key in el) el[key] = value;
            else el.setAttribute(key, value);
          }
          return el;
        },
        control: (offer, key = "offer") => child(offer, offerType, key),
        render: (value, type, key = "value") => child(value, type, key),
        release(fn) { if (typeof fn === "function") released.push(fn); }
      });
      let view;
      function clean() {
        for (const part of children.values()) dispose(part);
        children.clear();
        for (const fn of [() => view?.destroy?.(), ...released]) {
          try { fn(); }
          catch (error) { win.console.error("View cleanup failed.", error); }
        }
        released.length = 0;
        view = null;
      }
      return {node, update(value) {
        try {
          if (!view) {
            node.className = "ws-view";
            node.replaceChildren();
            view = mount(node, api);
          }
          view.update(value, {live: true, displayRevision: revision});
        } catch (error) {
          win.console.error("View failed.", name, error);
          clean();
          node.className = "ws-warning";
          node.textContent = "The view " + name + " failed. " + title + " is shown in Raw.";
        }
      }, destroy: clean};
    }

    function showFields() {
      const needed = new Map();
      for (const family of families.values()) {
        if (family.inputs.size && !family.commands.some(cmd => host.contains(commands.get(cmd.id).button)))
          needed.set(family.id, new Set());
      }
      if (!needed.size) return;
      function visit(value) {
        if (!value || typeof value !== "object") return;
        if (!value.$offer) {
          for (const child of Object.values(value)) visit(child);
          return;
        }
        const command = commands.get(value.$offer)?.command;
        const names = needed.get(command?.family);
        if (!names || reasonFor(value)) return;
        for (const {name} of command.request) {
          if (!Object.prototype.hasOwnProperty.call(value.fixed, name)) names.add(name);
        }
      }
      for (const family of families.values()) visit(family.result?.value);
      for (const [id, names] of needed) {
        const family = families.get(id);
        for (const [name, made] of family.inputs) {
          if (made.populate) made.populate(lastResults());
          if (names.has(name)) {
            made.anchor?.replaceWith(made.node);
            made.anchor = null;
          } else if (!made.anchor) {
            if (made.node.contains(doc.activeElement)) family.region.focus({preventScroll: true});
            for (const field of made.node.querySelectorAll("input, select")) {
              if (field.tagName === "SELECT") field.selectedIndex = 0;
              else if (["radio", "checkbox"].includes(field.type)) field.checked = false;
              else field.value = "";
              field.removeAttribute("aria-invalid");
            }
            made.node.removeAttribute("aria-invalid");
            made.fill?.();
            made.anchor = doc.createComment(name);
            made.node.replaceWith(made.anchor);
          }
        }
        mark(family);
      }
      for (const row of host.querySelectorAll(".ws-row")) {
        row.hidden = !Array.from(row.children).some(node => node.tagName !== "SPAN" || node.childElementCount);
      }
    }

    let placements = [], placedPaths = new Set();
    function redraw(family) {
      const {value, command} = family.result;
      const type = commands.get(command).command.result;
      reconcile(family.region, put => {
        if (!placedPaths.has(command)) put(value, type, command, rows(type) ? item(command)?.label : "");
      });
      for (const slot of placements) if (slot.family === family || slot.part.text) drawPlaced(slot);
      stale(family);
      showFields();
      showRaw();
    }

    function clearResults() {
      forgetCodes();
      for (const family of families.values()) reconcile(family.region, () => {});
      for (const slot of placements) reconcile(slot.node, () => {});
    }

    function lastResults() {
      const found = {};
      for (const family of families.values()) {
        if (family.result) found[family.result.command] = family.result.value;
      }
      return found;
    }

    function valueAt(path) {
      const found = split(path, desc.commands);
      if (!found) return {};
      const family = familyOf(found.command);
      let value = family.result && family.result.command === found.command.id ? family.result.value : undefined;
      for (const name of found.names) {
        if (value === undefined || value === null) break;
        value = value[name];
      }
      return {value, type: typeAt(found.command.result, found.names), family};
    }

    function drawPlaced(slot) {
      const {part, node} = slot;
      if ("text" in part) {
        try { node.textContent = String(part.text(Object.freeze(lastResults())) ?? ""); }
        catch (error) { win.console.error("Arrangement text failed.", error); }
        return;
      }
      if ("choose" in part) {
        const {value} = valueAt(part.choose);
        const list = value?.rows || value || [];
        if (!slot.select) {
          const label = add(node, "label");
          add(label, "span", part.label || words(part.choose.split(".").pop()));
          slot.select = add(label, "select");
          slot.select.dataset.offer = part.choose + "." + part.by;
        }
        const select = slot.select;
        const offers = new Map(list.filter(row => row[part.by] && !absent(row[part.by])).map(row => [row.id, row[part.by]]));
        const selected = offers.get(select.value);
        for (const target of families.values()) {
          if (target.carried?.path !== select.dataset.offer) continue;
          if (selected?.select && !reasonFor(selected) &&
              JSON.stringify(selected.fixed) === JSON.stringify(target.carried.fixed)) continue;
          target.carried = null;
          mark(target);
          select.value = "";
        }
        select.onchange = () => {
          const offer = offers.get(select.value);
          if (offer && !reasonFor(offer)) takeOffer(offer, select.dataset.offer);
        };
        const fill = () => {
          const options = JSON.stringify([...offers].map(([id, offer]) => [id, offer.label, offer.current, reasonFor(offer)]));
          if (slot.options === options) return;
          slot.options = options;
          const before = select.value;
          select.replaceChildren();
          const prompt = add(select, "option", "Choose one.");
          prompt.value = "";
          prompt.disabled = true;
          prompt.selected = true;
          for (const [id, offer] of offers) {
            const option = add(select, "option", offer.label || id);
            option.value = id;
            option.disabled = !!reasonFor(offer);
            if (offer.current) select.value = id;
          }
          if (before && offers.has(before) && !reasonFor(offers.get(before))) select.value = before;
        };
        if (doc.activeElement !== select) fill();
        select.onblur = fill;
        return;
      }
      reconcile(node, put => {
        if ("offer" in part) {
          const names = part.offer.split(".");
          const leaf = names.pop();
          const {value, type} = valueAt(names.join("."));
          const list = type?.type === "paged" ? value?.rows : value;
          const holder = Array.isArray(list)
            ? (part.of === "current" ? list.find(row => Object.values(row).some(entry =>
              entry?.select && entry.current)) : list[0]) : list;
          put(holder?.[leaf], offerType, part.offer);
          return;
        }
        const target = part.table || part.facts || part.notes || part.of;
        const {value, type} = valueAt(target);
        if (value === undefined) return;
        const view = part.view ? {...type, shown: {...type.shown, view: part.view}} : type;
        put(value, view, target, rows(type) && commands.has(target) ? item(target)?.label : undefined);
      });
    }

    function showRaw() {
      if (!raw?.parentNode.open) return;
      const results = specs.get(key)?.privateResults ? "[withheld]" : lastResults();
      raw.textContent = JSON.stringify({sent: lastSent, results},
        (_, value) => context.staged?.(value) ? "[withheld]" : value, 2);
    }

    function build() {
      host.replaceChildren();
      families.clear();
      commands.clear();
      placements = [];
      placedPaths = new Set();
      for (const command of desc.commands) {
        const family = familyOf(command);
        family.commands.push(command);
        const button = add(family.controls, "button");
        button.type = "button";
        button.dataset.command = command.id;
        button.hidden = picker(command);
        button.addEventListener("click", event => {
          if (!allowClick(event, button)) return;
          const {request, sources, open} = resolved(command);
          if (open.length) {
            family.inputs.get(open[0])?.focus();
            return;
          }
          send(command, request, sources, command.id);
        }, {signal: listeners.signal});
        commands.set(command.id, {command, button});
      }
      for (const command of desc.commands) commands.get(command.id).button.textContent = controlText(command.id);
      const parts = [];
      const note = desc.note ? add(null, "p", desc.note, "ws-note") : null;
      if (note) parts.push(note);
      for (const family of families.values()) {
        parts.push(...family.fields.childNodes.length ? [family.fields] : [], family.controls,
          family.outcome, family.notice, family.region);
      }
      const spec = specs.get(key);
      const problems = spec ? check(spec, desc, lane) : [];
      const placed = [];
      const place = (slot, path) => {
        placements.push(slot);
        slot.family = path && familyOfPath(path);
        slot.family?.placed.add(slot.node);
      };
      for (const {button, command} of commands.values()) if (needsRow(command)) button.remove();
      if (spec && problems.length) {
        add(host, "p", "This panel's arrangement names " + problems[0] +
          ", which its commands do not have. It is drawn the default way.", "ws-warning");
      } else if (spec) {
        for (const part of present(spec, desc)) {
          if ("omit" in part) commands.get(part.omit).button.remove();
          else if ("row" in part) {
            const row = add(null, "div", null, "ws-row");
            for (const entry of part.row) {
              if ("press" in entry) row.append(commands.get(entry.press).button);
              else if ("field" in entry) {
                const found = split(entry.field, desc.commands);
                const field = familyOf(found.command).inputs.get(found.names[0]);
                if (field) row.append(field.node);
              } else {
                place({node: add(row, "span"), part: entry}, entry.offer || entry.choose);
                if (entry.offer) placedPaths.add(entry.offer);
              }
            }
            placed.push(row);
          } else if ("result" in part) {
            const owner = familyOf(desc.commands.find(command => command.id === part.result));
            if (steps.length) placed.push(owner.outcome);
            placed.push(owner.region);
          } else {
            const slot = {node: add(null, "div"), part};
            const path = part.table || part.facts || part.notes || part.of;
            place(slot, path);
            if (path) placedPaths.add(path);
            placed.push(slot.node);
          }
        }
      }
      // A part the arrangement does not place follows the placed ones, in the default order.
      for (const node of placed) host.append(node);
      for (const node of parts) if (!placed.includes(node)) host.append(node);
      const details = add(host, "details", null, "ws-raw");
      add(details, "summary", "Raw");
      raw = add(details, "pre");
      details.ontoggle = showRaw;
      for (const family of families.values()) mark(family);
      for (const slot of placements) drawPlaced(slot);
      showFields();
    }

    function openReads() {
      for (const command of desc.commands) {
        if (command.load !== "press" && lane(command.id) === "read") ask(command, command.id, "open");
      }
    }

    function unmountTimers() {
      for (const family of families.values()) {
        stopLoop(family);
        for (const made of family.inputs.values()) made.discard?.();
        win.clearTimeout(family.debounce);
      }
    }

    function releaseSlots() {
      for (const command of desc.commands) {
        if (owners.get(command.id) === instance) owners.delete(command.id);
        if (context.requests) delete context.requests[command.id];
      }
    }

    const instance = {
      key,
      hint(id) {
        const entry = commands.get(id);
        if (!entry) return null;
        if (picker(entry.command)) return "";
        if (onceFields(entry.command).length) return "Use the " + desc.title + " panel to send this.";
        const found = resolved(entry.command);
        if (found.open.length) return desc.title + ": " + needed(entry.command, found).why;
        if (hidden(entry.command)) return "Use the " + desc.title + " panel to send this.";
        return "";
      },
      focus(id) {
        const entry = commands.get(id);
        if (!entry) return false;
        const found = resolved(entry.command);
        const family = familyOf(entry.command);
        const field = found.open.length ? needed(entry.command, found).name
          : entry.command.request.find(item => ["secret", "line", "file"].includes(item.type))?.name;
        if (picker(entry.command)) family.inputs.get(entry.command.request[0].name).focus();
        else if (!entry.button.isConnected || (field && !family.inputs.has(field))) family.region.focus();
        else if (field) family.inputs.get(field).focus();
        else entry.button.focus();
        return true;
      },
      explain() {
        const table = [];
        for (const {command} of commands.values()) {
          const {sources} = resolved(command);
          for (const field of command.request) {
            const source = sources[field.name];
            table.push({control: command.id, offer: "", field: field.name, from: source.from,
              why: source.why, shadowed: (source.shadowed || []).join(" ")});
          }
        }
        for (const button of host.querySelectorAll("button[data-offer]")) {
          table.push({control: button.dataset.command, offer: button.dataset.offer, field: "",
            from: "", why: button.dataset.blocked || "", shadowed: ""});
        }
        return table;
      }
    };

    build();
    mounted.set(key, instance);
    for (const command of desc.commands) owners.set(command.id, instance);
    unhear = context.onOutcome?.(event => {
      took(event.command, event.outcome, event.stamp);
    }, (id, request) => {
      const command = declaredNow(id);
      return command && sending(command, request);
    }) || (() => {});
    unwatch = context.live?.watch?.(() => {
      for (const family of families.values()) {
        for (const made of family.inputs.values()) made.fill?.();
        mark(family);
      }
    }) || (() => {});
    function visible() {
      for (const family of families.values()) repeat(family);
    }
    doc.addEventListener("visibilitychange", visible);
    win.addEventListener("pagehide", forgetCodes);
    openReads();

    return {
      async update(next) {
        if (closed) return;
        const newer = Number.isSafeInteger(next.revision) && next.revision > revision;
        context = next;
        if (newer) {
          stopOnLeave();
          if (leave) retireResults(leave);
          revision = next.revision;
          for (const family of families.values()) for (const made of family.inputs.values()) made.retire?.();
        }
        if (next.registry?.revision && next.registry.revision !== description.registryRevision &&
            typeof context.describe === "function") {
          const fresh = await context.describe();
          if (closed) return;
          const found = fresh?.panels.find(panel => panel.name === name);
          if (found) description = fresh;
          if (found && JSON.stringify(desc) !== JSON.stringify(found)) {
            clearResults();
            unmountTimers();
            releaseSlots();
            desc = found;
            build();
            for (const command of desc.commands) owners.set(command.id, instance);
          }
        }
        for (const family of families.values()) {
          for (const made of family.inputs.values()) made.fill?.();
          mark(family);
        }
        for (const button of host.querySelectorAll("button[data-offer]")) {
          const offer = offers.get(button);
          if (offer && !button.closest(".ct-gone")) updateOffer(button, offer, button.dataset.offer);
        }
        for (const slot of placements) if (slot.part.choose) drawPlaced(slot);
        showFields();
        if (newer) {
          if (steps.length) resetSteps(steps[0][0]);
          openReads();
        }
      },
      unmount() {
        stopOnLeave();
        closed = true;
        listeners.abort();
        doc.removeEventListener("visibilitychange", visible);
        win.removeEventListener("pagehide", forgetCodes);
        win.removeEventListener("pointerdown", discardLifted, {capture: true});
        host.removeEventListener("pointerdown", press, {capture: true});
        host.removeEventListener("click", clicked);
        host.removeEventListener("keydown", remember, {capture: true});
        win.removeEventListener("keyup", keyUp, {capture: true});
        doc.removeEventListener("cancelConfirmation", cancelConfirmation);
        for (const press of presses.values()) win.clearTimeout(press.timer);
        presses.clear();
        for (const event of ends) win.removeEventListener(event, release, {capture: true});
        unmountTimers();
        waiting.clear();
        clearResults();
        unhear();
        unwatch();
        releaseSlots();
        mounted.delete(key);
        host.replaceChildren();
      }
    };
  }

  function owner(id) {
    return owners.get(id) || null;
  }

  /** Why a command cannot be sent now, for a menu row or a palette row. Empty when it can, and
   *  null when no mounted described panel owns the command. */
  function hint(id) {
    return owner(id)?.hint(id) ?? null;
  }

  /** Put the focus on a command's first open field, or its control. Sends nothing. */
  function focus(id) {
    return owner(id)?.focus(id) ?? false;
  }

  /**
   * For a developer, in the console: one row per field of each control of a mounted panel,
   * and one per offer on screen, with the command, the offer path, the field's source, its
   * reason and what it shadowed. The same facts are on the page as data- attributes.
   */
  function explain(page, panel) {
    return mounted.get(page + "/" + panel)?.explain() ?? [];
  }

  const api = Object.freeze({view, arrange, resolve, check, mounter, hint, focus, explain,
    POLLS_PER_10S,
    registered: () => ({views: [...views.keys()], arrangements: [...specs.keys()], mounted: [...mounted.keys()]})});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCPanel = api;
})(globalThis);
