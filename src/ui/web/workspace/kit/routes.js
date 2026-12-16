(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.WorkspaceRoutes = factory();
})(globalThis, function () {
  "use strict";

  class LocationError extends Error {}

  function unavailable() {
    throw new LocationError("Location unavailable");
  }

  function mountComponent(component, root, context) {
    if (component.version !== 1 || typeof component.mount !== "function" ||
        !context.documentId || !Number.isSafeInteger(context.revision) || context.revision < 0) {
      throw new TypeError("Invalid component or document");
    }
    const instance = component.mount(root, Object.freeze({...context}));
    if (typeof instance?.update !== "function" || typeof instance.destroy !== "function") {
      throw new TypeError("Invalid component lifecycle");
    }
    return instance;
  }

  const extensions = new Map();
  const scripts = new Map();

  function registerExtension(slug, name, mount) {
    const key = slug + "/" + name;
    if (extensions.has(key) || typeof mount !== "function") {
      throw new TypeError("Invalid or duplicate extension: " + key);
    }
    extensions.set(key, mount);
  }

  function loadScript(doc, path, nonce) {
    if (scripts.has(path)) return scripts.get(path);
    const src = "/work/assets/" + path;
    if (Array.from(doc.scripts).some(node => node.getAttribute("src") === src)) return;
    const loaded = new Promise(resolve => {
      const script = doc.createElement("script");
      if (nonce) script.nonce = nonce;
      script.src = src;
      script.onload = () => resolve();
      script.onerror = () => {
        scripts.delete(path);
        script.remove();
        resolve();
      };
      doc.head.append(script);
    });
    scripts.set(path, loaded);
    return loaded;
  }

  function inlineSection(root, title) {
    const panel = root.ownerDocument.createElement("section");
    const heading = root.ownerDocument.createElement("h2");
    heading.textContent = title;
    const body = root.ownerDocument.createElement("div");
    panel.append(heading, body);
    root.append(panel);
    return {root: body, remove: () => panel.remove()};
  }

  function mountExtension(region, mount, context) {
    let instance;
    let current;
    function failed() {
      region.root.textContent = "Extension failed. Reopen the page to try again.";
    }
    try {
      instance = mount(region.root, context);
      if (typeof instance?.update !== "function" || typeof instance.unmount !== "function") {
        throw new TypeError("Invalid extension lifecycle");
      }
    } catch {
      instance = null;
      failed();
    }
    return {
      update(snapshot) {
        current = snapshot;
        try {
          const pending = instance?.update(snapshot);
          if (pending instanceof Promise) pending.catch(() => {
            if (current === snapshot) failed();
          });
        } catch {
          failed();
        }
      },
      unmount() {
        current = null;
        try {
          instance?.unmount();
        } catch {
          // Keep closing sibling panes even if cleanup fails.
        }
        region.remove();
      }
    };
  }

  function mountPanels(component, root, context, module, dock) {
    const host = dock ? root : root.ownerDocument.createElement("div");
    if (!dock) root.append(host);
    const page = mountComponent(component, host, context);
    const initial = Object.freeze({...context});
    const panels = module.panels.map(({name, title}) => {
      const key = module.slug + "/" + name;
      const region = dock ? dock.addExtension(module.slug + "--" + name, title)
        : inlineSection(root, title);
      return mountExtension(region, extensions.get(key), initial);
    });
    let revision = context.revision;
    let closed = false;
    return {
      __proto__: page,
      update(next) {
        if (closed || next.documentId !== initial.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= revision) return false;
        revision = next.revision;
        const result = page.update(next);
        const snapshot = Object.freeze({...next});
        for (const panel of panels) panel.update(snapshot);
        return result;
      },
      destroy() {
        if (closed) return;
        closed = true;
        for (const panel of panels) panel.unmount();
        page.destroy();
        if (!dock) host.remove();
      }
    };
  }

  function createRouter(manifest, {
    nonce,
    authorize = (_, refs) => Object.keys(refs).length === 0,
    resolvePort = () => null,
    available = manifest.modules?.map(item => item.slug)
  } = {}) {
    if (manifest.version !== 1) throw new TypeError("Unsupported route version");
    const pages = new Map();
    const installed = available && new Set(available);
    for (const stage of manifest.stages) {
      for (const page of stage.pages) {
        if (pages.has(page.slug)) throw new TypeError("Duplicate page");
        pages.set(page.slug, {...page, stage: stage.id, path: "/work/" + stage.id + "/" + page.slug});
      }
    }
    const anchors = new Map(Object.entries(manifest.anchors));
    const subtabs = new Map(Object.entries(manifest.subtabs));
    const aliases = new Map(Object.entries(manifest.aliases));

    function resolve(address, savedSubtab) {
      if (typeof address !== "string" || !/^\/(?!\/)/.test(address) || /[\\\s]/.test(address)) {
        unavailable();
      }
      const url = new URL(address, "https://workspace.invalid");
      const path = url.pathname;
      if (path !== address.split(/[?#]/, 1)[0]) unavailable();
      if (path === manifest.restricted && !url.search && !url.hash) {
        return Object.freeze({external: true, href: path});
      }

      let target, subtab, notice, port;
      const canonical = path.match(/^\/work\/([a-z-]+)\/([a-z-]+)$/);
      if (path === "/" || path === "/reform") {
        const hash = url.hash.slice(1);
        target = hash ? anchors.get(hash) : manifest.entry;
        if (hash && !target) {
          const key = hash.replace(/^subtab-/, "").replace(/[/:]/, "-");
          if (subtabs.has(key)) {
            subtab = key;
            target = subtabs.get(key);
          } else {
            target = manifest.entry;
            notice = "Unknown section. Opened Inventory.";
          }
        }
      } else if (canonical) {
        target = canonical[2];
      } else {
        const match = path.match(/^\/(terminal|device)\/([A-Za-z0-9_.-]{1,128})$/);
        if (match) {
          target = aliases.get("/" + match[1] + "/<port>");
          port = match[2];
        } else if (!path.includes("<")) {
          target = aliases.get(path);
        }
      }

      if (!target) unavailable();
      const [slug, pane] = target.split("/");
      const page = pages.get(slug);
      if (!page || (canonical && (path !== page.path || url.hash))) unavailable();
      const params = url.searchParams;
      if (port) {
        if (params.has("device")) unavailable();
        const device = resolvePort(port);
        if (typeof device !== "string") unavailable();
        params.set("device", device);
      }
      if (pane) {
        if (params.has("pane")) unavailable();
        params.set("pane", pane);
      }
      const refs = {};
      for (const key of manifest.references) {
        if (!params.has(key)) continue;
        const value = params.get(key);
        if (params.getAll(key).length !== 1 || !/^[A-Za-z0-9_-]{1,128}$/.test(value)) unavailable();
        refs[key] = value;
        params.delete(key);
      }
      if (params.toString() || (refs.pane && !Object.hasOwn(page.panes || {}, refs.pane))) {
        unavailable();
      }
      Object.freeze(refs);
      if (authorize(slug, refs) !== true) unavailable();
      const query = new URLSearchParams(refs).toString();
      const href = page.path + (query ? "?" + query : "");
      const section = refs.pane ? slug + "/" + refs.pane : slug;
      if (canonical && subtabs.get(savedSubtab) === section) subtab = savedSubtab;
      const component = page.panes?.[refs.pane];
      const dock = component === null ? refs.pane : undefined;
      let fallback;
      if (installed && (!installed.has(slug) || (component && !installed.has(component)))) {
        const anchor = subtab ? subtab.split("-")[0] : dock || page.legacy;
        if (anchor === manifest.restricted) fallback = anchor;
        else if (aliases.has(anchor)) fallback = anchor + "?workspace=legacy";
        else if (anchor === "xcomm") fallback = "/reform?workspace=legacy#device";
        else if (anchors.has(anchor)) fallback = "/reform?workspace=legacy#" + anchor;
        else unavailable();
      }
      return Object.freeze({slug, stage: page.stage, href, refs, dock, subtab, notice, fallback});
    }

    async function mountPage(slug, component, root, context, dock) {
      const module = manifest.modules?.find(item => item.page && item.slug === slug);
      for (const path of module?.extensions || []) {
        await loadScript(root.ownerDocument, path, nonce);
      }
      return module?.panels?.length ? mountPanels(component, root, context, module, dock)
        : mountComponent(component, root, context);
    }

    return Object.freeze({resolve, mountPage});
  }

  function bindHistory(host, router, show) {
    const {history, location} = host;
    let current;

    function visit(route, method) {
      if (route.external) return location.assign(route.href);
      if (route.fallback) {
        const back = current || router.resolve("/");
        if (back.fallback) unavailable();
        history.replaceState({workspaceReturn: back.href, subtab: back.subtab}, "", back.href);
        return location.assign(route.fallback);
      }
      history[method]({subtab: route.subtab}, "", route.href);
      current = route;
      show(route);
    }

    function restore() {
      const url = new URL(location.href);
      const address = url.pathname + url.search + url.hash;
      const state = history.state;
      let route;
      try {
        route = router.resolve(address, state?.subtab);
        if (state?.workspaceReturn && (state.workspaceReturn !== address || route.fallback)) {
          unavailable();
        }
      } catch (error) {
        if (!(error instanceof LocationError)) throw error;
        route = Object.freeze({...router.resolve("/"), notice: "Location unavailable. Opened Inventory."});
      }
      visit(route, "replaceState");
    }

    function resume(event) {
      if (event.persisted && history.state?.workspaceReturn) restore();
    }

    restore();
    host.addEventListener("popstate", restore);
    host.addEventListener("pageshow", resume);
    return {
      navigate: address => visit(router.resolve(address), "pushState"),
      select: address => visit(router.resolve(address), "replaceState"),
      destroy() {
        host.removeEventListener("popstate", restore);
        host.removeEventListener("pageshow", resume);
      }
    };
  }

  return Object.freeze({version: 1, createRouter, bindHistory, mountComponent, registerExtension});
});
