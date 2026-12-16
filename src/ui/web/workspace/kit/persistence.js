(function (root) {
  "use strict";

  const version = 1;
  const path = "/api/work/state";
  const reference = value => typeof value === "string" && /^[A-Za-z0-9_-]{1,128}$/.test(value);
  const dimension = value => Number.isFinite(value) && Math.abs(value) <= Number.MAX_SAFE_INTEGER;
  const clamp = (value, min, max) => Math.max(min, Math.min(value, max));

  function check(ok) {
    if (!ok) throw new TypeError("Invalid workspace state.");
  }

  function keys(value, names, exact = true) {
    check(value && typeof value === "object" && !Array.isArray(value));
    const actual = Object.keys(value);
    check((!exact || actual.length === names.length) && actual.every(key => names.includes(key)));
  }

  function freeze(value) {
    if (value && typeof value === "object") {
      for (const item of Object.values(value)) freeze(item);
      Object.freeze(value);
    }
    return value;
  }

  function fit(layout, { width, height, tokens }) {
    keys(layout, ["ratios", "dockHeight", "columns"], false);
    const px = key => parseFloat(tokens.layout[key]);
    const minimum = px("pane-min");
    if (Object.hasOwn(layout, "dockHeight")) {
      check(dimension(layout.dockHeight));
      layout.dockHeight = clamp(layout.dockHeight, px("dock-open"), height - minimum);
    }
    if (Object.hasOwn(layout, "ratios")) {
      keys(layout.ratios, ["fields", "details"], false);
      const available = width - px("splitter-target");
      for (const [key, ratio] of Object.entries(layout.ratios)) {
        check(dimension(ratio));
        const other = key === "details" ? px("list-min") : minimum;
        layout.ratios[key] = available >= minimum + other
          ? clamp(ratio, minimum / available, 1 - other / available) : clamp(ratio, 0, 1);
      }
    }
    if (Object.hasOwn(layout, "columns")) {
      check(Array.isArray(layout.columns));
      const seen = new Set();
      for (const column of layout.columns) {
        keys(column, ["id", "width", "hidden", "pinned"]);
        check(reference(column.id) && !seen.has(column.id) && dimension(column.width));
        check(typeof column.hidden === "boolean" && typeof column.pinned === "boolean");
        seen.add(column.id);
        column.width = clamp(column.width, parseFloat(tokens.density.touch["control-height"]), width);
      }
    }
  }

  function resolve(state, context) {
    for (const key of ["mode", "depth"]) {
      if (Object.hasOwn(state, key)) {
        check(typeof state[key] === "string" && /^(simple|pro)$/i.test(state[key]));
        delete state[key];
      }
    }
    keys(state, ["sessionRef", "page", "selection", "layouts", "theme", "density",
      "filterRefs", "history"]);
    check(state.sessionRef === null || reference(state.sessionRef));
    check(["dark", "light"].includes(state.theme));
    check(["default", "compact", "touch"].includes(state.density));
    for (const list of [state.history, state.filterRefs]) {
      check(Array.isArray(list) && list.every(reference));
    }
    const pages = new Map();
    for (const stage of context.catalog.stages) {
      for (const page of stage.pages) pages.set(page.slug, stage.id);
    }
    check(pages.has(state.page));
    keys(state.layouts, [...pages.keys()], false);
    for (const layout of Object.values(state.layouts)) fit(layout, context);
    keys(state.selection, ["device", "run", "file", "pane", "row"], false);
    check(Object.values(state.selection).every(reference));
    const query = new URLSearchParams();
    for (const key of context.catalog.references) {
      const ref = key === "filter" ? state.filterRefs.at(-1) : state.selection[key];
      if (ref) query.set(key, ref);
    }
    const address = "/work/" + pages.get(state.page) + "/" + state.page;
    return context.router.resolve(address + (query.toString() ? "?" + query : ""));
  }

  function mount(root, context) {
    const status = root.ownerDocument.createElement("div");
    status.setAttribute("role", "status");
    root.append(status);
    let documentRevision = context.revision;
    let revision = null;
    let latest = 0;
    let generation = 0;
    let destroyed = false;

    function show(message, warning = false) {
      status.className = warning ? "ws-persistence ws-warning" : "ws-persistence";
      status.textContent = message;
    }

    async function exchange(method, state) {
      if (destroyed) throw new Error("Workspace closed.");
      const writing = method === "PUT";
      const init = { method, cache: "no-store", credentials: "same-origin", redirect: "error" };
      const expected = revision;
      if (writing) {
        if (expected === null) throw new Error("Reload before saving.");
        const copy = structuredClone(state);
        resolve(copy, context);
        init.headers = { "Content-Type": "application/json", "X-CSRF-Token": context.csrf };
        init.body = JSON.stringify({ version, revision: expected, state: copy });
      }
      const ticket = ++generation;
      revision = null;
      show(writing ? "Saving workspace…" : "Loading workspace…");
      let failure = "Workspace unavailable. Reload to try again.";
      try {
        const response = await context.fetch(path, init);
        if (ticket !== generation) return null;
        if (!response.ok) {
          if (response.status === 409) failure = "Workspace changed. Reload before saving.";
          if ([401, 403].includes(response.status)) failure = "Access denied. Check sign-in.";
          throw new Error(failure);
        }
        const data = await response.json();
        if (ticket !== generation) return null;
        keys(data, ["version", "revision", "state", "tasks", "outdated"]);
        check(data.version === version && typeof data.outdated === "boolean");
        check(Number.isSafeInteger(data.revision) && data.revision >= latest);
        if (writing) check(data.revision === expected + 1);
        check(Array.isArray(data.tasks));
        for (const task of data.tasks) {
          keys(task, ["runId", "state"]);
          check(reference(task.runId) && ["state unknown", "Uncertain write",
            "state unknown · Uncertain write"].includes(task.state));
        }
        const route = resolve(data.state, context);
        const messages = [];
        if (data.outdated) messages.push("Older workspace settings skipped. Using defaults.");
        if (data.tasks.length) messages.push("Review unresolved runs in Tasks.");
        const success = writing ? "Workspace saved." : "Workspace loaded.";
        show(messages.join(" ") || success, !!messages.length);
        latest = data.revision;
        revision = data.revision;
        return freeze({ ...data, route });
      } catch (error) {
        if (ticket !== generation) return null;
        show(failure, true);
        throw error;
      }
    }

    return {
      load: () => exchange("GET"),
      save: state => exchange("PUT", state),
      update(next) {
        if (destroyed || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= documentRevision) return false;
        documentRevision = next.revision;
        generation++;
        revision = null;
        show("Reload workspace settings.");
        return true;
      },
      destroy() {
        destroyed = true;
        generation++;
        status.remove();
      },
    };
  }

  const api = Object.freeze({ version, mount });
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCPersistence = api;
})(globalThis);
