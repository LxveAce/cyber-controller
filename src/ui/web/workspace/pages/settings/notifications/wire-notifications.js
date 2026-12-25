(function (global) {
  "use strict";

  const preferences = global.CCNotifications;
  const hosts = new WeakMap();
  const initialHours = new WeakMap();
  const edits = ["notifications.add", "notifications.replace", "notifications.remove"];
  const hoursRead = "notifications.hours";
  const hoursWrite = "notifications.saveHours";
  const week = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

  function quietHours(doc, context) {
    const life = new AbortController();
    const {signal} = life;
    function add(parent, tag, text, className = "") {
      const node = doc.createElement(tag);
      node.textContent = text;
      node.className = className;
      parent.append(node);
      return node;
    }
    function field(parent, text, type) {
      const label = add(parent, "label", text);
      const input = add(label, "input", "");
      input.type = type;
      if (type === "checkbox") label.prepend(input);
      return input;
    }
    const panel = doc.createElement("section");
    panel.setAttribute("aria-label", "Quiet hours");
    add(panel, "h3", "Quiet hours");
    const fields = add(panel, "div", "", "notice-fields");
    const notice = add(fields, "p", "", "ws-secondary");
    add(fields, "p", "Quiet hours silence Drive alerts, survey tones and audio cues " +
      "while Recon and survey notices stay visible.", "ws-secondary");
    const times = add(fields, "div", "", "notice-line");
    const enabled = field(times, "Use quiet hours", "checkbox");
    const start = field(times, "Start", "time");
    const end = field(times, "End", "time");
    add(fields, "p", "Choose the days the window starts. Times are local.", "ws-secondary");
    const days = add(fields, "div", "", "notice-line");
    const checks = week.map(day => field(days, day, "checkbox"));
    const state = add(fields, "p", "Loading quiet hours…");
    const status = add(fields, "p", "", "ws-status");
    status.setAttribute("role", "status");
    const actions = add(fields, "div", "", "notice-line");
    const save = add(actions, "button", "Save quiet hours · WRITES");
    const read = add(actions, "button", "Reload quiet hours");
    save.type = read.type = "button";
    const inputs = [enabled, start, end, ...checks];
    const requests = context.requests;
    let revision;
    requests[hoursRead] = {};
    for (const input of inputs) input.disabled = true;
    save.disabled = true;
    read.disabled = !!context.registry.reason(hoursRead, context);

    function update() {
      const selected = checks.flatMap((input, day) => input.checked ? [day] : []);
      const problem = !start.value || !end.value ? "Enter both times." :
        start.value === end.value ? "Choose different start and end times." :
        !selected.length ? "Choose a start day." : context.registry.reason(hoursWrite, context);
      status.textContent = problem || "Unsaved quiet hours.";
      save.disabled = !!problem;
      if (problem) delete requests[hoursWrite];
      else requests[hoursWrite] = {enabled: enabled.checked, start: start.value,
        end: end.value, days: JSON.stringify(selected), revision};
    }

    function show(result) {
      const {hours, active, nextChangeLocal, checkedAt} = result;
      notice.textContent = result.notice;
      revision = result.revision;
      enabled.checked = hours.enabled;
      start.value = hours.start;
      end.value = hours.end;
      checks.forEach((input, day) => { input.checked = hours.days.includes(day); });
      for (const input of inputs) input.disabled = false;
      const timing = !hours.enabled ? "Off" : active ? "Active" : "Inactive";
      const next = nextChangeLocal ? " · " + (active ? "Ends " : "Starts ") + nextChangeLocal : "";
      state.textContent = result.unreadable ? "Saved quiet hours could not be read. Defaults are shown." :
        "Saved window · " + timing + " at " + checkedAt.slice(11, 16) + next + " · " +
        hours.start + " to " + hours.end + " · " + hours.days.map(day => week[day]).join(", ");
      update();
      status.textContent = result.unreadable ? "Review and save to replace the unreadable settings." :
        result.written === false ? "Changes last only until the app closes." :
        result.written ? "Quiet hours saved." : "Quiet hours loaded.";
    }

    async function run(id) {
      const request = requests[id];
      const reply = await context.attempt(id, request);
      if (signal.aborted || reply.state === "done") return;
      if (id === hoursRead) {
        if (!revision) state.textContent = "";
        status.textContent = "Quiet hours unavailable. Reload to check.";
      } else if (reply.state === "unknown") {
        status.textContent = "Quiet hours save status unknown. Reload quiet hours to check.";
      } else if (request === requests[id]) {
        status.textContent = "Save refused or cancelled. Review your changes before retrying.";
      }
    }
    fields.addEventListener("input", update, {signal});
    read.addEventListener("click", () => run(hoursRead), {signal});
    save.addEventListener("click", () => run(hoursWrite), {signal});
    doc.getElementById("document").addEventListener("result", ({detail}) => {
      if (detail?.kind === "quietHours") show(detail);
    }, {signal});
    if (!read.disabled) initialHours.set(context, run(hoursRead));
    else state.textContent = context.registry.reason(hoursRead, context);
    return {panel, destroy() {
      life.abort();
      delete requests[hoursRead];
      delete requests[hoursWrite];
      panel.remove();
    }};
  }

  // The shell retires the standalone view when it finds a wired panel. Give the
  // panel the page's read-only adapter and mount the existing form exactly once.
  global.CCNotifications = Object.freeze({...preferences, hoursReady: context => initialHours.get(context),
    mount(root, context) {
      if (!context.requests || !context.invoke) return preferences.mount(root, context);
      hosts.set(context.requests, context);
      return {update() {}, destroy() {}};
    }
  });

  global.WorkspaceRoutes.registerExtension("notifications", "wire-notifications", (root, initial) => {
    const host = hosts.get(initial.requests);
    const doc = root.ownerDocument;
    const life = new AbortController();
    const {signal} = life;
    const drafts = new Map();
    let context = initial;
    let form, hours, pending, saved, kinds, latest;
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
        const reply = await context.attempt(id, request);
        options.signal.throwIfAborted();
        if (reply.state === "refused") return reject("Save refused or cancelled. Review your changes.");
        if (reply.state !== "done") throw Error("Save status unknown.");
        if (!reply.result.written) return reject("The change lasts only until the app closes.");
        return host.fetch(url, {method: "GET", signal: options.signal});
      } finally {
        pending = null;
      }
    }

    // A reload replaces the fieldset contents. Restore only unsaved text,
    // never a selected action or a previous confirmation.
    function restore() {
      clearRequests();
      root.querySelector(".notice-column:last-child > section")?.after(hours.panel);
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
      hours?.destroy();
      form?.destroy();
      if (!host || !context.capabilities.local || context.role !== "operator") {
        drafts.clear();
        saved = kinds = latest = null;
        status.textContent = "Open Notifications on this computer as an operator.";
        return;
      }
      hours = quietHours(doc, context);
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
      } else if (detail?.kind === "quietHours" && detail.written !== undefined) {
        form.updateQuiet(detail);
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
        hours?.destroy();
        form?.destroy();
        status.remove();
      }
    };
  });
})(globalThis);
