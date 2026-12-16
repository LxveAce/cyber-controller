(function (root, factory) {
  "use strict";
  const api = factory();
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.WorkspaceRoutes.registerExtension("appearance", "wire-development", api.mount);
})(globalThis, function () {
  "use strict";

  const choose = "development.choose";
  const names = {workspace: "the workspace", existing: "the existing pages"};
  const builds = {development: "This development build", prerelease: "This prerelease"};

  // What the panel says about a policy from /api/work/development, and the one change it offers.
  function explain(policy) {
    const opens = names[policy.gui];
    const value = policy.gui === "workspace" ? "1" : "0";
    const summary = {
      build: (builds[policy.build] || "This release") +
        " opens " + opens + " after sign-in.",
      setting: "This computer opens " + opens + " after sign-in, as chosen here.",
      environment: policy.switch + "=" + value + " is set, so the app opens " + opens + ".",
      config: "The app's configuration opens " + opens + "."
    }[policy.setBy];
    if (!opens || !summary) throw new TypeError("Unknown GUI policy");
    const other = policy.gui === "workspace" ? "existing" : "workspace";
    return {
      summary,
      label: "Open " + names[other] + " by default",
      request: policy.changeable ? {gui: other} : null,
      blocked: policy.changeable ? "" : "Remove " + policy.switch +
        " or the configuration setting to choose here."
    };
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const win = doc.defaultView;
    const life = new AbortController();
    const {signal} = life;
    let context = initial;
    let shown = null;

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    const panel = add(host, "div", "", "appearance");
    const status = add(panel, "p", "Loading the default GUI…", "ws-status");
    status.setAttribute("role", "status");
    const actions = add(panel, "div", "", "appearance-actions");
    const existing = add(actions, "a", "Open the existing pages");
    existing.href = "/reform?workspace=legacy";
    const button = add(actions, "button", "Set the default GUI");
    button.type = "button";
    button.disabled = true;
    add(panel, "p", "The workspace stays at Settings / Appearance (/work/settings/appearance), " +
      "so this choice can be changed back here. This browser's own choice is under Workspace " +
      "on next open.", "ws-secondary");

    function show(policy, note = "") {
      shown = explain(policy);
      existing.href = policy.existing;
      status.textContent = shown.summary + note;
      button.textContent = shown.label;
      drafts();
    }

    function drafts() {
      if (!shown) return;
      context.requests[choose] = shown.request;
      const reason = shown.blocked || context.registry.reason(choose, context);
      button.disabled = !!reason;
      button.title = reason || "";
    }

    button.addEventListener("click", async () => {
      const request = context.requests[choose];
      if (!request || button.disabled) return;
      const result = await context.invoke(choose, request);
      if (signal.aborted || !result?.gui) return;
      show(result, result.written ? "" :
        " The settings file could not be written, so this lasts until the app closes.");
    }, {signal});

    async function load() {
      try {
        const response = await win.fetch("/api/work/development", {
          credentials: "same-origin", cache: "no-store", redirect: "error", signal
        });
        if (!response.ok) throw new Error("Unavailable");
        const policy = await response.json();
        if (!signal.aborted) show(policy);
      } catch {
        if (!signal.aborted) status.textContent = "The default GUI is unknown. Reopen Appearance to try again.";
      }
    }
    load();

    return {
      update(next) {
        context = next;
        drafts();
      },
      unmount() {
        life.abort();
        delete context.requests[choose];
        panel.remove();
      }
    };
  }

  return Object.freeze({version: 1, explain, mount});
});
