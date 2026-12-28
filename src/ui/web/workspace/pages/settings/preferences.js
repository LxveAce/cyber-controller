(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("../../kit/registry.js"), require("../../kit/window.js"));
  } else {
    root.CCPreferences = factory(root.CCCommandRegistry, root.CCWindow);
  }
})(globalThis, function (commands, desktop) {
  "use strict";

  function createRegistry({ slug, version, commands: items }) {
    if (slug !== "preferences") throw Error("Invalid Preferences page.");
    return commands.createRegistry({ version, commands: items, revision: "preferences-v1", disabled: {} }, {
      pages: [slug], contexts: ["document", slug], roles: ["operator", "viewer"],
      capabilities: ["localOnly", "madeHere"],
      handlers: []
    });
  }

  function validReply(reply) {
    const s = reply?.settings;
    if (reply?.ok !== true || !s || typeof s !== "object" || Array.isArray(s) ||
        (reply.run_only !== undefined && typeof reply.run_only !== "boolean")) return false;
    return reply.reset !== true;
  }

  function mount(host, initial) {
    let context = initial;
    let view = render(host, context);
    return {
      get ready() { return view?.ready; },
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
    const doc = host.ownerDocument;
    const reason = () => context.role === "operator" && context.capabilities?.madeHere &&
      context.capabilities.localOnly && ["browser", "webview", "qtwebengine"].includes(context.host)
      ? "" : "Use Preferences on this computer as an operator with remote access off.";
    const life = new AbortController();
    const { signal } = life;
    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }

    const page = add(host, "section", "", "preferences");
    page.setAttribute("aria-label", "Preferences");
    page.dataset.workspace = "";
    const shell = doc.getElementById("workspace");
    page.dataset.theme = context.theme || shell?.dataset.theme || "dark";
    const status = add(page, "p", "", "ws-status");
    status.setAttribute("role", "status");
    function destroy() {
      life.abort();
      page.remove();
    }
    function deny() {
      life.abort();
      page.replaceChildren(status);
      status.className = "ws-warning";
      status.textContent = "Access denied. Sign in as an operator on this computer and reopen Preferences.";
    }
    if (reason()) {
      deny();
      status.textContent = reason();
      return { ready: Promise.resolve(), destroy };
    }

    function group(parent, title) {
      const section = add(parent, "section");
      add(section, "h2", title);
      return add(section, "div", "", "pref-fields");
    }

    function note(parent, words) {
      return add(parent, "p", words, "ws-status ws-secondary");
    }

    function field(parent, name, label, kind = "select") {
      const row = add(parent, "div", "", "pref-row");
      const node = add(row, kind === "select" ? "select" : "input");
      node.id = "pref-" + name;
      if (kind !== "select") node.type = kind;
      const caption = add(row, "label", label);
      caption.htmlFor = node.id;
      if (kind !== "checkbox") row.prepend(caption);
      return node;
    }

    function check(parent, name, label) {
      const node = field(parent, name, label, "checkbox");
      node.onkeydown = event => {
        if (event.key !== "Enter") return;
        event.preventDefault();
        if (!event.repeat) node.click();
      };
      return node;
    }

    function button(parent, label, click) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = () => {
        if (!signal.aborted && !node.disabled) click();
      };
      return node;
    }

    const review = group(page, "Review saved choices");
    const toolbar = add(review, "div", "", "pref-actions");
    const retry = button(toolbar, "Retry loading", () => exchange());
    toolbar.append(status);
    const recovery = note(review, "Check these values before saving. Defaults can replace choices from a damaged file.");
    const form = add(page, "fieldset", "", "pref-columns");
    form.setAttribute("aria-label", "Saved choices");
    const display = group(form, "Display");
    const size = field(display, "size", "Text size");
    const touch = check(display, "touch", "Touch-friendly controls");
    const displayStatus = note(display, "Changes apply immediately and save in this browser.");
    displayStatus.setAttribute("role", "status");
    const appearance = context.router.resolve("/work/settings/appearance");
    add(display, "a", "Choose theme and row density in Appearance").href = appearance.fallback || appearance.href;

    const displayChoices = desktop.textChoice(size, context, displayStatus);
    touch.checked = displayChoices.load()?.touch === true;
    function density() {
      page.dataset.density = touch.checked ? "touch" : (context.density || shell?.dataset.density || "default");
    }
    density();
    touch.onchange = () => {
      if (!displayChoices.save({touch: touch.checked})) touch.checked = !touch.checked;
      density();
    };

    let runOnly = false;

    function show(text, warning = false) {
      status.className = warning || runOnly ? "ws-status ws-warning" : "ws-status";
      status.textContent = runOnly ? text + " Changes last only until the app closes." : text;
    }

    function lock(next) {
      form.disabled = next !== "ready" || !!reason();
      retry.hidden = !["unavailable", "uncertain"].includes(next);
      retry.textContent = next === "uncertain" ? "Reload saved settings" : "Retry loading";
      retry.disabled = retry.hidden;
    }

    async function exchange() {
      if (reason()) return deny();
      lock("busy");
      show("Loading settings…");
      const init = { method: "GET", credentials: "same-origin", cache: "no-store", redirect: "error", signal };
      try {
        const response = await context.fetch("/api/settings", init);
        if (signal.aborted) return;
        if ([401, 403].includes(response.status)) return deny();
        if (response.status === 409) {
          lock("uncertain");
          return show("Settings changed elsewhere. Reload saved settings before editing.", true);
        }
        const reply = await response.json();
        if (signal.aborted) return;
        if (!response.ok || !validReply(reply)) throw Error();
        runOnly = reply.run_only === true || reply.recovery?.state === "run_only";
        lock("ready");
        const result = "Settings loaded.";
        const notice = [reply.recovery?.message || reply.problem, reply.invalid].filter(Boolean).join(" ");
        recovery.textContent = notice ||
          "Check these values before saving. Defaults can replace choices from a damaged file.";
        recovery.className = notice ? "ws-status ws-warning" : "ws-status ws-secondary";
        show(result, reply.run_only);
      } catch {
        if (signal.aborted) return;
        lock("unavailable");
        show("Could not load settings. Retry loading before editing.", true);
      }
    }

    // A panelled route retires the standalone form as soon as it mounts.
    const ready = Promise.resolve().then(() => {
      if (!signal.aborted) return exchange();
    });
    return { ready, destroy };
  }

  return Object.freeze({ version: 1, mount, createRegistry, validReply });
});
