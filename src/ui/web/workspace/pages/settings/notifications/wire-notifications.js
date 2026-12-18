(function (global) {
  "use strict";

  const preferences = global.CCNotifications;
  const hosts = new WeakMap();
  const edits = ["notifications.add", "notifications.replace", "notifications.remove"];

  // The shell retires the standalone view when it finds a wired panel. Give the
  // panel the page's read-only adapter and mount the existing form exactly once.
  global.CCNotifications = Object.freeze({...preferences, mount(root, context) {
    if (!context.requests || !context.invoke) return preferences.mount(root, context);
    hosts.set(context.requests, context);
    return {update() {}, destroy() {}};
  }});

  global.WorkspaceRoutes.registerExtension("notifications", "wire-notifications", (root, initial) => {
    const host = hosts.get(initial.requests);
    const doc = root.ownerDocument;
    const life = new AbortController();
    const {signal} = life;
    const drafts = new Map();
    let context = initial;
    let form, pending, saved, kinds, latest;
    const status = doc.createElement("p");
    status.setAttribute("role", "status");
    status.className = "ws-status";
    root.append(status);

    function clearRequests() {
      for (const id of edits) delete context.requests[id];
    }

    function select(control) {
      const line = control.closest(".notice-line");
      const button = line?.querySelector("[data-command]");
      const id = button?.dataset.command;
      if (!edits.includes(id)) return;
      clearRequests();
      const panel = line.closest("section");
      const input = panel.querySelector("input");
      const list = input.maxLength === 32 ? "watch" : "skip";
      if (control === input) drafts.set(list, input.value);
      const entry = id === "notifications.remove" ? line.querySelector("bdi").textContent :
        input.value.trim();
      if (!entry) return;
      const request = {list, entry};
      if (id === "notifications.replace") request.oldest = [...panel.querySelectorAll("bdi")].at(-1).textContent;
      context.requests[id] = request;
    }

    function preview(committed = false) {
      const rows = root.querySelectorAll(".notice-category:not(.notice-labels)");
      if (!saved || rows.length !== kinds.length) return;
      const active = root.querySelector(".notice-column input[type=checkbox]").checked;
      const placement = root.querySelector('select[aria-label="Placement"]').value;
      const selected = [], changes = [];
      rows.forEach((row, index) => {
        const kind = kinds[index];
        const checked = row.querySelector("input").checked;
        const before = saved.categories.length ? saved.categories.includes(kind.key) : kind.default;
        if (checked) selected.push(kind.key);
        if (checked !== before) changes.push((checked ? "Add " : "Turn off ") + kind.label);
      });
      if (committed) saved.categories = selected;
      const line = "Drive alerts " + (active ? "on" : "off") + " · Banner " + placement +
        " · " + selected.length + " of " + kinds.length + " categories";
      status.textContent = committed ? line : [line, ...changes].join(" · ");
    }

    function changed(event) {
      context.emit("cancelConfirmation");
      doc.dispatchEvent(new CustomEvent("cancelConfirmation"));
      select(event.target);
      if (event.target.closest(".notice-column") === root.querySelector(".notice-column")) preview();
    }

    // The form submits a complete list. Send only the reviewed change to the
    // dispatcher, then read back the private entries through the signed-in page.
    async function fetch(url, options) {
      if (options.method === "GET" && ["/api/alerts/prefs", "/api/alerts/lists"].includes(url)) {
        const response = await host.fetch(url, options);
        if (response.ok) {
          const data = await response.clone().json();
          options.signal.throwIfAborted();
          if (url === "/api/alerts/lists") latest = data;
          else {
            saved = data.prefs;
            kinds = data.kinds;
          }
        }
        return response;
      }
      if (url !== "/api/alerts/lists" || options.method !== "POST") return host.fetch(url, options);
      const reject = message => Response.json({error: message}, {status: 409});
      const draft = JSON.parse(options.body);
      const id = edits.find(key => context.requests[key]);
      const request = context.requests[id];
      if (!request || !draft[request.list]) return reject("Review this entry again.");
      const {list, entry, oldest} = request;
      const before = latest[list];
      options.signal.throwIfAborted();
      const next = id === "notifications.remove" ? before.filter(value => value !== entry) :
        [entry, ...(oldest ? before.slice(0, -1) : before)];
      if ((oldest && oldest !== before.at(-1)) || JSON.stringify(next) !== JSON.stringify(draft[list])) {
        return reject("The list changed. Reload preferences before editing.");
      }
      pending = request;
      try {
        const result = await context.invoke(id, request);
        options.signal.throwIfAborted();
        if (!result) return reject("Save cancelled or unverified. Check the command status.");
        if (!result.written) return reject("The change lasts only until the app closes.");
        return host.fetch(url, {method: "GET", signal: options.signal});
      } finally {
        pending = null;
      }
    }

    // A reload replaces the fieldset contents. Restore only unsaved text,
    // never a selected action or a previous confirmation.
    function restore() {
      clearRequests();
      for (const input of root.querySelectorAll("input[maxlength]")) {
        const list = input.maxLength === 32 ? "watch" : "skip";
        input.value = drafts.get(list) || "";
      }
      preview();
    }
    const reload = new MutationObserver(restore);

    function mount() {
      clearRequests();
      reload.disconnect();
      form?.destroy();
      if (!host || !context.capabilities.local || context.role !== "operator") {
        drafts.clear();
        saved = kinds = latest = null;
        status.textContent = "Open Notifications on this computer as an operator.";
        return;
      }
      form = preferences.mount(root, {...host, ...context, fetch});
      reload.observe(root.querySelector("fieldset"), {childList: true});
    }

    root.addEventListener("focusin", event => select(event.target), {signal});
    root.addEventListener("click", event => select(event.target), {signal, capture: true});
    root.addEventListener("input", changed, {signal});
    doc.getElementById("document").addEventListener("result", ({detail}) => {
      if (detail?.kind === "notificationLists") {
        const submitted = context.requests["notifications.add"] || context.requests["notifications.replace"];
        if (submitted?.list === detail.list && submitted.entry === drafts.get(detail.list)?.trim()) {
          drafts.delete(detail.list);
        }
        clearRequests();
        const label = detail.list === "watch" ? "My alerts" : "Silenced";
        status.textContent = label + " · " + detail.count + " entries · " + detail.type +
          (detail.written ? " · Saved" : " · Only until the app closes");
        if (!pending) root.querySelector('[data-command="notifications.load"]')?.click();
      } else if (detail?.kind === "preferencesSaved") {
        preview(true);
        if (!detail.written) status.textContent = "Changes last only until the app closes.";
      } else if (detail?.kind === "policySaved") {
        status.textContent = "Category policy changed. Check the reloaded preferences.";
      }
    }, {signal});

    mount();
    return {
      update(next) {
        clearRequests();
        context = next;
        mount();
      },
      unmount() {
        life.abort();
        reload.disconnect();
        drafts.clear();
        clearRequests();
        hosts.delete(context.requests);
        form?.destroy();
        status.remove();
      }
    };
  });
})(globalThis);
