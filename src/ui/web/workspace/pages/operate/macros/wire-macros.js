(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WorkspaceRoutes.registerExtension("macros", "wire-macros", api.mount);
})(globalThis, function () {
  "use strict";

  const READ = "macros.reading";
  const STOP = "macros.stop";
  const RUNS = "macros.runs";
  const SPEEDS = [0.25, 0.5, 1, 2, 4, 10];
  // A short macro is over before a double press ends, and its second press would play it again.
  const REST_MS = 1000;
  const CHECK = "Check the macro on this board to see what each step does.";

  const label = send => [...send.dangerClass, ...send.qualifiers].join(" · ");

  function mount(root, initial) {
    const doc = root.ownerDocument;
    let context = initial;
    let macros = [];
    let boards = [];
    // What a play would send, and the reading of exactly that. Any change to it ends the reading.
    let asked = null;
    let reading = null;
    let busy = false;
    let rest = null;
    let closed = false;

    function add(parent, tag, text = "", style = "") {
      const node = parent.appendChild(doc.createElement(tag));
      node.textContent = text;
      if (style) node.className = style;
      return node;
    }
    function press(parent, text, act) {
      const node = add(parent, "button", text);
      node.type = "button";
      node.onclick = act;
      return node;
    }
    function field(parent, text, tag) {
      const box = add(parent, "label");
      add(box, "span", text);
      return add(box, tag);
    }

    const page = add(root, "div", "", "mc-editor mc-play");
    const facts = add(page, "div", "", "mc-facts");
    const macro = field(facts, "Macro", "select");
    const board = field(facts, "Board", "select");
    const speed = field(facts, "Speed", "select");
    for (const value of SPEEDS) add(speed, "option", value + "×").value = value;
    speed.value = 1;
    const values = add(page, "div", "", "mc-facts");
    const acts = add(page, "div", "", "mc-row");
    const check = press(acts, "Check steps", () => read());
    const play = press(acts, "Play", () => start());
    const stop = press(acts, "Stop playback", () => halt());
    if (initial.scope !== "macro-history") add(acts, "a", "History").href = "/work/operate/macros?pane=history";
    const status = add(page, "p", CHECK, "mc-status");
    status.setAttribute("role", "status");
    const steps = add(page, "ol", "", "mc-readings");
    steps.setAttribute("aria-label", "Steps on this board");

    const chosen = () => macros.find(item => item.id === macro.value) || null;

    function say(words, wrong = false) {
      status.textContent = words;
      status.classList.toggle("ws-warning", wrong);
    }

    function off(node, why) {
      node.disabled = !!why;
      node.title = why || "";
    }

    function blocked() {
      const held = boards.find(item => item.port === board.value);
      return busy ? "Waiting for the reply." : !chosen() ? "Choose a macro." :
        !held ? "Choose a board. Connect one in Inventory first." :
        !held.connected ? "Connect " + held.port + " in Inventory first." :
        held.gated ? held.port + " is at its Dead Man's Switch prompt." : "";
    }

    function draw() {
      const why = blocked();
      off(check, why || context.registry.reason(READ, context));
      const send = reading?.send;
      off(play, why || (rest !== null ? "It was just started." : !reading ? CHECK : !send ? "Fill in every value and check again."
        : context.registry.reason(send.id, context)));
      play.textContent = send ? "Play · " + label(send) : "Play";
      off(stop, context.registry.reason(STOP, context));
    }

    // A reading speaks for one macro, one board and one set of values.
    function forget(words = CHECK) {
      asked = reading = null;
      steps.replaceChildren();
      say(words);
      draw();
    }

    function options(select, items, none) {
      const now = select.value;
      select.replaceChildren();
      if (!items.length) add(select, "option", none).value = "";
      for (const [value, text] of items) add(select, "option", text).value = value;
      select.value = items.some(([value]) => value === now) ? now : items[0]?.[0] ?? "";
      return select.value !== now;
    }

    function drawValues() {
      values.replaceChildren();
      for (const name of chosen()?.inputs || []) {
        const input = field(values, name, "input");
        input.name = name;
        input.autocomplete = "off";
        input.spellcheck = false;
        // The app gives these names to the passwords it takes out of a recording.
        if (/^SECRET_\d+$/.test(name)) input.type = "password";
        input.oninput = () => forget();
      }
    }

    function request() {
      const item = chosen();
      return {id: item.id, revision: item.revision, port: board.value, speed: Number(speed.value),
        inputs: Array.from(values.querySelectorAll("input"), input => input.name + "=" + input.value).join("\n")};
    }

    async function run(act) {
      busy = true;
      draw();
      try {
        await act();
      } finally {
        busy = false;
        if (!closed) draw();
      }
    }

    const read = () => run(async () => {
      forget("Reading each step. Nothing is sent.");
      const sent = asked = request();
      const outcome = await context.attempt(READ, sent);
      if (closed || asked !== sent) return;
      if (outcome.state !== "done" || outcome.result?.kind !== "macroReading") {
        say("Not checked. " + (outcome.reason || "Try again."), true);
        return;
      }
      reading = outcome.result;
      for (const step of reading.steps) {
        const row = add(steps, "li");
        add(row, "code", step.shown, "ws-data");
        add(row, "span", " " + step.level.join(" · "), step.level[0] === "READ" ? "ws-secondary" : "ws-warning");
      }
      say(reading.missing.length ? "Give a value for " + reading.missing.join(", ") + ", then check again."
        : "Checked on " + reading.port + ". Nothing was sent yet.", !!reading.missing.length);
    });

    const start = () => run(async () => {
      const {send, name} = reading;
      const sent = {...asked, speed: Number(speed.value)};
      say("Starting “" + name + "”…");
      const outcome = await context.attempt(send.id, sent);
      if (closed) return;
      if (outcome.state !== "refused") {
        rest = doc.defaultView.setTimeout(() => {
          rest = null;
          draw();
        }, REST_MS);
      }
      if (outcome.state === "done") {
        say("“" + name + "” started on " + sent.port + ". History shows how it ends.");
      } else if (outcome.state === "refused") {
        say("Not played. " + (outcome.reason || ""), true);
      } else {
        say("The app cannot tell whether “" + name + "” started. Open History and look at Runs " +
          "before you play it again.", true);
      }
      if (!context.registry.reason(RUNS, context)) context.invoke(RUNS, {});
    });

    // Not through run(): a stop waits for nothing, a play that is still out least of all.
    async function halt() {
      const outcome = await context.attempt(STOP, {});
      if (closed) return;
      say(outcome.state === "done" ? outcome.result.said : outcome.reason ||
        "The app cannot tell whether the stop arrived. Press it again or use STOP ALL.",
      outcome.state !== "done");
    }

    macro.onchange = () => {
      drawValues();
      forget();
    };
    board.onchange = () => forget();
    doc.addEventListener("macroPlayable", take);
    function take(event) {
      const before = chosen();
      macros = event.detail;
      const moved = options(macro, macros.map(item => [item.id, item.name]), "No macro is saved yet");
      const now = chosen();
      if (moved || before?.inputs.join() !== now?.inputs.join()) drawValues();
      if (before?.revision !== now?.revision || moved) forget();
      draw();
    }
    const unwatch = context.live?.watch(state => {
      boards = state.boards;
      const moved = options(board, boards.map(item => [item.port, item.label || item.port]),
        "No board is registered");
      if (moved) forget();
      draw();
    });
    doc.dispatchEvent(new doc.defaultView.CustomEvent("macroPlayableAsk"));
    draw();

    return {
      update(next) {
        context = next;
        draw();
      },
      unmount() {
        closed = true;
        doc.defaultView.clearTimeout(rest);
        doc.removeEventListener("macroPlayable", take);
        unwatch?.();
        root.replaceChildren();
      }
    };
  }

  return {version: 1, mount};
});
