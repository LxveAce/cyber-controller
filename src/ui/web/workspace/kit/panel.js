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
  const GRID_ROWS = 50;
  const GRADES = {"": "plain", "lab-only": "lab only", "illegal-tx": "illegal TX"};
  const SUFFIX_GRADES = {Lab: "lab-only", Illegal: "illegal-tx"};
  const PLAIN = new Set(["string", "integer", "number", "boolean"]);
  const NO_FILE = "Choosing a file is not available here yet.";
  const CHANGED = "Done. This panel has changed since, so the result is not shown.";

  const views = new Map();
  const specs = new Map();
  const mounted = new Map();
  const owners = new Map();
  const polls = new Set();

  /** A drawing the kit does not have. `mount(host, api)` gives `{update(value, meta), destroy()}`. */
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
    specs.set(key, Object.freeze({parts: Object.freeze([...spec.parts])}));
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
  function resolve(command, offer, edits, carried) {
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
      if (offer && Object.hasOwn(offer.fixed, name)) from("fixed", offer.fixed[name], offer.path);
      if (Object.hasOwn(edits, name)) from("edit", edits[name], "field " + name);
      if (carried && Object.hasOwn(carried.fixed, name)) {
        from("carried", carried.fixed[name], carried.path + " at display revision " + carried.revision);
      }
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

  /**
   * Pure. The parts of an arrangement the description of `panel` does not have, each named.
   * Empty when every part can be placed.
   */
  function check(spec, panel) {
    const problems = [];
    const commands = panel.commands;
    const result = path => {
      const found = split(path, commands);
      return found && typeAt(found.command.result, found.names);
    };
    for (const part of spec?.parts || []) {
      const name = JSON.stringify(part, (key, value) => typeof value === "function" ? "text" : value);
      const bad = () => problems.push(name);
      if (!part || typeof part !== "object") bad();
      else if ("row" in part) {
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
    const offerButtons = [];
    let viewsOpen = [];
    // Orders edits and sends. Two of them can share a millisecond, so no clock is read.
    let ticks = 0;
    const tick = () => ++ticks;
    // The tick of each family's last edit. It outlives the family, which a new description
    // replaces while a send may still be on its way.
    const edited = new Map();
    // Where a person is in each long table, kept when another result redraws the panel.
    const pages = new Map();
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
      return ["secret", "line"].includes(field.type) && typeof value === "string"
        ? "[" + value.length + " characters]" : value;
    }

    function maskRequest(command, request) {
      if (!request) return request;
      const shown = {};
      for (const field of command.request) {
        if (Object.hasOwn(request, field.name)) shown[field.name] = masked(field, request[field.name]);
      }
      return shown;
    }

    // Inputs, by the field's type. Each gives {node, read(), clear(), focus(), boards()}.
    // read() is the edit, or undefined while the field has none. `blocked` says why nothing a
    // person does here can fill the field.
    function input(field, path, family) {
      const made = makeInput(field, path, family);
      if (field.unit) add(made.node, "span", field.unit);
      return made;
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
          return unavailable(NO_FILE);
        case "line":
        case "text": {
          const text = control("input", "text");
          text.autocomplete = "off";
          if (field.high != null) text.maxLength = field.high;
          return {node: wrap, read: () => text.value === "" ? undefined : text.value, clear() {},
            focus: () => text.focus()};
        }
        case "secret": {
          const text = control("input", "password");
          text.autocomplete = "off";
          return {node: wrap, read: () => text.value === "" ? undefined : text.value,
            clear() { text.value = ""; }, focus: () => text.focus()};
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
              add(option, "span", choice === "" ? "plain" : words(choice));
              return radio;
            });
            return {node: set, read: () => radios.find(radio => radio.checked)?.value,
              clear() {}, focus: () => (radios[0] || set).focus()};
          }
          const select = control("select");
          add(select, "option", field.missing).value = "\u0000";
          for (const choice of choices) add(select, "option", words(choice)).value = choice;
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
            read() {
              if (number.value === "") return undefined;
              const value = Number(number.value);
              return Number.isFinite(value) ? value : undefined;
            }};
        }
        case "list": {
          if (of?.type === "file") return unavailable(NO_FILE);
          if (of?.type === "choice") return checklist(of.choices || [], choice => words(choice));
          if (of?.type === "board") {
            const list = checklist(boards().map(board => board.port), port => port);
            return {...list, fill: () => list.refill(boards().map(board => board.port)), boards: true};
          }
          const text = control("input", "text");
          text.placeholder = "Separate with commas";
          return {node: wrap, focus: () => text.focus(), clear() {},
            read() {
              if (text.value.trim() === "") return [];
              const parts = text.value.split(",").map(part => part.trim());
              return ["integer", "number"].includes(of?.type) ? parts.map(Number) : parts;
            }};
        }
        case "record": {
          const set = add(null, "fieldset", null, "ws-field");
          set.dataset.field = path;
          add(set, "legend", label);
          const inner = (Array.isArray(of) ? of : []).map(sub => [sub, input(sub, path + "." + sub.name, family)]);
          for (const [sub, part] of inner) if (!sub.hidden) set.append(part.node);
          return {node: set, inner,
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
          result: null, timer: null, poll: null, debounce: null,
          fields: add(null, "div", null, "ws-fields"), controls: add(null, "div", null, "ws-controls"),
          outcome: add(null, "p"), region: add(null, "div", null, "ws-described-result"),
          placed: new Set()};
        family.outcome.setAttribute("aria-live", "polite");
        family.region.dataset.result = command.family;
        family.fields.dataset.family = command.family;
        family.controls.dataset.family = command.family;
        family.outcome.dataset.family = command.family;
        for (const field of command.request) {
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
      const found = {};
      for (const [name, made] of family.inputs) {
        const value = made.read();
        if (value !== undefined) found[name] = value;
      }
      return found;
    }

    function resolved(command, offer = null) {
      const family = familyOf(command);
      const found = resolve(command, offer, edits(family), family.carried);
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

    const hidden = command => command.request.some(field => ["secret", "line"].includes(field.type));

    function gradeWords(command) {
      const family = familyOf(command);
      if (family.commands.length < 2) return "";
      const suffix = command.id.slice(command.family.length);
      return GRADES[SUFFIX_GRADES[suffix] ?? ""];
    }

    function controlText(command) {
      const found = item(command.id);
      const parts = [found?.label || words(command.id)];
      if (found && found.confirmation === "required") parts.push(found.dangerClass.join(" + "));
      const grade = gradeWords(command);
      if (grade) parts.push(grade);
      return parts.join(" · ");
    }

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
        if (!open.length && !hidden(command)) slots[command.id] = structuredClone(request);
        else delete slots[command.id];
      }
    }

    function edit(family) {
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
        family.debounce = win.setTimeout(() => ask(command, command.id), EDIT_DELAY_MS);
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
          node.style.opacity = "0.5";
        } else {
          delete node.dataset.stale;
          node.style.opacity = "";
        }
        for (const control of node.querySelectorAll("[data-offer]")) {
          control.disabled = old || !!control.dataset.blocked;
        }
      }
    }

    // A read asks with what resolve gives now. An act goes only from a press.
    async function ask(command, op, offer = null) {
      if (closed) return;
      const {request, sources, open} = resolved(command, offer);
      if (open.length) return;
      await send(command, request, sources, op);
    }

    async function send(command, request, sources, op) {
      const family = familyOf(command);
      const sent = sending(command, request);
      lastSent = {command: command.id, op, request: maskRequest(command, request), sources};
      showRaw();
      const button = commands.get(command.id)?.button;
      button?.setAttribute("aria-busy", "true");
      for (const made of family.inputs.values()) made.clear();
      let outcome;
      try {
        outcome = await context.send(command.id, request, op);
      } finally {
        button?.removeAttribute("aria-busy");
        const now = declaredNow(command.id);
        if (now) mark(familyOf(now));
      }
      took(command.id, outcome, sent);
    }

    // What a reply is judged by when it lands: when it was asked for, the result the command
    // declared then, and the request. The request may hold a secret, so it is never drawn.
    function sending(command, request) {
      return {at: tick(), declared: JSON.stringify(command.result),
        request: JSON.stringify(command.request.map(field => request?.[field.name] ?? null))};
    }

    // A reply can land after the panel was closed, or drawn again from a description that has
    // the command changed or no longer has it.
    function declaredNow(id) {
      return closed ? null : commands.get(id)?.command;
    }

    function took(id, outcome, sent) {
      const command = declaredNow(id);
      if (!command || !outcome) return;
      const family = familyOf(command);
      const place = family.outcome;
      if (outcome.state === "lost") return;
      place.className = "";
      if (outcome.state === "refused") {
        stopPoll(family);
        place.className = "ws-warning";
        place.textContent = "Refused. " + outcome.reason;
        if (outcome.field) {
          const name = outcome.field.split(".")[0];
          const made = family.inputs.get(name);
          const node = made && (made.node.querySelector(`[data-field="${CSS.escape(outcome.field)}"]`) ||
            made.node.querySelector("[data-field]") || made.node);
          if (node) {
            node.setAttribute("aria-invalid", "true");
            (node.focus ? node : made).focus();
          }
        }
        return;
      }
      if (outcome.state === "unknown") {
        place.className = "ws-warning";
        place.textContent = "State unknown. Check the log before trying again.";
        return;
      }
      if (sent?.declared !== JSON.stringify(command.result)) {
        place.textContent = CHANGED;
        return;
      }
      place.textContent = "Done.";
      const result = family.result = {value: outcome.result, command: command.id, sent, expired: false};
      redrawAll();
      follow(outcome.result, command.result, command.id, command);
      if (typeof outcome.again === "number" && lane(command.id) === "read") poll(family, command, outcome.again);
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
        if (value.how === "poll" && lane(target.id) === "read" && !family.poll &&
            target.family !== from.family) ask(target, path + ".follow");
        return;
      }
      if (type.type === "record") {
        for (const field of type.fields) follow(value[field.name], field.of, path + "." + field.name, from);
      }
    }

    function stopPoll(family) {
      win.clearTimeout(family.timer);
      family.timer = null;
      if (family.poll) polls.delete(family.poll);
      family.poll = null;
    }

    function poll(family, command, seconds) {
      stopPoll(family);
      family.poll = {seconds: Math.max(MIN_AGAIN_S, seconds), command};
      polls.add(family.poll);
      schedule(family);
    }

    function schedule(family) {
      const current = family.poll;
      if (!current || closed || doc.visibilityState === "hidden") return;
      family.timer = win.setTimeout(() => {
        family.timer = null;
        if (family.poll === current) ask(current.command, current.command.id);
      }, current.seconds * stretch() * 1000);
    }

    function takeOffer(offer, path) {
      const target = split(offer.$offer, desc.commands)?.command;
      if (!target || target.id !== offer.$offer) return;
      const family = familyOf(target);
      if (offer.select) {
        family.carried = {fixed: offer.fixed, path, revision};
        mark(family);
        stale(family);
        if (lane(target.id) === "read") ask(target, path);
        redrawAll();
        return;
      }
      const found = resolved(target, {fixed: offer.fixed, path});
      const {request, sources, open} = found;
      if (open.length) {
        const {name, why} = needed(target, found);
        family.outcome.className = "ws-warning";
        family.outcome.textContent = why;
        family.inputs.get(name)?.focus();
        return;
      }
      send(target, request, sources, path);
    }

    function familyOfPath(path) {
      const found = split(path, desc.commands);
      return found ? familyOf(found.command) : null;
    }

    function offerButton(offer, path) {
      const target = desc.commands.find(command => command.id === offer.$offer);
      const button = add(null, "button");
      button.type = "button";
      const label = offer.label || item(offer.$offer)?.label || words(offer.$offer);
      button.textContent = label + " · " + (GRADES[offer.grade] ?? offer.grade);
      button.dataset.command = offer.$offer;
      button.dataset.offer = path;
      if (target) {
        const {open} = resolved(target, {fixed: offer.fixed, path});
        button.dataset.open = open.join(" ");
      }
      const blocked = offer.blocked || (target ? "" : "This press belongs to another panel.");
      if (blocked) {
        button.dataset.blocked = blocked;
        button.disabled = true;
        button.title = blocked;
      }
      if (offer.select && offer.current) button.setAttribute("aria-pressed", "true");
      button.addEventListener("click", () => takeOffer(offer, path), {signal: listeners.signal});
      offerButtons.push(button);
      return button;
    }

    function emptyList(type, path, parent, title) {
      const box = add(parent, "div");
      box.dataset.path = path;
      add(box, "span", title);
      add(box, "p", type.shown?.empty || "None.", "ws-empty");
    }

    // One value, the default way, or by its registered view.
    function drawValue(value, type, path, parent, label) {
      const shown = type?.shown || {};
      if (shown.hidden) return;
      const title = label || shown.label || "";
      if (shown.view) {
        const box = add(parent, "div", null, "ws-view");
        box.dataset.path = path;
        const mount = views.get(shown.view);
        if (!mount) {
          box.className = "ws-warning";
          box.textContent = "No view named " + shown.view + " is loaded. " + title + " is shown in Raw.";
          return;
        }
        const released = [];
        const api = viewApi(box, released);
        try {
          const instance = mount(box, api);
          instance.update(value, {live: true, displayRevision: revision});
          viewsOpen.push({instance, released});
        } catch (error) {
          win.console.error("View failed.", shown.view, error);
          box.className = "ws-warning";
          box.textContent = "The view " + shown.view + " failed. " + title + " is shown in Raw.";
        }
        return;
      }
      // Only a list drawn in pages puts its entry back. One that shrank opens anew if it grows.
      const seen = pages.get(path);
      pages.delete(path);
      if (value === null || value === undefined) {
        const fact = add(parent, "div", null, "ws-fact");
        fact.dataset.path = path;
        add(fact, "span", title);
        add(fact, "span", shown.empty || "None.");
        return;
      }
      switch (type?.type) {
        case "offer":
          parent.append(offerButton(value, path));
          return;
        case "run": {
          const run = add(parent, "div", null, "ws-run");
          run.dataset.path = path;
          add(run, "span", title + ": " + value.state);
          if (value.stop) run.append(offerButton(value.stop, path + ".stop"));
          return;
        }
        case "paged":
          if (value.rows?.length) table(value.rows, type.of, path, parent, title, seen, value);
          else emptyList(type, path, parent, title);
          if (value.next) parent.append(offerButton(value.next, path + ".next"));
          return;
        case "list":
          if (!value.length) {
            emptyList(type, path, parent, title);
            return;
          }
          if (type.of?.type === "record") {
            table(value, type.of, path, parent, title, seen);
            return;
          }
          if (type.of?.type === "string") {
            const list = add(parent, "ul", null, type.shown?.tone ? "ws-" + type.shown.tone : "");
            list.dataset.path = path;
            list.setAttribute("aria-label", title);
            for (const line of value) add(list, "li", String(line));
            return;
          }
          {
            const box = add(parent, "div");
            box.dataset.path = path;
            add(box, "span", title);
            value.forEach((entry, index) => drawValue(entry, type.of, path + "." + index, box));
          }
          return;
        case "record": {
          const section = add(parent, "section", null, "ws-record");
          section.dataset.path = path;
          if (title) add(section, "h3", title);
          for (const field of type.fields) {
            const at = path + "." + field.name;
            if (placedPaths.has(at)) continue;
            drawValue(value[field.name], field.of, at, section);
          }
          return;
        }
      }
      const fact = add(parent, "div", null, "ws-fact");
      fact.dataset.path = path;
      add(fact, "span", title);
      if (typeof value === "number" && shown.low != null && shown.high != null) {
        const meter = add(fact, "meter");
        meter.min = shown.low;
        meter.max = shown.high;
        meter.value = value;
        meter.setAttribute("aria-label", title);
      }
      add(fact, "output", typeof value === "boolean" ? (value ? "Yes" : "No") : String(value));
      if (shown.unit) add(fact, "span", shown.unit);
    }

    // Rows of plain values, when there are many, are the kit grid's. It draws nothing else, so
    // rows that hold a press, a list or a drawing stay in a plain table, a page at a time.
    // *seen* is the list's entry in pages, and *paged* the value when the app itself gives the
    // list in parts.
    function table(list, type, path, parent, title, seen, paged = null) {
      const fields = (type?.fields || []).filter(field => field.name !== "id" && !field.of?.shown?.hidden);
      const keyed = list.every(row => row && Object.hasOwn(row, "id"));
      const box = add(parent, "div", null, "table-scroll");
      box.dataset.path = path;
      const plain = fields.every(field => PLAIN.has(field.of?.type) && !field.of.shown?.view);
      if (plain && root.CCGrid && (paged || list.length > GRID_ROWS)) {
        const rowsOf = list.map((row, index) => ({"#": keyed ? row.id : index + 1,
          ...Object.fromEntries(fields.map(field => [field.name, row[field.name]]))}));
        const view = root.CCGrid.mount(box, {documentId: context.documentId, table: key + "/" + path,
          schemaVersion: 1, rowKey: "#", revision,
          fields: [{id: "#", label: "#", unit: null, cardinality: "one", nullable: true, pinned: true,
            type: keyed ? "string" : "number"},
          ...fields.map(field => ({id: field.name, label: field.of?.shown?.label || words(field.name),
            unit: field.of?.shown?.unit || null, cardinality: "one", nullable: true, pinned: false,
            type: ["integer", "number"].includes(field.of?.type) ? "number"
              : field.of?.type === "boolean" ? "boolean" : "string"}))],
          label: title, density: doc.body.dataset.density, post: local(rowsOf), emit: () => {}});
        viewsOpen.push({instance: view, released: []});
        return;
      }
      const drawn = add(box, "table");
      drawn.createCaption().textContent = title + " · " + list.length +
        (paged?.total > list.length ? " of " + paged.total : "");
      const head = drawn.createTHead().insertRow();
      for (const field of fields) add(head, "th", field.of?.shown?.label || words(field.name)).scope = "col";
      const body = drawn.createTBody();
      const selectOf = row => fields.find(field => field.of?.type === "offer" && row[field.name]?.select);
      const drawRow = (row, index) => {
        const tr = body.insertRow();
        const rowPath = path + "." + (keyed ? row.id : index);
        tr.dataset.path = rowPath;
        const select = selectOf(row);
        if (select) {
          tr.setAttribute("aria-selected", String(!!row[select.name].current));
          if (row[select.name].current) tr.dataset.current = "true";
        }
        for (const field of fields) {
          const cell = tr.insertCell();
          const value = row[field.name];
          if (field.of?.type === "offer") {
            if (value) cell.append(offerButton(value, path + "." + field.name));
          } else if (field.of?.shown?.view) {
            drawValue(value, field.of, rowPath + "." + field.name, cell);
          } else if (value === null || value === undefined) {
            cell.textContent = field.of?.shown?.empty || "";
          } else if (typeof value === "object") {
            drawValue(value, field.of, rowPath + "." + field.name, cell, " ");
          } else {
            cell.textContent = (typeof value === "boolean" ? (value ? "Yes" : "No") : String(value)) +
              (field.of?.shown?.unit ? " " + field.of.shown.unit : "");
          }
        }
      };
      if (list.length <= GRID_ROWS) {
        list.forEach(drawRow);
        return;
      }
      // Opens on the page of the current row, and again when another row becomes the current
      // one. Otherwise the person stays on the page they turned to, unless another request
      // gave another part of the list.
      const at = list.findIndex(row => row[selectOf(row)?.name]?.current);
      const current = at < 0 ? null : keyed ? list[at].id : at;
      const part = paged ? familyOfPath(path)?.result?.sent.request : null;
      const kept = seen && seen.part === part && (current === null || seen.current === current);
      const last = Math.floor((list.length - 1) / GRID_ROWS) * GRID_ROWS;
      const pager = add(box, "div", null, "ws-pager");
      pager.setAttribute("role", "group");
      pager.setAttribute("aria-label", (title.trim() || "Table") + " pages");
      const previous = add(pager, "button", "Previous");
      const where = add(pager, "span");
      where.setAttribute("aria-live", "polite");
      const next = add(pager, "button", "Next");
      let opened = [];
      const turn = start => {
        pages.set(path, {start, current, part});
        closeViews(opened);
        const before = viewsOpen.length;
        body.replaceChildren();
        list.slice(start, start + GRID_ROWS).forEach((row, index) => drawRow(row, start + index));
        opened = viewsOpen.slice(before);
        where.textContent = (start + 1) + " to " + Math.min(start + GRID_ROWS, list.length) + " of " + list.length;
        previous.disabled = start === 0;
        next.disabled = start === last;
      };
      for (const [button, step, other] of [[previous, -GRID_ROWS, next], [next, GRID_ROWS, previous]]) {
        button.type = "button";
        button.addEventListener("click", () => {
          turn(pages.get(path).start + step);
          if (button.disabled) other.focus();
          const family = familyOfPath(path);
          if (family) stale(family);
        }, {signal: listeners.signal});
      }
      turn(kept ? Math.min(seen.start, last) : Math.floor(Math.max(at, 0) / GRID_ROWS) * GRID_ROWS);
    }

    // Rows held in the panel, sorted and paged for the kit grid.
    function local(list) {
      return async (url, request) => {
        const order = request.sort?.[0];
        const sorted = !order ? list : list.slice().sort((a, b) => {
          const x = a[order.id];
          const y = b[order.id];
          const compared = x == null ? 1 : y == null ? -1 : typeof x === "number" && typeof y === "number"
            ? x - y : String(x).localeCompare(String(y), undefined, {numeric: true});
          return order.direction === "desc" ? -compared : compared;
        });
        const start = Number(request.cursor) || 0;
        const part = sorted.slice(start, start + request.limit);
        return {revision: request.revision, valid: true, page: part, matched: list.length,
          total: list.length, nextCursor: start + part.length < list.length ? String(start + part.length) : null};
      };
    }

    function viewApi(box, released) {
      return Object.freeze({
        el(tag, props = {}) {
          const node = doc.createElement(tag);
          for (const [name, value] of Object.entries(props)) {
            if (/^(inner|outer)HTML$/i.test(name) || /^on/i.test(name)) {
              throw new TypeError("A view sets no markup and no handler through el: " + name);
            }
            if (name in node) node[name] = value;
            else node.setAttribute(name, value);
          }
          return node;
        },
        control: offer => offerButton(offer, box.dataset.path + ".offer"),
        render(value, type) {
          const holder = doc.createElement("div");
          drawValue(value, type, box.dataset.path, holder);
          return holder;
        },
        release(fn) {
          if (typeof fn === "function") released.push(fn);
        }
      });
    }

    function closeViews(closing = viewsOpen) {
      const open = viewsOpen.filter(entry => closing.includes(entry));
      viewsOpen = viewsOpen.filter(entry => !open.includes(entry));
      for (const {instance, released} of open) {
        try { instance.destroy(); }
        catch (error) { win.console.error("View cleanup failed.", error); }
        for (const fn of released) {
          try { fn(); }
          catch (error) { win.console.error("View cleanup failed.", error); }
        }
      }
    }

    // What an arrangement places outside its command's region, and the result paths that are
    // then not drawn there again. A choice or one offer of a list does not stand for the list.
    let placements = [];
    let placedPaths = new Set();

    // The renderer redraws results whole: each command's region and each placed part.
    function redrawAll() {
      offerButtons.length = 0;
      closeViews();
      for (const family of families.values()) {
        family.region.replaceChildren();
        const result = family.result;
        if (!result) continue;
        const command = desc.commands.find(entry => entry.id === result.command);
        drawValue(result.value, command.result, result.command, family.region, " ");
      }
      for (const slot of placements) drawPlaced(slot);
      for (const family of families.values()) stale(family);
      showRaw();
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
      slot.node.replaceChildren();
      const part = slot.part;
      if ("text" in part) {
        let text = "";
        try { text = String(part.text(Object.freeze(lastResults())) ?? ""); }
        catch (error) { win.console.error("Arrangement text failed.", error); }
        slot.node.textContent = text;
        return;
      }
      if ("choose" in part) {
        const {value} = valueAt(part.choose);
        const label = add(slot.node, "label");
        add(label, "span", part.label || words(part.choose.split(".").pop()));
        const select = add(label, "select");
        select.dataset.offer = part.choose + "." + part.by;
        add(select, "option", "Choose one.").value = "";
        (value || []).forEach((row, index) => {
          const offer = row?.[part.by];
          if (!offer) return;
          const option = add(select, "option", offer.label || String(row.id ?? index + 1));
          option.value = String(index);
          if (offer.current) select.value = String(index);
        });
        select.addEventListener("change", () => {
          const offer = value?.[Number(select.value)]?.[part.by];
          if (offer) takeOffer(offer, part.choose + "." + part.by);
        }, {signal: listeners.signal});
        return;
      }
      if ("offer" in part) {
        const names = part.offer.split(".");
        const leaf = names.pop();
        const {value} = valueAt(names.join("."));
        const holder = Array.isArray(value)
          ? (part.of === "current" ? value.find(row => Object.values(row || {}).some(entry =>
            entry?.select && entry.current)) : value[0])
          : value;
        const offer = holder?.[leaf];
        if (offer) slot.node.append(offerButton(offer, part.offer));
        return;
      }
      const target = part.table || part.facts || part.notes || part.of;
      const {value, type} = valueAt(target);
      if (value === undefined) return;
      if (part.view) drawValue(value, {...type, shown: {...type.shown, view: part.view}}, target, slot.node);
      else drawValue(value, type, target, slot.node, " ");
    }

    function showRaw() {
      if (!raw) return;
      raw.textContent = JSON.stringify({sent: lastSent, results: lastResults()}, null, 2);
    }

    function build() {
      host.replaceChildren();
      families.clear();
      commands.clear();
      pages.clear();
      placements = [];
      placedPaths = new Set();
      for (const command of desc.commands) {
        const family = familyOf(command);
        family.commands.push(command);
        const button = add(family.controls, "button");
        button.type = "button";
        button.dataset.command = command.id;
        button.addEventListener("click", () => {
          const {request, sources, open} = resolved(command);
          if (open.length) {
            family.inputs.get(open[0])?.focus();
            return;
          }
          send(command, request, sources, command.id);
        }, {signal: listeners.signal});
        commands.set(command.id, {command, button});
      }
      for (const command of desc.commands) commands.get(command.id).button.textContent = controlText(command);
      const parts = [];
      const note = desc.note ? add(null, "p", desc.note, "ws-note") : null;
      if (note) parts.push(note);
      for (const family of families.values()) {
        parts.push(...family.fields.childNodes.length ? [family.fields] : [], family.controls,
          family.outcome, family.region);
      }
      const spec = specs.get(key);
      const problems = spec ? check(spec, desc) : [];
      const placed = [];
      const place = (slot, path) => {
        placements.push(slot);
        if (path) familyOfPath(path)?.placed.add(slot.node);
      };
      if (spec && problems.length) {
        add(host, "p", "This panel's arrangement names " + problems[0] +
          ", which its commands do not have. It is drawn the default way.", "ws-warning");
      } else if (spec) {
        for (const part of spec.parts) {
          if ("row" in part) {
            const row = add(null, "div", null, "ws-row");
            for (const entry of part.row) {
              if ("press" in entry) row.append(commands.get(entry.press).button);
              else if ("field" in entry) {
                const found = split(entry.field, desc.commands);
                const field = familyOf(found.command).inputs.get(found.names[0]);
                if (field) row.append(field.node);
              } else {
                place({node: add(row, "span"), part: entry}, entry.offer || entry.choose);
              }
            }
            placed.push(row);
          } else if ("result" in part) {
            placed.push(familyOf(desc.commands.find(command => command.id === part.result)).region);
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
      for (const family of families.values()) mark(family);
      redrawAll();
    }

    function openReads() {
      for (const command of desc.commands) {
        if (command.load !== "press" && lane(command.id) === "read") ask(command, command.id);
      }
    }

    function unmountTimers() {
      for (const family of families.values()) {
        stopPoll(family);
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
          : entry.command.request.find(item => ["secret", "line"].includes(item.type))?.name;
        if (field && family.inputs.has(field)) family.inputs.get(field).focus();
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
        for (const button of offerButtons) {
          if (!button.isConnected) continue;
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
    doc.addEventListener("visibilitychange", () => {
      for (const family of families.values()) {
        if (doc.visibilityState === "hidden") {
          win.clearTimeout(family.timer);
          family.timer = null;
        } else if (family.poll && !family.timer) schedule(family);
      }
    }, {signal: listeners.signal});
    openReads();

    return {
      async update(next) {
        if (closed) return;
        const newer = Number.isSafeInteger(next.revision) && next.revision > revision;
        context = next;
        if (newer) revision = next.revision;
        if (next.registry?.revision && next.registry.revision !== description.registryRevision &&
            typeof context.describe === "function") {
          const fresh = await context.describe();
          if (closed) return;
          const found = fresh?.panels.find(panel => panel.name === name);
          if (found) {
            description = fresh;
            unmountTimers();
            releaseSlots();
            desc = found;
            build();
            for (const command of desc.commands) owners.set(command.id, instance);
          }
        }
        for (const family of families.values()) mark(family);
        if (newer) openReads();
      },
      unmount() {
        closed = true;
        listeners.abort();
        unmountTimers();
        closeViews();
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
