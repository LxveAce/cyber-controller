(function () {
  "use strict";

  const modes = {
    ask: ["Ask each time", "", "Show the chooser when a window is available."],
    desktop: ["Desktop", "--ui desktop", "Open the workspace in a native window. If the engine fails, a browser may open."],
    web: ["Browser", "--ui web", "Start the web server and open the workspace in your browser."],
    server: ["Server only", "--ui web --no-browser", "Start the web server without opening a browser. Open its address and sign in yourself."],
    terminal: ["Serial console", "--ui terminal", "Use the standalone serial console in an interactive terminal. No workspace opens."]
  };

  function mount(root, context) {
    const doc = root.ownerDocument;
    const life = new AbortController();
    const radios = new Map();
    let current;
    let choice;
    let pending = false;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = style;
      parent.append(node);
      return node;
    }

    const panel = add(root, "section");
    panel.setAttribute("aria-label", "Launch on this computer");
    Object.assign(panel.style, {display: "grid", gap: "var(--ws-gap-sm)", overflowWrap: "anywhere"});
    add(panel, "div", "Choose how the app starts by default. The --ui option overrides this choice. This session stays open.");
    const group = add(panel, "div");
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", "Startup mode");
    for (const [key, [name, flag, text]] of Object.entries(modes)) {
      const row = add(group, "label");
      Object.assign(row.style, {display: "flex", flexWrap: "wrap", alignItems: "center",
        gap: "var(--ws-gap-sm)", minHeight: "var(--ws-form-height)",
        borderBottom: "var(--ws-divider-width) solid var(--ws-row-line)"});
      const title = add(row, "span");
      Object.assign(title.style, {display: "flex", flexWrap: "wrap", gap: "var(--ws-gap-sm)",
        alignItems: "center", flexBasis: "var(--ws-host-index)"});
      const radio = add(title, "input");
      radio.type = "radio";
      radio.name = "help-launch";
      radio.value = key;
      radio.setAttribute("aria-label", name);
      const heading = add(title, "strong", name);
      heading.style.fontWeight = "var(--ws-heading-weight)";
      if (flag) add(title, "code", flag, "ws-secondary");
      const info = add(row, "span");
      info.style.flex = "1 1 var(--ws-pane-min)";
      const description = add(info, "span", text + " ");
      const limit = add(info, "span", "", "ws-warning");
      description.id = "launch-description-" + key;
      limit.id = "launch-limit-" + key;
      radio.setAttribute("aria-describedby", description.id + " " + limit.id);
      radios.set(key, {radio, limit});
      radio.addEventListener("change", () => {
        choice = key;
        refresh();
        status.textContent = choice === current.mode ? savedText() :
          "Unsaved choice. " + savedText();
      }, {signal: life.signal});
    }
    add(panel, "div", "The workspace Terminal is a dock for serial text in a window or browser. Operate / Console contains command forms.", "ws-secondary");
    const bar = add(panel, "div");
    Object.assign(bar.style, {display: "flex", alignItems: "center", flexWrap: "wrap", gap: "var(--ws-gap-sm)"});
    const check = add(bar, "button", "Check launch modes");
    const save = add(bar, "button", "Save launch mode · WRITES");
    check.type = save.type = "button";
    const status = add(bar, "span", "", "ws-status");
    status.setAttribute("role", "status");

    function savedText() {
      if (!current.written) return "Startup settings could not be verified on disk.";
      const name = modes[current.mode][0];
      return current.limits[current.mode] ? name + " is unavailable. Normal startup will apply." :
        "Saved default · " + name + ".";
    }

    function refresh() {
      const denied = context.registry.reason("launch.save", context);
      check.disabled = pending || !!context.registry.reason("launch.check", context);
      for (const [key, {radio, limit}] of radios) {
        limit.textContent = current?.limits[key] || "";
        radio.checked = key === choice;
        radio.disabled = pending || !current || !!denied || !!limit.textContent;
      }
      save.disabled = pending || !current || !!denied || !!current.limits[choice] ||
        (choice === current.mode && current.written);
      if (save.disabled) delete context.requests["launch.save"];
      else context.requests["launch.save"] = {mode: choice, previous: current.mode};
    }

    function accept(result) {
      if (result?.kind === "launchModes") current = result;
      else if (result?.kind === "launchSaved" && current) current = {...current, ...result};
      else return;
      choice = current.mode;
      refresh();
      status.textContent = [savedText(), context.registry.reason("launch.save", context)].filter(Boolean).join(" ");
    }

    async function run(id) {
      const original = context;
      const request = context.requests[id];
      const opener = doc.activeElement;
      pending = true;
      refresh();
      status.textContent = id === "launch.save" ? "Review the launch mode." : "Checking this computer…";
      const reply = await context.attempt(id, request);
      if (life.signal.aborted || original !== context) return;
      pending = false;
      if (reply.state === "done") {
        accept(reply.result);
      } else if (id === "launch.check" || reply.state === "unknown") {
        current = choice = null;
        status.textContent = "Startup setting unknown. Check launch modes again.";
        refresh();
      } else {
        status.textContent = "Save cancelled or refused. Check launch modes to reload the default.";
        refresh();
      }
      if (doc.activeElement === doc.body && (opener === save || opener === check)) {
        (opener.disabled ? check : opener).focus();
      }
    }

    check.addEventListener("click", () => run("launch.check"), {signal: life.signal});
    save.addEventListener("click", () => run("launch.save"), {signal: life.signal});
    doc.getElementById("document").addEventListener("result", event => {
      if (!pending && !context.registry.reason("launch.check", context)) accept(event.detail);
    }, {signal: life.signal});

    function update(next) {
      context = next;
      current = choice = null;
      pending = false;
      context.requests["launch.check"] = {};
      const reason = context.registry.reason("launch.check", context);
      if (reason) {
        refresh();
        status.textContent = reason;
      } else run("launch.check");
    }
    update(context);
    return {update, unmount() {
      life.abort();
      delete context.requests["launch.check"];
      delete context.requests["launch.save"];
      panel.remove();
    }};
  }

  if (typeof module === "object" && module.exports) module.exports = {mount};
  else WorkspaceRoutes.registerExtension("help", "launch", mount);
})();
