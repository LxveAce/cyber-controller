(function (root) {
  "use strict";

  const LIMITS = Object.freeze({name: 64, description: 512, steps: 128, command: 256,
    expected_response: 256, delay_ms: 3600000});
  // The door for commands takes 65,536 bytes. The rest of the request needs the difference.
  const MAX_BYTES = 65000;
  const FIELDS = Object.freeze([["command", "Command"], ["delay_ms", "Wait (ms)"],
    ["expected_response", "Expect in reply"]]);

  const step = () => ({command: "", delay_ms: 0, expected_response: ""});
  const blank = () => ({name: "", description: "", device_protocol: "", steps: [step()]});
  // The app counts characters, and a script counts an emoji as two.
  const long = (text, limit) => [...text].length > limit;
  // What a draft says, whatever order its fields came in.
  const text = macro => JSON.stringify([macro.name, macro.description, macro.device_protocol,
    macro.steps.map(item => FIELDS.map(([name]) => item[name]))]);
  const squash = name => name.toLowerCase().replace(/[\s_-]/g, "");

  // The names in {{…}}, in the order they first appear.
  function placeholders(steps) {
    return [...new Set(steps.flatMap(item =>
      [...item.command.matchAll(/\{\{([\p{L}\p{N}_]+)\}\}/gu)].map(match => match[1])))];
  }

  // What to change before the draft can be saved, with the step and field it is about.
  function problem(draft) {
    const at = (words, field, index) => ({words, field, index});
    if (!draft.name.trim()) return at("Enter a name.", "name");
    if (long(draft.name.trim(), LIMITS.name)) return at("A name can be at most 64 characters.", "name");
    if (long(draft.description, LIMITS.description)) {
      return at("A description can be at most 512 characters.", "description");
    }
    for (const [index, item] of draft.steps.entries()) {
      const wrong = (words, field) => at("Step " + (index + 1) + ": " + words, field, index);
      if (!item.command.trim()) return wrong("Enter a command.", "command");
      if (long(item.command, LIMITS.command)) return wrong("A command can be at most 256 characters.", "command");
      if (!Number.isInteger(item.delay_ms) || item.delay_ms < 0 || item.delay_ms > LIMITS.delay_ms) {
        return wrong("Wait must be a whole number from 0 to 3,600,000 ms.", "delay_ms");
      }
      if (long(item.expected_response, LIMITS.expected_response)) {
        return wrong("An expected reply can be at most 256 characters.", "expected_response");
      }
    }
    if (new TextEncoder().encode(JSON.stringify(draft)).length > MAX_BYTES) {
      return at("This macro is too large to save from this page. Shorten it or split it in two.");
    }
    return null;
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const life = new AbortController();
    const {signal} = life;
    let state = initial;
    let firmwares = [];
    let draft = blank();
    // The saved macro the draft came from, or null for one that was never saved. While the
    // stored copy of the save that made its revision is still to be read, `sent` is what the
    // draft said when that save went; otherwise it is null.
    let origin = null;
    // What the file at that revision says, or for a draft never saved what it said when it came
    // here. null while that is not known.
    let file = text(draft);
    // The draft a save is out for. One save at a time.
    let out = null;

    function add(parent, tag, text = "", className = "") {
      const node = parent.appendChild(doc.createElement(tag));
      node.textContent = text;
      if (className) node.className = className;
      return node;
    }
    function press(parent, label, act) {
      const button = add(parent, "button", label);
      button.type = "button";
      button.onclick = act;
      return button;
    }
    function field(parent, label, tag) {
      const box = add(parent, "label");
      add(box, "span", label);
      return add(box, tag);
    }

    const page = add(host, "section", "", "mc-editor");
    const title = add(page, "h2", "Editor");
    title.id = "macro-editor-title";
    title.tabIndex = -1;
    page.setAttribute("aria-labelledby", title.id);
    const top = add(page, "div", "", "mc-row");
    press(top, "New macro", () => take(null));
    const about = add(top, "span", "", "ws-secondary");
    const ask = add(page, "div", "", "mc-ask");
    ask.hidden = true;
    ask.setAttribute("role", "group");
    ask.setAttribute("aria-label", "Unsaved changes");
    const asked = add(ask, "p");
    const answers = add(ask, "div", "", "mc-row");
    const drop = press(answers, "Discard changes");
    press(answers, "Keep editing", () => {
      ask.hidden = true;
      title.focus();
    });
    const notes = add(page, "div");

    const facts = add(page, "div", "", "mc-facts");
    const inputs = {
      name: field(facts, "Name", "input"),
      device_protocol: field(facts, "Firmware", "select"),
      description: field(facts, "Description", "textarea")
    };
    inputs.description.rows = 2;
    add(page, "h3", "Steps");
    const list = add(page, "ol", "", "mc-steps");
    const more = add(page, "div", "", "mc-row");
    const adder = press(more, "Add step", () => insert(draft.steps.length));
    const asks = add(more, "span", "", "ws-secondary");
    add(page, "p", "Wait is the pause before a step is sent. Expect in reply is optional: a pattern " +
      "the board's answer must contain within two seconds, or the macro stops at that step.",
    "ws-secondary");
    const bottom = add(page, "div", "", "mc-row");
    const buttons = {
      "macros.save": press(bottom, "Save", () => save("macros.save")),
      "macros.copy": press(bottom, "Save as new", () => save("macros.copy"))
    };
    const status = add(page, "p", "", "mc-status");
    status.setAttribute("role", "status");

    // While a save is out nothing typed is known to match the file, whatever it said before.
    const dirty = () => out === draft || file === null || text(draft) !== file;

    function say(words, wrong = false) {
      status.textContent = words;
      status.classList.toggle("ws-danger", wrong);
    }

    function enable() {
      const reasons = Object.keys(buttons).map(id => {
        const reason = state.registry.reason(id, state);
        buttons[id].disabled = !!out || !!reason;
        buttons[id].title = reason || "";
        return reason;
      });
      adder.disabled = draft.steps.length >= LIMITS.steps;
      for (const button of list.querySelectorAll("[data-insert]")) button.disabled = adder.disabled;
      return reasons.find(Boolean);
    }

    function tell() {
      about.textContent = (origin ? "Opened: " + origin.name : "Not saved yet") +
        (dirty() ? " · Unsaved changes" : "");
      const names = placeholders(draft.steps);
      asks.textContent = names.length ? "Asks for " + names.join(", ") + " when it is played." : "";
    }

    function edited(input) {
      input.removeAttribute("aria-invalid");
      say("");
      tell();
    }

    function drawFirmwares() {
      const select = inputs.device_protocol;
      const now = draft.device_protocol;
      const known = firmwares.find(item => squash(item.name) === squash(now));
      select.replaceChildren();
      add(select, "option", "Any firmware").value = "";
      for (const item of firmwares) {
        add(select, "option", item.label).value = item === known ? now : item.name;
      }
      // A macro from a file or an older version can name a firmware this app does not list.
      if (now && !known) add(select, "option", now).value = now;
      select.value = now;
    }

    function drawSteps() {
      list.replaceChildren();
      draft.steps.forEach((item, index) => {
        const row = add(list, "li");
        const box = add(row, "fieldset");
        add(box, "legend", "Step " + (index + 1));
        for (const [name, label] of FIELDS) {
          const input = field(box, label, "input");
          input.name = name;
          input.value = item[name];
          input.autocomplete = "off";
          input.spellcheck = false;
          if (name === "delay_ms") {
            input.type = "number";
            input.min = 0;
            input.max = LIMITS.delay_ms;
          }
          input.oninput = () => {
            // An empty number field reads as 0, which would hide what was typed wrong.
            item[name] = name !== "delay_ms" ? input.value : input.value === "" ? null : Number(input.value);
            edited(input);
          };
        }
        const acts = add(box, "div", "", "mc-row");
        press(acts, "Up", () => move(index, index - 1)).disabled = !index;
        press(acts, "Down", () => move(index, index + 1)).disabled = index === draft.steps.length - 1;
        press(acts, "Insert below", () => insert(index + 1)).dataset.insert = "";
        press(acts, "Remove", () => {
          draft.steps.splice(index, 1);
          redraw(Math.min(index, draft.steps.length - 1));
        }).disabled = draft.steps.length === 1;
      });
      enable();
    }

    const control = (index, name) => list.children[index].querySelector("[name=" + name + "]");

    function redraw(index) {
      drawSteps();
      edited(control(index, "command"));
      control(index, "command").focus();
    }

    function insert(index) {
      if (draft.steps.length >= LIMITS.steps) return;
      draft.steps.splice(index, 0, step());
      redraw(index);
    }

    function move(from, to) {
      draft.steps.splice(to, 0, ...draft.steps.splice(from, 1));
      redraw(to);
    }

    function draw() {
      ask.hidden = true;
      inputs.name.value = draft.name;
      inputs.description.value = draft.description;
      for (const input of Object.values(inputs)) input.removeAttribute("aria-invalid");
      drawFirmwares();
      drawSteps();
      tell();
    }

    // *next* is a macro the library read, or null for an empty one.
    function take(next, sure = false) {
      if (dirty() && !sure) {
        asked.textContent = "The editor has changes that are not saved. Discard them and " +
          (!next ? "start a new macro?" : next.name ? "edit “" + next.name + "”?" : "edit the recording?");
        ask.hidden = false;
        drop.onclick = () => take(next, true);
        drop.focus();
        return;
      }
      const {entry = null, revision = null, notes: words = [], reading, ...macro} = next || blank();
      draft = structuredClone(macro);
      origin = entry && {entry, revision, name: draft.name, sent: null};
      // What came from a file or a recording is lost if it is left, so it counts as unsaved.
      file = next && !entry ? null : text(draft);
      notes.replaceChildren();
      for (const note of words) add(notes, "p", note, "ws-warning");
      say("");
      draw();
      if (next) title.focus();
      else inputs.name.focus();
    }

    // The stored copy of a save, read back. It speaks for one revision: after another save, or
    // with another macro in the editor, it says nothing about the file now.
    function stored({entry, revision, notes: words, reading, ...macro}) {
      if (!origin || origin.sent === null) return;
      if (origin.entry !== entry || origin.revision !== revision) return;
      const {sent} = origin;
      origin.sent = null;
      file = text(macro);
      // Saving can change a macro: the app takes a password out of a step. An editor that still
      // holds what it sent shows what was stored, in the same draft, so a save that is out for
      // it finds it again.
      if (text(draft) === sent && sent !== file) {
        const changed = text({...draft, steps: macro.steps}) !== sent;
        Object.assign(draft, structuredClone(macro));
        draw();
        if (changed) {
          add(notes, "p", "The app took a password out of the steps. It asks for it when the macro " +
            "is played.", "ws-warning");
        }
      }
      tell();
    }

    async function save(id) {
      for (const input of page.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
      const macro = {...structuredClone(draft), name: draft.name.trim()};
      const wrong = problem(macro);
      if (wrong) {
        say(wrong.words, true);
        const input = wrong.index === undefined ? inputs[wrong.field] : control(wrong.index, wrong.field);
        input?.setAttribute("aria-invalid", "true");
        input?.focus();
        return;
      }
      if (id === "macros.save" && !origin) {
        say("This macro was not saved before. Press Save as new.", true);
        return;
      }
      const sent = text(draft);
      out = draft;
      enable();
      tell();
      say("");
      const outcome = await state.attempt(id, id === "macros.save"
        ? {entry: origin.entry, revision: origin.revision, macro} : {macro});
      // The editor may hold another draft by now. That one has nothing to do with this reply.
      const mine = draft === out;
      out = null;
      if (signal.aborted) return;
      enable();
      if (outcome?.state === "refused") {
        // Nothing was written, so the file says what it said.
        if (mine) tell();
        say((mine ? "Not saved. " : "“" + macro.name + "” was not saved. ") + (outcome.reason || ""), true);
        return;
      }
      if (outcome?.state !== "done") {
        // The file may have changed, and a copy read before this save no longer speaks for it.
        if (mine) {
          file = null;
          if (origin) origin.sent = null;
          tell();
        }
        say("It is not known whether “" + macro.name + "” was saved. Look for it in the list " +
          "before you save again.", true);
      } else {
        say("“" + macro.name + "” is saved.");
      }
      state.emit({type: "invoke", command: {id: "macros.list", request: {sift: null},
        documentId: state.documentId, revision: state.revision,
        registryRevision: state.registry.revision}});
      if (outcome?.state !== "done" || !mine) return;
      const {entry, revision, open} = outcome.result;
      origin = {entry, revision, name: macro.name, sent};
      file = null;
      notes.replaceChildren();
      tell();
      doc.dispatchEvent(new doc.defaultView.CustomEvent("macroReopen", {detail: open}));
    }

    for (const [name, input] of Object.entries(inputs)) {
      input.addEventListener("input", () => {
        draft[name] = input.value;
        edited(input);
      });
    }
    doc.addEventListener("macroDraft", event => {
      event.preventDefault();
      // The reply says which it is: a save's stored copy, or a macro someone asked to open.
      if (event.detail.reading) stored(event.detail);
      else take(event.detail);
    }, {signal});
    doc.addEventListener("macroFirmwares", event => {
      firmwares = event.detail;
      drawFirmwares();
    }, {signal});
    doc.defaultView.addEventListener("beforeunload", event => {
      if (state.host === "browser" && dirty()) event.preventDefault();
    }, {signal});
    draw();

    return {
      beside: true,
      update(next) {
        state = {...state, ...next};
        enable();
      },
      destroy() {
        life.abort();
        page.remove();
      }
    };
  }

  const api = Object.freeze({version: 1, mount, placeholders, problem});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCMacros = api;
})(globalThis);
