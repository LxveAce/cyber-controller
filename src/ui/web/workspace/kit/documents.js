(function (root) {
  "use strict";

  function validId(id) {
    return typeof id === "string" && /^[A-Za-z0-9_.-]{1,128}$/.test(id);
  }

  function newId() {
    return Array.from(crypto.getRandomValues(new Uint32Array(4)), n => n.toString(36)).join("-");
  }

  function createDocuments({host, router, documentId, revision, sessionKey, emit = () => {},
    paused = () => false}, render = () => {}) {
    const {history, location} = host;
    const scope = sessionKey ? {workspaceSession: sessionKey} : {};
    let tabs = [];
    let active;
    let destroyed = false;

    function resolve(href, subtab) {
      try {
        return router.resolve(href, subtab);
      } catch {
        return null;
      }
    }

    function local(route) {
      return route && !route.external && !route.fallback;
    }

    function tab(id, route, items = [], number = 1) {
      const used = new Set(items.filter(item => item.pageType === route.slug && item.documentId !== id)
        .map(item => item.number));
      if (!Number.isSafeInteger(number) || number < 1 || used.has(number)) number = 1;
      while (used.has(number)) number++;
      return Object.freeze({documentId: id, href: route.href, subtab: route.subtab,
        pageType: route.slug, number});
    }

    function checked(records) {
      const seen = new Set();
      const result = [];
      if (!Array.isArray(records)) return result;
      for (const item of records) {
        if (!validId(item?.documentId) || seen.has(item.documentId)) continue;
        const route = resolve(item.href, item.subtab);
        if (!local(route) || route.href !== item.href) continue;
        seen.add(item.documentId);
        result.push(tab(item.documentId, route, result, item.number));
      }
      return result;
    }

    function snapshot() {
      return Object.freeze({
        documentId, revision, documents: tabs, active: active.documentId,
        documentIds: Object.freeze(tabs.map(item => item.documentId)),
        pageType: active.route.slug, route: active.route
      });
    }

    function commit(items, id, route, method, type, changedId = id, nextRevision = revision + 1) {
      if (active && route.slug !== active.route.slug && paused(route.slug)) {
        history.replaceState({...scope, documents: tabs, active: active.documentId,
          subtab: active.route.subtab}, "", active.route.href);
        render(snapshot(), "Repeated page failure. Try again in a minute.");
        return false;
      }
      const documents = Object.freeze(items);
      history[method]({...scope, documents, active: id, subtab: route.subtab}, "", route.href);
      active = {documentId: id, route};
      tabs = documents;
      revision = nextRevision;
      const state = snapshot();
      render(state);
      emit(Object.freeze({type, ...state, documentId: changedId}));
      return true;
    }

    function leave(route) {
      if (route.external) {
        location.assign(route.href);
        return true;
      }
      const back = active?.route || resolve("/");
      if (!local(back)) return false;
      const id = active?.documentId || documentId;
      if (!active) {
        active = {documentId: id, route: back};
        tabs = Object.freeze([tab(id, back)]);
      }
      history.replaceState({...scope, workspaceReturn: back.href, subtab: back.subtab,
        active: id, documents: tabs}, "", back.href);
      location.assign(route.fallback);
      return true;
    }

    function restore() {
      const url = new URL(location.href);
      const address = url.pathname + url.search + url.hash;
      const saved = sessionKey && history.state?.workspaceSession !== sessionKey ? null : history.state;
      const returning = saved && Object.hasOwn(saved, "workspaceReturn");
      let route = resolve(address, saved?.subtab);
      const items = checked(active ? tabs : saved?.documents);
      let id = saved?.active;
      if (!route || paused(route.slug) || (returning && (saved.workspaceReturn !== address || !local(route)))) {
        const home = resolve("/");
        if (!local(home)) throw new Error("Workspace unavailable");
        route = Object.freeze({...home, notice: "Location unavailable. Opened Inventory."});
        id = items.find(item => item.href === route.href)?.documentId;
      }
      if (!local(route)) return leave(route);
      if (!validId(id)) id = (active || items.length) ? newId() : documentId;
      const index = items.findIndex(item => item.documentId === id);
      const current = tab(id, route, items, items[index]?.number);
      if (index < 0) items.push(current);
      else items[index] = current;
      return commit(items, id, route, "replaceState", "activate", id, active ? revision + 1 : revision);
    }

    function resume(event) {
      if (event.persisted && history.state?.workspaceReturn) restore();
    }

    function recover() {
      const home = resolve("/");
      if (destroyed || !local(home) || active.route.href === home.href) return false;
      const existing = tabs.find(item => item.href === home.href);
      const id = existing?.documentId || newId();
      return commit(existing ? tabs : [...tabs, tab(id, home, tabs)], id, home,
        "replaceState", "activate");
    }

    function unavailable() {
      if (active) render(snapshot(), "Document unavailable. Choose another tab.");
      return false;
    }

    function activate(id) {
      if (destroyed || id === active.documentId) return false;
      const item = tabs.find(entry => entry.documentId === id);
      if (!item) return false;
      const route = resolve(item.href, item.subtab);
      if (!local(route)) return unavailable();
      return commit(tabs, id, route, "pushState", "activate");
    }

    function open(route, duplicate) {
      if (destroyed) return false;
      if (!route) return unavailable();
      if (!local(route)) return leave(route);
      if (!duplicate) {
        const match = item => item.href === route.href && item.subtab === route.subtab;
        if (match(active.route)) {
          if (!route.notice) return false;
          return commit(tabs, active.documentId, route, "replaceState", "activate");
        }
        const existing = tabs.find(match);
        if (existing) return commit(tabs, existing.documentId, route, "pushState", "activate");
      }
      const id = newId();
      const items = tabs.slice();
      const at = duplicate ? items.findIndex(item => item.documentId === active.documentId) + 1 : items.length;
      items.splice(at, 0, tab(id, route, items));
      return commit(items, id, route, "pushState", "activate");
    }

    function select(address, event) {
      if (destroyed || event?.documentId !== active.documentId || event.revision !== revision) return false;
      const route = resolve(address, active.route.subtab);
      if (!local(route) || route.slug !== active.route.slug) return unavailable();
      const id = active.documentId;
      const items = tabs.map(item => item.documentId === id ? tab(id, route, [], item.number) : item);
      return commit(items, id, route, "replaceState", "select");
    }

    function reorder(id, to) {
      if (destroyed || !Number.isInteger(to) || to < 0 || to >= tabs.length) return false;
      const from = tabs.findIndex(item => item.documentId === id);
      if (from < 0 || from === to) return false;
      const items = tabs.slice();
      items.splice(to, 0, ...items.splice(from, 1));
      return commit(items, active.documentId, active.route, "replaceState", "reorder", id);
    }

    function close(id = active.documentId) {
      if (destroyed) return false;
      const index = tabs.findIndex(item => item.documentId === id);
      if (index < 0) return false;
      const items = checked(tabs.filter(item => item.documentId !== id));
      if (!items.length) {
        const home = resolve("/");
        if (!local(home)) return false;
        items.push(tab(newId(), home));
      }
      const next = items.find(item => item.documentId === active.documentId) || items[Math.min(index, items.length - 1)];
      const route = resolve(next.href, next.subtab);
      return commit(items, next.documentId, route, "replaceState", "close", id);
    }

    function update(next) {
      if (destroyed || next.documentId !== documentId || !Number.isSafeInteger(next.revision) ||
          next.revision <= revision || !Array.isArray(next.documentIds)) return false;
      const items = checked(next.documents);
      const current = items.find(item => item.documentId === next.active);
      if (!current || items.length !== next.documents.length || items.length !== next.documentIds.length ||
          items.some((item, i) => item.documentId !== next.documentIds[i])) return false;
      const route = resolve(current.href, current.subtab);
      if (route.slug !== next.pageType) return false;
      return commit(items, next.active, route, "replaceState", "activate", next.active, next.revision);
    }

    restore();
    host.addEventListener("popstate", restore);
    host.addEventListener("pageshow", resume);
    return Object.freeze({
      snapshot, activate, select, close, reorder, update, recover, recheck: restore,
      navigate: address => open(resolve(address), false),
      duplicate: () => open(resolve(active.route.href, active.route.subtab), true),
      destroy() {
        destroyed = true;
        host.removeEventListener("popstate", restore);
        host.removeEventListener("pageshow", resume);
      }
    });
  }

  function mount(root, context) {
    const doc = root.ownerDocument;
    const labels = new Map(context.manifest.stages.flatMap(stage =>
      stage.pages.map(page => [page.slug, page.label])));
    const strip = doc.createElement("div");
    strip.className = "ws-documents";
    const list = doc.createElement("div");
    list.setAttribute("role", "tablist");
    list.setAttribute("aria-label", "Open documents");
    const menu = doc.createElement("select");
    menu.setAttribute("aria-label", "Switch or manage tabs");
    const close = doc.createElement("button");
    close.type = "button";
    close.textContent = "Close";
    close.title = "Close active tab (Delete)";
    const notice = doc.createElement("div");
    notice.setAttribute("role", "status");
    notice.className = "ws-document-notice";
    strip.append(list, menu, close);
    root.append(strip, notice);
    let dragged;
    let state;

    function option(parent, value, label, disabled = false) {
      const item = doc.createElement("option");
      item.value = value;
      item.textContent = label;
      item.disabled = disabled;
      parent.append(item);
    }

    function render(next, message) {
      state = next;
      const focused = list.contains(doc.activeElement);
      const index = state.documentIds.indexOf(state.active);
      list.replaceChildren();
      menu.replaceChildren();
      option(menu, "", "Tabs (" + state.documents.length + ")");
      option(menu, "duplicate", "Duplicate");
      option(menu, "left", "Move left", index === 0);
      option(menu, "right", "Move right", index === state.documents.length - 1);
      const group = doc.createElement("optgroup");
      group.label = "Switch to";
      menu.append(group);
      for (const {documentId: id, href, pageType, number} of state.documents) {
        const address = new URL(href, "https://workspace.invalid");
        const name = labels.get(pageType);
        let label = number === 1 ? name : name + " (" + number + ")";
        for (const key of ["file", "run"]) {
          const value = address.searchParams.get(key);
          if (value !== null) label += " · " + (context.name?.(key, value) || key + " " + value);
        }
        const selected = id === state.active;
        option(group, "tab:" + id, label, selected);
        const button = doc.createElement("button");
        button.type = "button";
        button.draggable = true;
        button.setAttribute("role", "tab");
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
        button.title = label;
        const title = doc.createElement("span");
        title.textContent = label;
        button.append(title);
        button.onclick = () => api.activate(id);
        button.ondragstart = event => {
          dragged = id;
          event.dataTransfer.effectAllowed = "move";
        };
        button.ondragend = () => { dragged = null; };
        button.ondragover = event => {
          if (dragged) event.preventDefault();
        };
        button.ondrop = event => {
          if (!dragged) return;
          event.preventDefault();
          api.reorder(dragged, state.documentIds.indexOf(id));
          dragged = null;
        };
        list.append(button);
      }
      notice.textContent = message || state.route.notice || "";
      reveal(focused);
    }

    function reveal(focus) {
      const current = list.querySelector('[aria-selected="true"]');
      if (focus) current.focus({preventScroll: true});
      current.scrollIntoView({block: "nearest", inline: "nearest"});
    }

    const host = context.host || doc.defaultView;
    const key = "workspace.pageErrors";
    const kinds = ["Error", "Rejection", "View failed"];
    const log = doc.createElement("details");
    log.className = "ws-warning";
    let errors = [];
    try {
      const saved = JSON.parse(host.sessionStorage.getItem(key));
      if (context.sessionKey && saved?.session === context.sessionKey && Array.isArray(saved.items)) {
        errors = saved.items.filter(item => labels.has(item?.page) && kinds.includes(item.kind) &&
          Number.isSafeInteger(item.at) && item.at > 0 && item.at <= Date.now())
          .slice(-10).map(({page, kind, at}) => ({page, kind, at}));
      }
    } catch {
      // Recovery still works when session storage is disabled.
    }

    function paused(page) {
      return page !== context.manifest.entry &&
        errors.filter(item => item.page === page && Date.now() - item.at < 60000).length >= 2;
    }

    function historyNotice() {
      if (!errors.length) return;
      const title = doc.createElement("summary");
      const last = errors.at(-1);
      title.textContent = labels.get(last.page) + " failed. " +
        (paused(last.page) ? "Reopening paused for a minute. " : "") +
        "Run state unknown. Check Tasks. Page error history (" + errors.length + ")";
      log.replaceChildren(title);
      for (const {page, kind, at} of errors.slice().reverse()) {
        const row = doc.createElement("div");
        row.textContent = new Date(at).toLocaleString() + " · " + labels.get(page) +
          " · " + kind + " · Details withheld";
        log.append(row);
      }
      doc.getElementById("announcements")?.append(log);
    }

    const api = createDocuments({...context, host, paused}, render);
    historyNotice();

    function failure({detail}) {
      if (!kinds.includes(detail?.kind) || detail.documentId !== context.documentId) return;
      errors.push({page: state.pageType, kind: detail.kind, at: Date.now()});
      try {
        if (context.sessionKey) host.sessionStorage.setItem(key,
          JSON.stringify({session: context.sessionKey, items: errors.slice(-10)}));
      } catch {
        // Keep the warning on the current page if it cannot be saved.
      }
      historyNotice();
      api.recover();
    }

    function checkLink(event) {
      const link = event.target.closest?.("#navigation a");
      if (!link) return;
      const path = new URL(link.href, host.location.href).pathname;
      if (paused(path.split("/").at(-1))) {
        event.preventDefault();
        notice.textContent = "Repeated page failure. Try again in a minute.";
      }
    }

    doc.addEventListener("workspacePageFailed", failure);
    doc.addEventListener("click", checkLink);
    if (doc.body?.dataset.component === "failed") {
      failure({detail: {kind: "View failed", documentId: context.documentId}});
    }

    function keydown(event) {
      if (!state || event.defaultPrevented || event.altKey || event.metaKey || event.isComposing ||
          event.target.closest?.("input,textarea,select,[contenteditable],[role=textbox],[role=dialog],dialog")) return;
      const ids = state.documentIds;
      const index = ids.indexOf(state.active);
      const key = event.key;
      let handled;
      if (event.ctrlKey && !event.shiftKey && (key === "PageUp" || key === "PageDown")) {
        const delta = key === "PageUp" ? -1 : 1;
        handled = api.activate(ids[(index + delta + ids.length) % ids.length]);
      } else if (list.contains(event.target)) {
        if (key === "ArrowLeft" || key === "ArrowRight") {
          const to = index + (key === "ArrowLeft" ? -1 : 1);
          if (event.ctrlKey && event.shiftKey) handled = api.reorder(state.active, to);
          else if (!event.ctrlKey && !event.shiftKey) handled = api.activate(ids[to]);
        } else if (!event.ctrlKey && !event.shiftKey) {
          if (key === "Home") handled = api.activate(ids[0]);
          if (key === "End") handled = api.activate(ids.at(-1));
          if (key === "Delete") handled = api.close();
        }
      }
      if (handled) {
        event.preventDefault();
        reveal(true);
      }
    }

    doc.addEventListener("keydown", keydown);
    close.onclick = () => {
      if (api.close()) reveal(true);
    };
    menu.onchange = () => {
      const value = menu.value;
      menu.selectedIndex = 0;
      if (value.startsWith("tab:")) api.activate(value.slice(4));
      if (value === "duplicate") api.duplicate();
      if (value === "left" || value === "right") {
        api.reorder(state.active, state.documentIds.indexOf(state.active) + (value === "left" ? -1 : 1));
      }
      reveal(true);
    };
    const observer = new ResizeObserver(() => { if (state) reveal(false); });
    observer.observe(list);
    return Object.freeze({...api, destroy() {
      api.destroy();
      observer.disconnect();
      doc.removeEventListener("workspacePageFailed", failure);
      doc.removeEventListener("click", checkLink);
      log.remove();
      doc.removeEventListener("keydown", keydown);
      strip.remove();
      notice.remove();
    }});
  }

  const api = Object.freeze({version: 1, createDocuments, mount});
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCDocuments = api;
})(globalThis);
