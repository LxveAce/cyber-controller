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
    // What the file holds, or null while that is not known.
    let saved = text(draft);
    // The saved macro the draft came from, or null for one that was never saved.
    let origin = null;
    let sending = false;
    // A save whose stored copy is being read back: its entry and revision, its draft and what
    // that said.
    let settling = null;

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

    const dirty = () => text(draft) !== saved;

    function say(words, wrong = false) {
      status.textContent = words;
      status.classList.toggle("ws-danger", wrong);
    }

    function enable() {
      const reasons = Object.keys(buttons).map(id => {
        const reason = state.registry.reason(id, state);
        buttons[id].disabled = sending || !!reason;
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
          (next ? "edit “" + next.name + "”?" : "start a new macro?");
        ask.hidden = false;
        drop.onclick = () => take(next, true);
        drop.focus();
        return;
      }
      const {entry = null, revision = null, notes: words = [], ...macro} = next || blank();
      draft = structuredClone(macro);
      origin = entry && {entry, revision, name: draft.name};
      // What came from a file or a recording is lost if it is left, so it counts as unsaved.
      saved = next && !entry ? null : text(draft);
      notes.replaceChildren();
      for (const note of words) add(notes, "p", note, "ws-warning");
      say("");
      draw();
      if (next) title.focus();
      else inputs.name.focus();
    }

    // Saving can change a macro: the app takes a password out of a step. The editor must hold what
    // was stored, or it shows the password as if it were in the file.
    function settle({from, before}, {entry, revision, notes: words, ...stored}) {
      if (draft !== from) return;
      saved = text(stored);
      // What was typed since the save was sent stays, and counts as unsaved.
      if (text(draft) !== before || before === saved) return tell();
      const changed = text({...draft, steps: stored.steps}) !== before;
      draft = structuredClone(stored);
      draw();
      if (changed) {
        add(notes, "p", "The app took a password out of the steps. It asks for it when the macro " +
          "is played.", "ws-warning");
      }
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
      const from = draft;
      const before = text(draft);
      const known = saved;
      // From here the file may change, so nothing typed is known to match it. Only a refusal, or
      // the stored copy read back, says what it holds.
      saved = null;
      sending = true;
      enable();
      say("");
      const outcome = await state.attempt(id, id === "macros.save"
        ? {entry: origin.entry, revision: origin.revision, macro} : {macro});
      sending = false;
      if (signal.aborted) return;
      enable();
      // The editor may hold another draft by now. That one has nothing to do with this reply.
      const mine = draft === from;
      if (outcome?.state === "refused") {
        if (mine) {
          saved = known;
          tell();
        }
        say((mine ? "Not saved. " : "“" + macro.name + "” was not saved. ") + (outcome.reason || ""), true);
        return;
      }
      if (outcome?.state !== "done") {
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
      origin = {entry, revision, name: macro.name};
      notes.replaceChildren();
      tell();
      settling = {entry, revision, from, before};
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
      const next = event.detail;
      const from = settling;
      settling = null;
      if (from && from.entry === next.entry && from.revision === next.revision) settle(from, next);
      else take(next);
    }, {signal});
    // The shell says these on its own element, and they do not bubble.
    for (const name of ["workspaceCommandRefused", "workspaceCommandUnknown"]) {
      doc.addEventListener(name, event => {
        if (event.detail === "macros.open") settling = null;
      }, {capture: true, signal});
    }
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
