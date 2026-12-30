(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) {
    module.exports = factory(require("./tickets.js"), require("./outcomes.js"),
      require("./panel.js"));
  } else {
    root.WorkspaceRoutes = factory(root.CCTickets, root.CCOutcomes, root.CCPanel);
    root.document?.addEventListener?.("DOMContentLoaded", async () => {
      const config = root.document.getElementById("workspace-config");
      if (!config) return;
      try {
        root.workspace = await root.WorkspaceRoutes.boot(root, ...JSON.parse(config.textContent));
      } catch (error) {
        root.console?.error("Workspace unavailable.", error);
        root.document.getElementById("command-announcement").textContent =
          error?.older === true
            ? "Workspace unavailable. The app sent a newer command list than this page can read."
            : "Workspace unavailable. Reopen the page to try again.";
      }
    }, {once: true});
  }
})(globalThis, function (CCTickets, CCOutcomes, CCPanel) {
  "use strict";

  class LocationError extends Error {}

  // What became of one command. Only "done" carries the service result. "refused" means it did
  // not run: it was never sent, its review was cancelled, a newer request replaced it before it
  // could run, or the server refused it. A refusal that tells the person why carries the same
  // words as "reason", so whoever asked need not read them back from a line every other command
  // also writes. "unknown" means it may have run and no readable reply came back.
  const REFUSED = Object.freeze({state: "refused"});
  const UNKNOWN = Object.freeze({state: "unknown"});

  function unavailable() {
    throw new LocationError("Location unavailable");
  }

  // STOP ALL cancels a question still waiting for its inputs, but a submitted command keeps its reply.
  const confirmations = new WeakMap();
  function confirmationSignal(doc) {
    const current = confirmations.get(doc);
    if (current && !current.signal.aborted) return current.signal;
    const controller = new AbortController();
    doc.addEventListener("cancelConfirmation", () => controller.abort(), {signal: controller.signal});
    confirmations.set(doc, controller);
    return controller.signal;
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

  function loadScript(doc, path, nonce, base = "/work/assets/") {
    const src = base + path;
    if (scripts.has(src)) return scripts.get(src);
    if (Array.from(doc.scripts).some(node => node.getAttribute("src") === src)) return;
    const loaded = new Promise(resolve => {
      const script = doc.createElement("script");
      if (nonce) script.nonce = nonce;
      script.src = src;
      script.onload = () => resolve();
      script.onerror = () => {
        scripts.delete(src);
        script.remove();
        resolve(false);
      };
      doc.head.append(script);
    });
    scripts.set(src, loaded);
    return loaded;
  }

  const mapAssets = "/api/work/maps/assets/";
  let libre;
  async function loadMap(doc, nonce) {
    for (const [path, base] of [["place-fallback.js", mapAssets], ["place-gl.js", mapAssets],
      ["pages/analyze/map/wire-place-view.js"]]) {
      if (await loadScript(doc, path, nonce, base) === false) {
        throw new Error("Map asset unavailable. Reopen the map to try again.");
      }
    }
  }

  function loadLibre(doc) {
    if (!libre) {
      const style = doc.createElement("link");
      style.rel = "stylesheet";
      style.href = mapAssets + "libre/maplibre-gl.css";
      const css = new Promise((resolve, reject) => {
        style.onload = resolve;
        style.onerror = () => reject(new Error("Map stylesheet unavailable."));
        doc.head.append(style);
      });
      libre = Promise.all([import("/api/work/maps/assets/libre/maplibre-gl.mjs"), css])
        .then(([module]) => module);
    }
    return libre;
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

  // A shell's invoke, mapped to the means of sending as one of its panels.
  const panelSenders = new WeakMap();

  // Mounts a described panel whose description could not be read, so its frame says so.
  function undescribed() {
    throw new Error("Panel description unavailable.");
  }

  function mountPanels(component, root, context, module, dock) {
    const host = dock || !component ? root : root.ownerDocument.createElement("div");
    if (host !== root) root.append(host);
    const page = component ? mountComponent(component, host, context) : null;
    const lanes = panelSenders.get(context.invoke);
    const description = lanes?.description(module.slug) ?? null;
    const desc = name => description?.panels.find(item => item.name === name);
    // A described panel this viewer's description leaves out has no frame at all.
    const listed = module.panels.filter(panel =>
      (!panel.scope || panel.scope === context.scope) &&
      (!panel.described || !description || desc(panel.name)));
    const keys = listed.map(({name}) => module.slug + "/" + name);
    const senders = keys.map((key, index) => listed[index].described
      ? {...lanes?.sender(key), ...lanes?.described(key, desc(listed[index].name))}
      : lanes?.sender(key));
    const own = (snapshot, index) => Object.freeze({...snapshot, ...senders[index]});
    const panels = listed.map(({name, title, described}, index) => {
      const region = described
        ? (dock && desc(name)?.dock === "side" ? dock.addExtension(module.slug + "--" + name, title)
          : inlineSection(root, title))
        : dock && (component || !name.startsWith("wire-")) ? dock.addExtension(module.slug + "--" + name, title)
          : inlineSection(root, title);
      const mount = !described ? extensions.get(keys[index])
        : description ? CCPanel.mounter(description, module.slug, name) : undescribed;
      return mountExtension(region, mount, own(context, index));
    });
    const initial = Object.freeze({...context});
    let revision = context.revision;
    let closed = false;
    return {
      __proto__: page || Object.prototype,
      update(next) {
        if (closed || next.documentId !== initial.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= revision) return false;
        revision = next.revision;
        const result = page?.update(next);
        panels.forEach((panel, index) => panel.update(own(next, index)));
        return result;
      },
      destroy() {
        if (closed) return;
        closed = true;
        for (const panel of panels) panel.unmount();
        for (const key of keys) lanes?.retire(key);
        page?.destroy();
        if (host !== root) host.remove();
      }
    };
  }

  function createRouter(manifest, {
    nonce,
    legacyPages = {},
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
      let fallback, unbuilt;
      const missing = installed && (!installed.has(slug) || (component && !installed.has(component)));
      const older = legacyPages[slug];
      if (older || (missing && older === undefined)) {
        const matches = refs.pane && !subtab ? [...subtabs].filter(([, target]) => target === section) : [];
        const key = subtab || (matches.length === 1 ? matches[0][0] : undefined);
        const legacy = "/reform?workspace=legacy#";
        if (key) fallback = legacy + "subtab-" + key;
        else if (anchors.has(dock)) fallback = legacy + dock;
        else {
          const anchor = older || page.legacy;
          let pageTab;
          if (older && older === page.legacy && anchors.get(older) !== slug) {
            const choices = [...subtabs].filter(([, target]) => target === slug);
            // Prefer the view's own bar to a nested alternative such as Pool.
            pageTab = (choices.find(([key]) => key.startsWith(older + "-")) || choices[0])?.[0];
          }
          let address;
          if (pageTab) address = legacy + "subtab-" + pageTab;
          else if (anchor === manifest.restricted) address = anchor;
          else if (aliases.has(anchor)) address = anchor + "?workspace=legacy";
          else if (anchors.has(anchor)) address = legacy + anchor;
          else unavailable();
          if (older && refs.pane) unbuilt = address;
          else fallback = address;
        }
      }
      return Object.freeze({slug, stage: page.stage, href, refs, dock, subtab, notice, fallback, unbuilt});
    }

    async function mountPage(slug, component, root, context, dock) {
      const module = manifest.modules?.find(item => (item.page || slug === "startup") && item.slug === slug);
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

  // The boards of the device picker and the app's serial stream, shared by the dock's live
  // terminal and Operate / Console. A board line is data: nothing it says changes what the
  // page says of a board, which comes from the board list alone. A board's lines reach the
  // page only while the app has taken its subscription; the app's own words about a
  // subscription come marked as its own and are shown as notices.
  function createLive(win, { csrf, devices, fetch, storage = null }) {
    const ANSWER = 5000, RETRY_FIRST = 1000, RETRY_MAX = 10000, HELD = 200;
    const key = "workspace.device";
    const valid = item => item && typeof item.id === "string" && typeof item.port === "string";
    const watchers = new Set();
    const listeners = new Map();
    const follows = new Map();
    const subscriptions = new Set();
    let boards = (Array.isArray(devices) ? devices : []).filter(valid);
    let chosen = null;
    let stream = "Stream not started";
    let socket = null;
    let renewal = null;
    let script = null;
    let reading = 0;
    let closed = false;
    // Numbers each subscription and let-go, so the app takes them in the order they were asked.
    let asks = 0;

    function loginStream(message) {
      win.dispatchEvent(new win.CustomEvent("webLoginStream", {detail: message}));
    }

    function reconnect() {
      renewal = "connecting";
      socket.connect();
    }

    function keep(port) {
      chosen = boards.some(item => item.port === port) ? port
        : boards.length === 1 ? boards[0].port : null;
    }
    let explicit = false;
    try {
      const saved = storage?.getItem(key);
      keep(saved);
      explicit = chosen !== null && chosen === saved;
    } catch { keep(null); }

    // What the stream says of a port: the app's own acknowledgement of each subscription.
    // A notice or board line never decides whether the app accepted the subscription.
    function following(port) {
      const follow = follows.get(port);
      if (!socket?.connected || !follow) return stream;
      const wait = follow.retry ? " Trying again in " + Math.round(follow.retry / 1000) + " s." : "";
      return {
        joining: "Joining the stream of " + port,
        following: stream,
        limited: "Not following " + port + ". The app is limiting requests." + wait,
        lost: "Not following " + port + ". The app did not answer." + wait,
        "not-connected": "Not following " + port + ". It is not connected.",
        unknown: "Not following " + port + ". The app does not know this port.",
        "signed-out": "Not following " + port + ". Reopen the page to sign in again.",
      }[follow.state];
    }

    function state() {
      const board = boards.find(item => item.port === chosen) || null;
      return { boards, board, stream: board ? following(board.port) : stream };
    }

    function notify() {
      const now = state();
      for (const watcher of [...watchers]) watcher(now);
    }

    // A subscription made while a watcher is being told of a change is told after it.
    let told = false;
    function soon() {
      if (told) return;
      told = true;
      queueMicrotask(() => {
        told = false;
        if (!closed) notify();
      });
    }

    function choose(id) {
      const found = boards.find(item => item.id === id || item.port === id);
      if (!found || closed) return false;
      chosen = found.port;
      explicit = true;
      try { storage?.setItem(key, chosen); } catch { /* The choice then lasts for this page. */ }
      notify();
      return true;
    }

    async function refresh(opened) {
      const ticket = ++reading;
      try {
        const response = await fetch("/api/work/boards");
        const data = response.ok ? await response.json() : null;
        if (ticket !== reading || closed || !Array.isArray(data?.devices)) return;
        // A newly opened port can replace an automatic choice of an idle board.
        // Leave the user's selection and a live terminal on their own board.
        const idle = !explicit && !state().board?.connected;
        boards = data.devices.filter(valid);
        if (idle && boards.some(item => item.port === opened && item.connected)) chosen = opened;
        if (!boards.some(item => item.port === chosen)) explicit = false;
        keep(chosen);
        notify();
      } catch {
        // The list stays as it was. The board's link is read again on the next change.
      }
    }

    // The app takes a subscription from the same budget as commands, so it can turn one
    // away. A refused or unanswered subscription is asked again, later each time.
    function join(port) {
      const old = follows.get(port);
      clearTimeout(old?.timer);
      if (!socket?.connected || !listeners.has(port)) return;
      const tries = old?.state === "following" ? 0 : old?.tries || 0;
      const follow = { state: "joining", tries, timer: null, retry: 0, held: [], lost: 0 };
      const asked = socket;
      follows.set(port, follow);
      soon();
      asked.timeout(ANSWER).emit("subscribe_serial", { port, ask: ++asks }, (error, ack) => {
        if (closed || asked !== socket || follows.get(port) !== follow) return;
        const answer = !error && ack && typeof ack === "object" ? ack : {};
        const reason = answer.reason === "signed-out" ? answer.reason
          : answer.port !== port ? "lost" : answer.following === true ? "following"
          : ["limited", "not-connected", "unknown"].includes(answer.reason) ? answer.reason : "lost";
        follow.state = reason;
        // Lines that came while the app answered are shown only once it took this subscription.
        const held = follow.held;
        follow.held = [];
        if (reason === "following") {
          if (follow.lost) {
            const lines = follow.lost === 1 ? "line" : "lines";
            deliver("notice", { port, message:
              follow.lost + " earlier " + lines + " lost while joining " + port + "." });
          }
          for (const [kind, data] of held) deliver(kind, data);
        }
        if (follow.opened && (reason === "not-connected" || reason === "unknown")) {
          join(port);
          return;
        }
        if (reason === "limited" || reason === "lost") {
          follow.retry = Math.min(RETRY_MAX, RETRY_FIRST * 2 ** follow.tries);
          follow.tries++;
          follow.timer = setTimeout(() => join(port), follow.retry);
        } else {
          follow.tries = 0;
        }
        notify();
      });
    }

    function deliver(kind, data) {
      const text = kind === "line" ? data?.line : data?.message;
      if (typeof data?.port !== "string" || typeof text !== "string") return;
      const follow = follows.get(data.port);
      // Only the app marks a notice. Board text can repeat its words.
      if (data.app === true) kind = "notice";
      else if (follow?.state === "joining") {
        if (follow.held.length === HELD) {
          follow.held.shift();
          follow.lost++;
        }
        follow.held.push([kind, data]);
        return;
      } else if (follow?.state !== "following") return;
      for (const listener of [...(listeners.get(data.port) || [])]) listener({ kind, text });
    }

    function said(words) {
      stream = words;
      notify();
    }

    function start() {
      if (socket || closed) return;
      if (typeof win.io !== "function") {
        if (script) return;
        const doc = win.document;
        script = doc.createElement("script");
        script.src = "/static/vendor/socket.io.min.js";
        script.addEventListener("load", start);
        script.addEventListener("error", () => {
          said("Stream unavailable. Reopen the page.");
          for (const events of subscriptions) events.connect_error?.();
        });
        doc.head.append(script);
        said("Stream connecting");
        return;
      }
      // Polling only: the app's server is pinned to it.
      socket = win.io({ transports: ["polling"], upgrade: false, auth: { csrf } });
      for (const events of subscriptions) {
        for (const [name, handle] of Object.entries(events)) socket.on(name, handle);
      }
      socket.on("connect", () => {
        for (const port of listeners.keys()) join(port);
        said("Stream connected");
        if (renewal) {
          renewal = null;
          loginStream("Live updates reconnected.");
        }
      });
      socket.on("disconnect", reason => {
        for (const follow of follows.values()) clearTimeout(follow.timer);
        follows.clear();
        said("Stream lost. Reconnecting.");
        if (renewal === "waiting" && reason === "io server disconnect") reconnect();
      });
      socket.on("connect_error", () => {
        said("Stream refused. Reopen the page to sign in again.");
        if (renewal) {
          // A later poll can still connect and replace this warning.
          loginStream("Live updates could not reconnect. Reopen this page to sign in again.");
        }
      });
      socket.on("serial_output", data => deliver("line", data));
      socket.on("serial_notice", data => deliver("notice", data));
      socket.on("device_connected", () => refresh());
      socket.on("serial_open", ({port}) => {
        refresh();
        const follow = follows.get(port);
        if (follow?.state === "joining") follow.opened = true;
        if (follow?.state === "not-connected" || follow?.state === "unknown") join(port);
      });
      socket.on("device_disconnected", () => refresh());
      said("Stream connecting");
    }

    function subscribe(port, listener) {
      let set = listeners.get(port);
      const first = !set;
      if (first) listeners.set(port, set = new Set());
      set.add(listener);
      start();
      if (first) join(port);
      return () => {
        set.delete(listener);
        if (!set.size && listeners.get(port) === set) {
          listeners.delete(port);
          clearTimeout(follows.get(port)?.timer);
          follows.delete(port);
          // The app stops sending this board's lines to the page.
          if (socket?.connected) socket.emit("unsubscribe_serial", { port, ask: ++asks });
        }
      };
    }

    return {
      state, choose, refresh, subscribe, door: lineDoor(win.document),
      connected: () => !!socket?.connected,
      recoverAfterLogin() {
        if (closed) return;
        if (!socket) return loginStream("Live updates are unavailable. Reopen this page.");
        // The new cookie arrives with the reply. Socket.IO waits for us on a server disconnect.
        renewal = "waiting";
        loginStream("Reconnecting live updates.");
        if (!socket.connected) reconnect();
      },
      // The name of this page's connection, which the app resolves for itself.
      socketId: () => socket?.connected ? socket.id : null,
      async hostShell() {
        const response = await fetch("/api/host-shell");
        return {...(response.ok ? await response.json() : {}), status: response.status};
      },
      requestStatus() {
        if (!socket?.connected) return false;
        socket.emit("watch_workspace_status");
        return true;
      },
      on(events) {
        subscriptions.add(events);
        if (socket) {
          for (const [name, handle] of Object.entries(events)) socket.on(name, handle);
          if (socket.connected) events.connect?.();
        } else start();
        return () => {
          subscriptions.delete(events);
          for (const [name, handle] of Object.entries(events)) socket?.off(name, handle);
        };
      },
      watch(watcher) {
        watchers.add(watcher);
        watcher(state());
        return () => watchers.delete(watcher);
      },
      destroy() {
        closed = true;
        for (const follow of follows.values()) clearTimeout(follow.timer);
        follows.clear();
        watchers.clear();
        listeners.clear();
        subscriptions.clear();
        socket?.disconnect();
      }
    };
  }

  // A typed line goes through the door in two steps. The app reads it as its command route
  // reads it, then it is sent with the command of that reading. A labelled line waits until
  // the person chooses to review it, and the shell's review asks once more.
  function lineDoor(doc) {
    // The shell says why it refused a command in its announcement line.
    const announcer = () => doc.getElementById("command-announcement");
    const quiet = () => {
      const node = announcer();
      if (node) node.textContent = "";
    };
    const why = () => (announcer()?.textContent || "").replace(/^Refused\.\s*/, "");
    return {
      async read(context, id, port, command) {
        quiet();
        const outcome = await context.attempt(id, {port, command});
        const reading = outcome.result;
        return outcome.state === "done" && reading?.kind === "lineReading" && reading.port === port &&
          reading.command === command && typeof reading.send?.id === "string" ? reading : null;
      },
      send(context, reading) {
        quiet();
        return context.attempt(reading.send.id, {port: reading.port, command: reading.command});
      },
      label(reading) {
        return [...reading.send.dangerClass, ...reading.send.qualifiers].join(" · ");
      },
      // Only a refusal is "Not sent". A line whose reply was lost may have reached the board.
      outcome(outcome, port) {
        if (outcome.state === "done") {
          return "Sent to " + port + "." + (outcome.result?.note ? " " + outcome.result.note : "");
        }
        if (outcome.state === "refused") return ("Not sent. " + why()).trim();
        return "Outcome unknown. The line may have reached " + port +
          ". Check the log before sending it again.";
      },
      refusal() {
        return ("Not read. " + why()).trim();
      }
    };
  }

  function statusFeed(win, live, headers, signal, show, failed) {
    const pollInterval = 5000;
    let last, pending, timer, request;
    let again = false;
    let waiting = false;

    function schedule() {
      win.clearTimeout(timer);
      const delay = !waiting && live.connected() ? (last?.safety?.good_for || 30) * 500 : pollInterval;
      timer = win.setTimeout(tick, delay);
    }

    function receive(next) {
      if (signal.aborted || waiting || !Number.isSafeInteger(next?.revision) ||
          !next.instance || !Number.isFinite(next.at)) return;
      const same = next.instance === last?.instance;
      if (same && next.revision < last.revision) return;
      const equal = same && next.revision === last.revision && next.operator === last.operator;
      const at = Date.now() / 1000;
      const status = {...(equal ? last : next), at};
      // Only the server can measure the age at dispatch. The page measures time since delivery.
      for (const [key, reading] of Object.entries(next)) {
        if (!Number.isFinite(reading?.at)) continue;
        const previous = equal && last[key];
        status[key] = {...(previous || reading), at: at - Math.max(0, next.at - reading.at)};
      }
      last = status;
      show(status);
      schedule();
    }

    async function readLatest() {
      do {
        again = false;
        const before = last;
        request = new AbortController();
        // Socket traffic can postpone the next poll but cannot extend an outstanding read.
        const timeout = win.setTimeout(() => {
          again = true;
          request.abort();
        }, pollInterval);
        try {
          const response = await win.fetch("/api/work/status",
            {credentials: "same-origin", cache: "no-store", headers, signal: request.signal});
          if (!response.ok) throw Object.assign(new Error("HTTP " + response.status),
            {denied: [401, 403].includes(response.status)});
          const next = await response.json();
          if (again || (last !== before && last.instance !== next.instance)) continue;
          waiting = false;
          receive(next);
        } catch (error) {
          if (!signal.aborted && !again && last === before) {
            if (error.denied && last) {
              // A viewer can sign back in at this revision with operator set to false.
              last = {instance: last.instance, revision: last.revision, operator: null};
            }
            failed("Status read failed (" + error.message + ").", error.denied, last);
          }
        } finally {
          win.clearTimeout(timeout);
        }
      } while (again && !signal.aborted && !win.document.hidden);
      pending = null;
    }

    function read() {
      return pending ||= readLatest();
    }

    function refresh() {
      // A push or an earlier request may predate the command that just settled.
      waiting = true;
      schedule();
      if (pending) again = true;
      return read();
    }

    function tick() {
      if (signal.aborted) return;
      schedule();
      if (!win.document.hidden) return read();
    }

    const off = live.on({workspace_status: receive, safety_changed: read,
      connect: live.requestStatus, disconnect: tick});
    win.document.addEventListener("visibilitychange", () => {
      if (!win.document.hidden) tick();
    }, {signal});
    signal.addEventListener("abort", () => { win.clearTimeout(timer); request?.abort(); off(); }, {once: true});
    tick();
    return refresh;
  }

  async function boot(win, initial, catalog) {
    const doc = win.document;
    const get = id => doc.getElementById(id);
    const life = new AbortController();
    const {signal} = life;
    // The picker's boards stay out of the page snapshot. Pages read their own device lists.
    const {csrf, names, route, devices: boards, disconnected = [], readOnlyTables = [], ...identity} = initial;
    function capabilities(server) {
      return {...server, detach: server.detach !== false && !!win.CCDetach &&
        typeof win.open === "function" && !win.opener};
    }
    identity.capabilities = capabilities(identity.capabilities);
    const fileHref = ref => "/work/analyze/packets?file=" + encodeURIComponent(ref);
    const allowedFiles = new Set((initial.openFiles || []).map(fileHref));
    const nonce = doc.querySelector("script[nonce]")?.nonce;
    const {legacyPages = {}} = initial;
    const router = createRouter(catalog, {
      legacyPages,
      nonce,
      authorize: (slug, refs) => !Object.keys(refs).length ||
        (slug === "packets" && Object.keys(refs).length === 1 &&
          refs.file && allowedFiles.has(fileHref(refs.file))) ||
        (slug === route.slug && JSON.stringify(refs) === JSON.stringify(route.refs))
    });
    if (win.location.hash && ["/", "/reform"].includes(win.location.pathname)) {
      const target = router.resolve(win.location.pathname + win.location.hash);
      if (!target.notice) {
        win.location.replace(target.fallback || target.href);
        return;
      }
    }
    const {fallback, unbuilt} = legacyPages[route.slug] ? router.resolve(route.href) : {};
    if (fallback) {
      win.location.replace(fallback);
      return;
    }
    const headers = {"X-Workspace-Document": initial.documentId};
    let wireRevision = initial.revision;
    const requests = Object.create(null);
    const model = {readOnly: initial.readOnly, result: null};
    const views = [];
    const resultViews = [];
    let grid, resultGrid;
    const status = get("command-announcement");
    let announcedRefusal;
    if (route.slug === "packets" && win.location.hash === "#choose-capture") {
      identity.notice = "This link is unavailable. Choose the local capture again.";
      win.history.replaceState(win.history.state, "", route.href);
    } else if (["drive", "library"].includes(route.slug) && win.location.hash === "#choose-recording") {
      identity.notice = "That recording is not here. Choose one from the list.";
      win.history.replaceState(win.history.state, "", route.href);
    }
    const host = get("document");
    const stage = catalog.stages.find(item => item.id === route.stage);
    const page = stage.pages.find(item => item.slug === route.slug);
    const appearance = win.CCTheme.create(doc, initial.display, {signal});
    const display = () => {
      const {theme, density} = appearance.read();
      return {appearance, theme, density};
    };
    let snapshot = {...identity, ...display(), connected: true, page: page.label,
      breadcrumb: stage.label + " / " + page.label, prerequisites: identity.capabilities,
      localOnly: identity.capabilities.localOnly, madeHere: identity.capabilities.madeHere,
      router, requests, invoke, attempt, stopOnLeave, emit, get: readReport, document: model, selectedRows,
      request: command => requests[command.id] || {}, inputHint};

    // Menus and the palette have no line editor or board checklist of their own.
    function inputHint(id) {
      // A described panel knows which of its fields are still open.
      const open = CCPanel.hint(id);
      if (open != null) return open || undefined;
      if (id === "preferences.bleSave") return "Use Save storage choice in Preferences to confirm this change.";
      if (/^broadcast\.transmit(Lab|Illegal)?$/.test(id) && !requests[id]?.verb) {
        return "Plan an intent on Broadcast after checking the boards.";
      }
      if (requests[id]) return;
      if (/^listen\.(start|receive|retune|beginAudio|logAudio)$/.test(id)) {
        return "Choose a receiver and frequency in Listen and acknowledge its notice.";
      }
      if (/^console\.send(Lab|Illegal|Change)?$/.test(id)) return "Choose a board and enter the line in Console.";
      if (/^terminal\.line(Lab|Illegal|Change)?$/.test(id)) return "Choose a board and enter the line in Terminal.";
      if (id === "terminal.reopen") return "Choose This computer in Terminal and open the shell there.";
      if (id === "terminal.run") return "Choose This computer in Terminal and enter the line there.";
    }
    let pending;
    const reads = CCTickets.createReads();
    // Only the act that is asking or reviewing can be ended, and the open dialog is its own.
    const gate = CCTickets.createGate({ended: () => pending?.close()});
    // The panel each command was sent from. The event's own shape is fixed by the registry.
    const askedBy = new WeakMap();
    let palette;
    let dock;
    let detacher;
    // The boards of the device picker and the serial stream the terminal and Console read.
    let storage = null;
    try { storage = win.sessionStorage; }
    catch (error) { win.console.error("Workspace session storage unavailable.", error); }
    const outcomes = CCOutcomes.mount(get("announcements"), {
      fetch: (url, options) => win.fetch(url, options), csrf, headers, storage,
      session: initial.receiptKey, signal,
      announce: message => { status.textContent = message; }
    });
    const live = createLive(win, {csrf, devices: boards, storage,
      fetch: path => win.fetch(path,
        {credentials: "same-origin", cache: "no-store", headers, signal})});
    snapshot.live = live;
    let viewport;
    const mapReads = new Map();
    let resources = new AbortController();
    let mapUsed = false;
    function subscribe(type, listener) {
      const handler = event => listener(event.detail);
      host.addEventListener(type, handler, {signal});
      return () => host.removeEventListener(type, handler);
    }
    const places = Object.freeze({
      load: () => loadMap(doc, nonce),
      libre: () => loadLibre(doc),
      assets: mapAssets,
      select: selectRow,
      onSelection: listener => subscribe("workspace-row", listener),
      onResult: listener => subscribe("workspace-map", listener),
      resource, interactive, close: closeMap
    });
    snapshot.places = places;
    doc.addEventListener("visibilitychange", () => {
      if (doc.visibilityState === "hidden") closeMap();
    }, {signal});
    // The frame says a page failed right after its cancelConfirmation, before any reply can come.
    doc.addEventListener("workspacePageFailed", () => reads.retireAll(), {signal});
    let refreshStatus;
    const frame = win.WorkspaceFrame.mount(doc, {initial: snapshot, invoke, emit: frameEvent, requestWithdrawal, outcomes,
      refreshStatus: () => refreshStatus?.(),
      openAlerts: (id, from) => dock.openAlerts(id, from),
      fetch: (url, options) => win.fetch(url, options), csrf: () => csrf});
    views.push(frame);
    function drawBoards({boards: listed, board}) {
      // Owner reports can cover just one device. Keep the full picker and its gate state.
      if (route.slug === "inventory" && snapshot.devices) {
        const fleet = new Map(snapshot.devices.map(row => [row.id, row]));
        listed = listed.map(item => {
          const row = fleet.get(item.id);
          if (!row || row.connected !== item.connected) return item;
          const owner = [...(row.owners || []), ...(row.reserved ? ["Reserved"] : [])].join(", ");
          return {...item, owner};
        });
      }
      frame.setDevices?.(listed, board?.id ?? null);
    }
    const unwatch = live.watch(drawBoards);
    doc.addEventListener("deviceChanged", ({detail}) => {
      if (detail?.documentId === snapshot.documentId) live.choose(detail.deviceId);
    }, {signal});
    views.push({update() {}, destroy() { unwatch(); live.destroy(); }});
    win.addEventListener("pagehide", destroy, {signal, once: true});
    snapshot.registry = await win.CCMenus.load((path, options) =>
      win.fetch(path, {...options, headers, signal}), names);
    if (signal.aborted) return;

    let closeView;
    function updateClose(next) {
      const permitted = next.host === "webview" || next.host === "qtwebengine" ||
        next.host === "browser" && next.capabilities.canQuitFallback === true;
      if (!permitted || next.registry.reason("window.quit", next)) {
        closeView?.destroy();
        closeView = undefined;
      } else if (closeView) {
        closeView.update(next);
      } else {
        closeView = mountComponent(win.CCWindow, get("announcements"), {
          ...next, closeOnly: true, csrf: () => csrf,
          async fetch(url, options) {
            const sent = snapshot;
            const response = await win.fetch(url, {...options, signal});
            if (snapshot === sent && sent.capabilities.canQuitFallback &&
                (response.status === 401 || response.status === 404)) {
              update({documentId: sent.documentId, revision: wireRevision,
                capabilities: {...sent.capabilities, canQuitFallback: false}});
            }
            return response;
          },
        });
      }
    }
    updateClose(snapshot);
    views.push({update: updateClose, destroy() { closeView?.destroy(); }});

    async function loadContext(extra = {}) {
      let state;
      const registry = await win.CCMenus.load(async (path, options) => {
        const response = await win.fetch(path, {...options, signal,
          headers: {...headers, "X-Workspace-Refresh": "1", ...extra}});
        if (!response.ok) return response;
        const data = await response.json();
        state = data.document;
        return Response.json(data.registry);
      }, names);
      return {registry, state};
    }

    async function refresh(valid, id) {
      const {registry, state} = await loadContext();
      if (!valid() || state?.documentId !== snapshot.documentId ||
          !Number.isSafeInteger(state.revision)) return;
      // Service revisions are digests. Panel updates need a monotonic sequence.
      closeMap();
      wireRevision = state.revision;
      state.capabilities = capabilities(state.capabilities);
      snapshot = {...snapshot, ...state, ...display(), registry,
        revision: snapshot.revision + 1,
        prerequisites: state.capabilities, localOnly: state.capabilities.localOnly,
        madeHere: state.capabilities.madeHere};
      reads.retireAll();
      gate.advance("document");
      allowedFiles.clear();
      for (const ref of state.openFiles || []) allowedFiles.add(fileHref(ref));
      composed.files(restoreFiles());
      tabs?.recheck();
      for (const view of views) view.update?.(snapshot);
      return refuse(id, "The page changed. Check the updated selection and try again.", "Refused. ");
    }

    async function requestWithdrawal(data) {
      gate.advance("act");
      const ticket = reads.take("shell", "withdraw");
      const confirmation = confirmationSignal(doc);
      const refused = {status: 0, body: {error: "Withdrawal unavailable. Check the board and Stop results."}};
      try {
        const {registry, state} = await loadContext({"X-Workspace-Owed": "1"});
        if (confirmation.aborted) return {status: 0, body: {error: "Withdrawal cancelled."}};
        if (!reads.current(ticket) || signal.aborted || state?.documentId !== snapshot.documentId ||
            state.revision !== wireRevision || state.context !== "owed") return refused;
        const access = {...snapshot, ...state, registry, revision: snapshot.revision,
          prerequisites: state.capabilities};
        const event = {...addressed("withdraw", data), registryRevision: registry.revision};
        // The frame draws this result, and says so by calling shown.
        let shown;
        const outcome = await settle(event, true, false, access, entry => {
          shown = () => outcomes.shown(entry);
        });
        if (outcome.state === "done") return {...outcome.result, shown};
        if (outcome === UNKNOWN) return {status: 0, shown};
        return {status: 0, body: {error: "Withdrawal not completed. Check Stop results."}, shown};
      } catch (error) {
        if (error?.older === true) refused.body.error += " " + error.message;
        return refused;
      }
    }

    function add(parent, tag, text) {
      const node = doc.createElement(tag);
      if (text != null) node.textContent = text;
      parent.append(node);
      return node;
    }

    function destroy() {
      if (signal.aborted) return;
      closeMap();
      reads.retireAll();
      gate.advance("closed");
      life.abort();
      outcomes.destroy();
      for (const view of resultViews.splice(0)) view.destroy();
      pending?.close();
      for (const view of views.reverse()) view.destroy();
      host.replaceChildren();
      get("navigation").replaceChildren();
    }

    // Opens the dialog before it returns, so nothing can end the act between the check that
    // it is still wanted and the question.
    function review(command, data, {consequences, withheld: secrets}) {
      pending?.close();
      if (command.id === "withdraw") return frame.confirmWithdrawal(data, consequences);
      const dialog = pending = add(doc.body, "dialog");
      add(dialog, "h2", command.label);
      add(dialog, "p", [...command.dangerClass, ...command.qualifiers].join(" · "));
      add(dialog, "pre", consequences);
      const withheld = new Set(command.outputs.flatMap(output => output.redact));
      for (const name of Array.isArray(secrets) ? secrets : []) withheld.add(name);
      const draft = drafts.get(command.id);
      let details = data;
      if (draft && withheld.has(draft) && typeof data[draft] === "string") {
        add(dialog, "pre", data[draft]);
        details = {...data};
        delete details[draft];
      }
      add(dialog, "pre", JSON.stringify(details, (key, value) =>
        withheld.has(key) || stagedKeys.has(value) ? "[withheld]" : value, 2));
      const cancel = add(dialog, "button", "Cancel");
      const accept = add(dialog, "button", "Confirm");
      const stop = add(dialog, "button", "STOP ALL");
      stop.className = "emergency";
      stop.onclick = () => invoke("stop-all", {});
      return new Promise(resolve => {
        // The browser reports a closed dialog only with its next frame, and a key can arrive
        // before that. The answer is taken at the press, so the act is over or sent by then.
        const answer = value => {
          if (!dialog.open) return;
          dialog.close(value);
          resolve(value === "confirm");
        };
        cancel.onclick = () => answer("");
        accept.onclick = () => answer("confirm");
        dialog.oncancel = () => answer("");
        dialog.onclose = () => {
          dialog.remove();
          if (pending === dialog) pending = null;
          resolve(dialog.returnValue === "confirm");
        };
        dialog.showModal();
        cancel.focus();
      });
    }

    // Replies to commands sent from the menus, the palette and the toolbar show as tables here.
    // A page draws the replies to its own commands.
    function emit(name, event, own = true) {
      if (name?.type === "invoke") {
        if (name.command.id === "context.filter" && filterInput) {
          filterInput.value = name.command.request.expression;
          requests[name.command.id] = name.command.request;
        }
        return deliver(name.command, own);
      }
      // A page sends this when its request changed. Its open review and the reads asked for the
      // old request are dropped. The reply of a command that may have run is still shown.
      if (name === "cancelConfirmation") {
        closeMap();
        reads.retireAll();
        gate.advance("edit");
      }
      if (name === "invoke" && pickers.has(event.id)) return CCPanel.focus(event.id);
      if (name === "invoke") return deliver(event, true);
      if (name === "openDock") dock?.open(event.pane, doc.activeElement);
      if (name === "reconnect") win.location.reload();
    }

    // The frame sends cancelConfirmation for STOP ALL, where reads go on, and for a failed page,
    // whose reads are dropped when its failure is announced.
    function frameEvent(name, detail) {
      if (name !== "cancelConfirmation") return emit(name, detail);
      closeMap();
      gate.advance("stop");
    }

    function addressed(id, data) {
      return {id, request: structuredClone(data), documentId: snapshot.documentId,
        revision: snapshot.revision, registryRevision: snapshot.registry.revision};
    }

    function invoke(id, data = requests[id] || {}) {
      return deliver(addressed(id, data));
    }

    // The same invoke and attempt, sent as one panel's, so a newer read replaces only that
    // panel's read of the same command.
    function sender(panel) {
      const from = event => {
        askedBy.set(event, panel);
        return event;
      };
      return {
        invoke: (id, data = requests[id] || {}) => deliver(from(addressed(id, data))),
        attempt: (id, data = requests[id] || {}) =>
          settle(from(addressed(id, data)), id === "preferences.bleStorage")
      };
    }
    // The command ids a mounted described panel owns, and who hears their outcomes when the
    // menu, the palette or a shortcut sends them.
    const owned = new Map();
    const hearing = new Map();

    const stagedKeys = new Set();
    const pickers = new Set();
    const drafts = new Map();

    function transfer(command, field, file, progress, done, first) {
      const xhr = new win.XMLHttpRequest();
      xhr.open("POST", "/api/work/stage");
      const values = {...headers, "X-CSRF-Token": csrf, "X-Workspace-Revision": String(wireRevision),
        "X-Stage-Command": command, "X-Stage-Field": field};
      if (first) values["X-Stage-First"] = first;
      for (const [key, value] of Object.entries({...values, "X-Filename": encodeURIComponent(file.name),
        "Content-Type": "application/octet-stream"})) xhr.setRequestHeader(key, value);
      xhr.responseType = "json";
      xhr.upload.onprogress = event => progress(event.loaded);
      xhr.onloadend = () => {
        const reply = xhr.response;
        if (xhr.status === 200 && /^[a-f0-9]{64}$/.test(reply?.key) && reply.size === file.size) {
          stagedKeys.add(reply.key);
          return done(reply, () => win.fetch("/api/work/stage/clear", {
            method: "POST", credentials: "same-origin", headers: {...values, "Content-Type": "application/json"},
            body: JSON.stringify({key: reply.key})
          }).then(response => response.ok, () => false));
        }
        const reason = {401: "Sign in and reopen this page.", 403: "Sign in and reopen this page.",
          429: "Rate limited."};
        done({error: reply?.error || reason[xhr.status] || (xhr.status === 0
          ? "The file did not arrive. Choose it again." : "The file changed or stopped arriving, so choose it again.")});
      };
      xhr.send(file);
      return () => xhr.abort();
    }

    function described(panel, description) {
      const listeners = new Set();
      hearing.set(panel, listeners);
      for (const command of description?.commands || []) {
        owned.set(command.id, panel);
        if (command.load === "edit" && command.request.length === 1 && (command.request[0].type === "file"
            || command.request[0].of?.type === "file"))
          pickers.add(command.id);
      }
      const from = event => {
        askedBy.set(event, panel);
        return event;
      };
      return {
        showDraft: (id, field) => drafts.set(id, field),
        transfer, staged: value => stagedKeys.has(value),
        async send(id, request, op) {
          try {
            return await outcome(from(addressed(id, request)), {quiet: true});
          } catch (error) {
            win.console.error("Panel send failed.", op, error);
            return told(refuse(id, "Check the command inputs and try again."), {state: "refused",
              requestId: null, code: "invalid", reason: "Check the command inputs and try again."});
          }
        },
        edited() {
          gate.advance("edit");
          reads.retire(panel);
        },
        // *stamp* is called with the id and the request when the shell sends one of this
        // panel's commands. What it gives comes back with the outcome, so the panel can tell
        // what happened since the send.
        onOutcome(listener, stamp = () => undefined) {
          const entry = {listener, stamp};
          listeners.add(entry);
          return () => listeners.delete(entry);
        },
        describe: () => describe(panel.split("/")[0], true)
      };
    }

    function forget(panel) {
      reads.retire(panel);
      hearing.delete(panel);
      for (const [id, owner] of owned) if (owner === panel) {
        owned.delete(id);
        pickers.delete(id);
        drafts.delete(id);
      }
    }

    const descriptions = new Map();
    async function describe(slug, again = false) {
      if (!again && descriptions.has(slug)) return descriptions.get(slug);
      let found = null;
      try {
        const response = await win.fetch("/api/work/describe?page=" + encodeURIComponent(slug),
          {credentials: "same-origin", cache: "no-store", headers, signal});
        if (!response.ok) throw new Error("Describe returned HTTP " + response.status);
        found = await response.json();
        if (found?.version !== 1 || found.page !== slug || !Array.isArray(found.panels)) {
          throw new Error("Unreadable description.");
        }
      } catch (error) {
        if (!signal.aborted) win.console.error("Panel description unavailable.", slug, error);
        found = null;
      }
      descriptions.set(slug, found);
      return found;
    }

    panelSenders.set(invoke, {sender, described, retire: forget,
      description: slug => descriptions.get(slug) ?? null});

    function requestId() {
      const bytes = crypto.getRandomValues(new Uint8Array(16));
      return Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
    }

    function postCommand(body, options, extra, id = requestId()) {
      return win.fetch("/api/work/invoke", {
        method: "POST", credentials: "same-origin", cache: "no-store", body, ...options,
        headers: {...headers, "Content-Type": "application/json", "X-CSRF-Token": csrf,
          "X-Workspace-Request": id, ...extra}
      });
    }

    async function stopOnLeave(id, data, confirmed) {
      const event = {...addressed(id, data), revision: wireRevision};
      const request = requestId();
      const command = snapshot.registry.commands.find(item => item.id === id);
      const key = outcomes.sent({requestId: request, label: command?.label || id, page: page.label,
        leaving: {id, documentId: event.documentId}});
      try {
        const response = await postCommand(JSON.stringify(event),
          {keepalive: true, mode: "same-origin", redirect: "error"}, {}, request);
        if (!response.ok) throw new Error("Stop returned HTTP " + response.status);
        const reply = await response.json();
        if (reply.requestId !== request || reply.id !== id || reply.documentId !== event.documentId ||
            !confirmed(reply.result)) {
          throw new Error("Missing stop confirmation.");
        }
        outcomes.shown({key, requestId: request, heard: true}, {leaving: true});
      } catch (error) {
        win.console.error("Stop on leaving was not confirmed.", error);
        if (!signal.aborted) status.textContent = "Stop on leaving was not confirmed.";
      } finally {
        if (!signal.aborted) frame.refreshSafety?.();
      }
    }

    function attempt(id, data = requests[id] || {}) {
      // The storage panel consumes its own startup read. It must not replace the
      // display settings in Raw when its reply arrives second.
      return settle(addressed(id, data), id === "preferences.bleStorage");
    }

    function closeMap() {
      for (const read of mapReads.values()) read.abort();
      mapReads.clear();
      viewport?.abort();
      viewport = null;
      resources.abort();
      resources = new AbortController();
      if (!mapUsed) return;
      mapUsed = false;
      win.fetch("/api/work/maps/close", {method: "POST", credentials: "same-origin",
        mode: "same-origin", redirect: "error", keepalive: true,
        headers: {...headers, "X-CSRF-Token": csrf}}).catch(() => {});
    }

    function local() {
      return !signal.aborted && snapshot.capabilities.local === true &&
        snapshot.role === "operator";
    }

    async function resource(kind, lease) {
      if (!local() || !["raster", "vector", "projection"].includes(kind) ||
          typeof lease !== "string" || !/^[A-Za-z0-9_-]{32}$/.test(lease)) unavailable();
      mapUsed = true;
      const active = resources.signal;
      const response = await win.fetch("/api/work/maps/" + kind, {
        credentials: "same-origin", mode: "same-origin", redirect: "error", cache: "no-store",
        signal: active, headers: {...headers, "X-Workspace-Revision": String(wireRevision),
          "X-Map-Lease": lease}
      });
      const mime = response.headers.get("Content-Type")?.split(";")[0];
      const allowed = {raster: ["image/png", "image/jpeg"], projection: ["application/json"],
        vector: ["application/vnd.mapbox-vector-tile"]};
      if (!response.ok || !allowed[kind].includes(mime)) unavailable();
      const result = kind === "projection" ? await response.json() : await response.arrayBuffer();
      if (active.aborted) unavailable();
      return result;
    }

    async function interactive(batch) {
      if (!local() || !win.navigator.onLine || route.slug !== "map" ||
          snapshot.scope !== "map-files" || doc.visibilityState !== "visible" ||
          !doc.hasFocus() || batch?.foreground !== true || batch.manual !== true) unavailable();
      mapUsed = true;
      viewport?.abort();
      viewport = new AbortController();
      const active = viewport.signal;
      const response = await win.fetch("/api/work/maps/interactive", {
        method: "POST", credentials: "same-origin", mode: "same-origin", redirect: "error",
        referrerPolicy: "origin", cache: "no-store", signal: active, body: JSON.stringify(batch),
        headers: {...headers, "Content-Type": "application/json", "X-CSRF-Token": csrf,
          "X-Workspace-Revision": String(wireRevision)}
      });
      if (!response.ok) unavailable();
      const result = await response.json();
      if (active.aborted || result.view !== batch.view) unavailable();
      return result;
    }

    async function readMap(event, ticket) {
      if (!local() || event.revision !== snapshot.revision) return REFUSED;
      mapUsed = true;
      // Only a newer read of the same panel and command makes this request useless.
      const key = JSON.stringify([ticket.panel, ticket.id]);
      mapReads.get(key)?.abort();
      const read = new AbortController();
      mapReads.set(key, read);
      const active = read.signal;
      const revision = wireRevision;
      try {
        const response = await postCommand(JSON.stringify({...event, revision}),
          {mode: "same-origin", redirect: "error", signal: active});
        const reply = await response.json();
        if (active.aborted || !reads.current(ticket) || reply.stale ||
            (response.ok && reply.revision !== revision)) {
          return {state: "stale"};
        }
        if (reply.reference) {
          status.textContent = reply.error;
          return UNKNOWN;
        }
        if (reply.interrupted) return UNKNOWN;
        if (!response.ok || reply.id !== event.id || reply.documentId !== event.documentId) {
          return REFUSED;
        }
        const detail = Object.freeze({documentId: event.documentId, revision: event.revision,
          id: event.id, result: reply.result});
        host.dispatchEvent(new win.CustomEvent("workspace-map", {detail}));
        return {state: "done", result: reply.result};
      } catch {
        return active.aborted ? {state: "stale"} : UNKNOWN;
      } finally {
        if (mapReads.get(key) === read) mapReads.delete(key);
      }
    }

    // Older panels request these specific reports. Other URLs have no adapter.
    async function readReport(path) {
      if (path === "/api/health/inventory") return invoke("health.refreshInventory", {});
      if (path === "/api/lora/state") return invoke("lora.refresh", {});
      if (path === "/api/nodes-status") return invoke("nodes.refresh", {});
      if (path === "/api/device/relayed-firmware" && route.slug === "nodes" &&
          !snapshot.registry.reason("nodes.refresh", snapshot)) {
        const response = await win.fetch("/api/device/relayed-firmware", {
          credentials: "same-origin", cache: "no-store", signal
        });
        if (!response.ok) throw Object.assign(new Error("Unavailable"), {status: response.status});
        return response.json();
      }
      throw new Error("Unknown report");
    }

    async function deliver(event, own = false) {
      return (await settle(event, false, own)).result;
    }

    function lost() {
      status.textContent = "Interrupted. State unknown. Check the log before trying again.";
      return UNKNOWN;
    }

    function refusedFor(reason) {
      return Object.freeze({state: "refused", reason});
    }

    function refuse(id, reason, lead = "") {
      status.textContent = lead + reason;
      announcedRefusal = {id, node: status.firstChild};
      return refusedFor(reason);
    }

    function offerReopen(reason) {
      status.textContent = "Refused. " + reason + " ";
      const reopen = add(status, "button", "Reopen page");
      reopen.type = "button";
      reopen.onclick = () => emit("reconnect");
      return refusedFor(reason);
    }

    function canSend(command) {
      if (win.navigator.onLine || command.dangerClass.includes("STOP")) return true;
      const loopback = ["127.0.0.1", "localhost", "::1", "[::1]"].includes(win.location?.hostname);
      const mapHost = route.slug === "map" ||
        Object.keys(snapshot.capabilities).some(key => key.startsWith("placeRead."));
      if (loopback && !mapHost) return true;
      // Coverage uses the host output. Other local map reads go through readMap.
      if (loopback && local() && route.slug === "map" && command.page === "map" &&
          command.id === "map.coverage" && command.dangerClass.length === 1 &&
          command.dangerClass[0] === "READ") return true;
      return false;
    }

    function offline(id) {
      return refuse(id, "Offline. Command was not sent.");
    }

    // What settle has always returned for each detailed outcome, so its callers see no change.
    const legacy = new WeakMap();
    function told(said, detail) {
      const frozen = Object.freeze({...detail});
      legacy.set(frozen, said);
      return frozen;
    }

    // The detail of an outcome that came from no reply of the server.
    function detailOf(said, requestId = null) {
      if (legacy.has(said)) return said;
      if (said.state === "done") return told(said, {state: "done", requestId, result: said.result});
      if (said === UNKNOWN) return told(said, {state: "unknown", requestId});
      if (said.state === "refused" && said.reason) {
        return told(said, {state: "refused", requestId, code: "invalid", reason: said.reason});
      }
      return told(said, {state: "lost", why: said.state === "stale" ? "superseded" : "cancelled"});
    }

    // The one way a command is sent and its reply read. Resolves to an Outcome: done, refused
    // with the server's code and field, unknown, or lost when it is no longer an answer.
    async function outcome(event, {quiet = false, own = false, access = snapshot, onResult = outcomes.shown} = {}) {
      const panel = !askedBy.get(event) && owned.get(event.id);
      const stamps = new Map(Array.from((panel && hearing.get(panel)) || [], entry =>
        [entry, entry.stamp(event.id, event.request)]));
      const result = await settled(event, quiet, own, access, onResult);
      if (result.state === "refused" && !signal.aborted) {
        host.dispatchEvent(new win.CustomEvent("workspaceCommandRefused", {detail: event.id}));
      }
      if (result.state === "unknown" && !signal.aborted) {
        host.dispatchEvent(new win.CustomEvent("workspaceCommandUnknown", {detail: event.id}));
      }
      if (panel) {
        const heard = {type: "outcome", op: event.id, command: event.id,
          requestId: result.requestId ?? null, outcome: result};
        for (const entry of hearing.get(panel) || []) {
          try { entry.listener({...heard, stamp: stamps.get(entry)}); }
          catch (error) { win.console.error("Panel outcome listener failed.", error); }
        }
      }
      return result;
    }

    async function settled(event, quiet, own, access, onResult) {
      if (signal.aborted) return told(REFUSED, {state: "lost", why: "cancelled"});
      if (event.id === "stop-all") {
        gate.advance("stop");
        for (const dialog of doc.querySelectorAll("dialog[open]:not(#first-use)")) dialog.close();
        return detailOf({state: "done", result: await frame.requestStop()});
      }
      const mapCommand = snapshot.capabilities["placeRead." + event.id] === true;
      let command;
      try {
        command = access.registry.resolve(event, access);
      } catch {
        command = access.registry.commands?.find(item => item.id === event.id);
        const said = mapCommand ? REFUSED : refuse(event.id, access.registry.reason(event.id, access) ||
          "Check the command inputs and reopen the menu.");
        refreshAfter(command);
        return detailOf(said);
      }
      try {
        return detailOf(await runCommand(event, command, mapCommand, quiet, own, onResult));
      } finally {
        refreshAfter(command);
      }
    }

    async function settle(event, quiet = false, own = false, access = snapshot, onResult = outcomes.shown) {
      return legacy.get(await outcome(event, {quiet, own, access, onResult}));
    }

    function refreshAfter(command) {
      if (!signal.aborted && command?.dangerClass.some(name => name !== "READ")) {
        frame.refreshSafety?.();
      }
    }

    async function runCommand(event, command, mapCommand, quiet, own, onResult) {
      if (mapCommand) {
        if (command.page !== route.slug || command.confirmation !== "none" ||
            command.dangerClass.length !== 1 || command.dangerClass[0] !== "READ") return REFUSED;
        return readMap(event, reads.take(askedBy.get(event) || "shell", command.id));
      }
      if (command.id === "palette") return {state: "done", result: palette.open()};
      if (command.id === "window.quit") {
        if (!closeView) return REFUSED;
        return {state: "done", result: await closeView.invoke(command.id)};
      }
      if (command.id === "detach" || command.id === "redock") {
        return detacher ? {state: "done", result: detacher.invoke(event)} : REFUSED;
      }
      if (!canSend(command)) {
        return told(offline(event.id), {state: "refused", requestId: null, code: "offline",
          reason: "Offline. Command was not sent."});
      }
      const panel = askedBy.get(event) || "shell";
      const lane = CCTickets.laneOf(command);
      if (lane === "stop") {
        gate.advance("stop");
        confirmations.get(doc)?.abort();
      }
      const ticket = lane === "read" ? reads.take(panel, command.id) : null;
      const act = lane === "act" ? gate.begin(command, panel) : null;
      if (act?.refused) {
        return told(refuse(event.id, act.refused), {state: "refused", requestId: null, code: "gate",
          reason: act.refused});
      }
      let said = UNKNOWN;
      try {
        const result = await exchange(event, command, quiet, own, ticket, act);
        said = legacy.get(result.outcome);
        if (result.requestId) onResult(result);
        return result.outcome;
      } finally {
        act?.settle(said);
      }
    }

    function heard(reply, event, id, ok) {
      if (!id || reply?.requestId !== id) return false;
      if (reply.id !== undefined && reply.id !== event.id) return false;
      if (reply.documentId !== undefined && reply.documentId !== event.documentId) return false;
      return ok || !!(reply.refused || reply.interrupted || reply.reference);
    }

    async function exchange(event, command, quiet, own, ticket, act) {
      const refusalAtStart = announcedRefusal;
      // Still wanted: the page shows the display revision it was asked under, and no newer read
      // of its panel, edit, stop or other act has ended it. Nothing ends a committed act.
      const current = () => !signal.aborted && snapshot.revision === event.revision &&
        (act ? act.ended === null : !ticket || reads.current(ticket));
      // The server's document digest, which the reply of a reviewed command must match.
      const revision = wireRevision;
      const body = JSON.stringify({...event, revision});
      // The browser finishes a keepalive request after its document is gone, but refuses one
      // past 64 KiB of bodies in flight; a larger request is sent plainly.
      const keepalive = new TextEncoder().encode(body).length <= 60000;
      let sentId, key, posted = null;
      const send = extra => {
        const id = requestId();
        posted = id;
        if (ran()) sentId = id;
        if (act?.phase !== "committed") return postCommand(body, {signal}, extra, id);
        key = outcomes.sent({requestId: id, label: command.label, page: page.label,
          port: event.request?.port});
        host.dispatchEvent(new win.CustomEvent("workspaceCommandSent", {detail: command.id}));
        return postCommand(body, keepalive ? {keepalive: true} : {}, extra, id);
      };
      const reviewed = command.confirmation === "required";
      // A reviewed command cannot run before its review is confirmed, and a read changes
      // nothing. A stop or any other act may run as soon as its request arrives.
      const ran = () => !ticket && (!act || act.phase === "committed");
      if (act && !reviewed) act.commit();
      const interrupted = () => {
        if (!signal.aborted && ["inventory.connect", "inventory.disconnect"].includes(command.handler)) {
          host.dispatchEvent(new win.CustomEvent("result", {detail: {
            kind: "portChange", action: command.handler.split(".")[1], port: event.request.port,
            unknown: true
          }}));
        }
        return lost();
      };
      let response, reply;
      // A reply names the request it answers. One that names another, or another command or
      // document, is not this request's answer.
      const misaddressed = () => ({state: "lost", why: "misaddressed"});
      const elsewhere = () => (reply?.requestId !== undefined && reply.requestId !== posted) ||
        (reply?.id !== undefined && reply.id !== event.id) ||
        (reply?.documentId !== undefined && reply.documentId !== event.documentId);
      const finish = (said, shown, detail) => ({key, requestId: sentId,
        outcome: detail ? told(said, detail) : detailOf(said, posted),
        heard: heard(shown, event, sentId, response?.ok)});
      const superseded = {state: "lost", why: "superseded"};
      try {
        response = await send();
        reply = await response.json().catch(() => ({}));
        if (reviewed && response.status === 428 && reply.decision) {
          if (!current()) return finish(REFUSED, undefined, superseded);
          act.reviewing();
          if (reply.unasked !== true && !await review(command, event.request, reply)) {
            return finish(REFUSED, undefined, current() ? {state: "lost", why: "cancelled"} : superseded);
          }
          if (!current()) return finish(REFUSED, undefined, superseded);
          if (!canSend(command)) {
            return finish(offline(event.id), undefined, {state: "refused", requestId: null, code: "offline",
              reason: "Offline. Command was not sent."});
          }
          act.commit();
          response = await send({"X-Workspace-Decision": reply.decision, "X-Workspace-Confirm": "true"});
          reply = await response.json().catch(() => ({}));
        }
      } catch {
        if (ran()) return finish(interrupted(), undefined, {state: "unknown", requestId: posted});
        if (!current()) return finish(REFUSED, undefined, superseded);
        const reason = reviewed ? "Not sent. Check the connection." : "Interrupted. State unknown.";
        return finish(refuse(event.id, reason), undefined, {state: "refused", requestId: posted,
          code: "unavailable", reason});
      }
      // Whatever was pressed meanwhile, the reply of a command that may have run is kept.
      if (!ran() && !current()) return finish(REFUSED, undefined, superseded);
      if (!response.ok) {
        const given = typeof reply?.error === "string" && reply.error;
        const refusal = (code, reason) => elsewhere() ? misaddressed() : {state: "refused",
          requestId: posted, code: reply?.code || code, reason,
          ...(typeof reply?.field === "string" ? {field: reply.field} : {})};
        if (given && reply.reference) {
          status.textContent = given;
          return finish(UNKNOWN, reply, elsewhere() ? misaddressed() : {state: "unknown", requestId: posted});
        }
        // A command that may have run did not only when the door refused it, marked "refused",
        // or the app asked for a sign-in or a review instead. Anything else, such as a gateway's
        // timeout with a reason of its own, is unknown.
        if (ran() && (reply?.interrupted ||
            reply?.refused !== true && ![401, 428].includes(response.status))) {
          return finish(interrupted(), reply, elsewhere() ? misaddressed() : {state: "unknown", requestId: posted});
        }
        const reason = given || "Command unavailable.";
        if (reply?.reopen) return finish(offerReopen(reason), reply, refusal("closed", reason));
        let said = refuse(event.id, reason, reply?.interrupted ? "" : "Refused. ");
        let detail = refusal("unavailable", reason);
        if (response.status === 409 && reply?.stale && reviewed) {
          try { said = await refresh(current, event.id) || said; }
          catch (error) {
            if (current()) said = refuse(event.id, error?.older === true ? error.message :
              "Could not refresh the command list.", "Refused. ");
          }
          if (said.reason && detail.state === "refused") detail = {...detail, code: "stale", reason: said.reason};
        }
        return finish(said, reply, detail);
      }
      if (reply?.documentId !== event.documentId || reply.id !== event.id ||
          (reviewed && reply.revision !== revision)) {
        return finish(ran() ? interrupted() : REFUSED, undefined, reply?.documentId !== event.documentId ||
          reply.id !== event.id ? misaddressed() : ran() ? {state: "unknown", requestId: posted} : superseded);
      }
      if (event.id === "inventory.owners" && route.slug === "inventory") {
        snapshot = {...snapshot, devices: reply.result.devices};
        drawBoards(live.state());
        if (reply.revision !== wireRevision) {
          try { await refresh(current, event.id); }
          catch (error) {
            if (error?.older !== true) return finish(lost(), undefined, {state: "unknown", requestId: posted});
            status.textContent = error.message;
            return finish(UNKNOWN, undefined, {state: "unknown", requestId: posted});
          }
          if (reply.revision !== wireRevision) return finish(lost(), undefined, {state: "unknown", requestId: posted});
        }
      }
      if (!quiet) render(reply.result, event.id, own);
      const done = {state: "done", result: reply.result};
      if (reply.requestId !== posted) return finish(done, reply, misaddressed());
      if (event.id === "access.login" || event.id === "access.reset") live.recoverAfterLogin();
      if (quiet && refusalAtStart?.id === event.id && announcedRefusal === refusalAtStart &&
          status.firstChild === refusalAtStart.node) {
        status.textContent = "";
        announcedRefusal = null;
      }
      return finish(done, reply, {state: "done", requestId: posted, result: reply.result,
        ...(typeof reply.again === "number" ? {again: reply.again} : {}),
        ...(typeof reply.expires === "number" ? {expires: reply.expires} : {})});
    }

    const pageHost = add(host, "section");
    pageHost.className = "ws-page";
    pageHost.setAttribute("aria-label", page.label);
    host.dataset.page = route.slug;
    const output = add(host, "section");
    output.className = "work-results";
    const bar = add(output, "div");
    bar.className = "ws-filter-bar";
    const rawToggle = add(bar, "button", "Raw");
    rawToggle.className = "ws-raw-toggle";
    rawToggle.title = "Show the reply as the app sent it";
    const raw = add(output, "pre");
    raw.id = "work-raw";
    rawToggle.setAttribute("aria-controls", raw.id);
    rawToggle.setAttribute("aria-expanded", "false");
    // The raw reply opens only from its toggle. A panel may still hide it for its own replies.
    let rawOpen = false;
    rawToggle.onclick = () => {
      rawOpen = !rawOpen;
      if (rawOpen && !raw.textContent) raw.textContent = "No reply yet.";
      raw.hidden = !rawOpen;
      rawToggle.setAttribute("aria-expanded", String(rawOpen));
    };
    raw.hidden = true;
    if (win.MutationObserver) {
      new win.MutationObserver(() => {
        if (!rawOpen && !raw.hidden) raw.hidden = true;
      }).observe(raw, {attributes: true, attributeFilter: ["hidden"]});
    }
    raw.setAttribute("aria-label", "Result");
    const results = add(output, "div");
    results.className = "ws-result-grids";
    let filterInput;
    const shown = {};
    // Whether panels wired to the app are drawn in the document.
    const panelled = catalog.modules.some(item =>
      [route.slug, initial.scope].includes(item.slug) &&
      item.panels?.some(panel => panel.name.startsWith("wire-") || panel.described));
    const owner = catalog.modules.find(item => item.page && item.slug === initial.scope);

    function showStatus(change) {
      Object.assign(shown, change);
      const count = value => Number.isSafeInteger(value) ? value : "Unknown";
      get("document-status").textContent = [
        shown.file || page.label,
        shown.total == null ? null : count(shown.shown) + "/" + count(shown.total) + " shown",
        shown.selected == null ? null : count(shown.selected) + " selected",
        shown.field
      ].filter(Boolean).join(" · ");
    }

    function sameOrigin(url) {
      return typeof url === "string" && /^\/(?!\/)/.test(url) && !/[\\\s]/.test(url);
    }

    // Pages read through these. Anything that changes state goes through the command list.
    function readOnlyFetch(url, options = {}) {
      const method = (options.method || "GET").toUpperCase();
      const state = url === "/api/work/state" && ["GET", "PUT"].includes(method);
      if (!sameOrigin(url) || (!["GET", "HEAD"].includes(method) && !state)) {
        return Promise.reject(new Error("Not sent. Commands go through the command list."));
      }
      return win.fetch(url, {cache: "no-store", ...options, credentials: "same-origin", signal});
    }

    async function query(url, request) {
      if (url !== "/api/work/query") throw new Error("Not sent. Commands go through the command list.");
      const seek = Number.isSafeInteger(request.cursor) && request.cursor > 0;
      const cursor = seek ? "seek:" + request.cursor : request.cursor || null;
      const response = await win.fetch(url, {
        method: "POST", credentials: "same-origin", cache: "no-store", signal,
        headers: {...headers, "Content-Type": "application/json", "X-CSRF-Token": csrf},
        body: JSON.stringify({tableRef: snapshot.documentId, schemaVersion: request.schemaVersion,
          expression: request.expression, cursor, limit: request.limit, revision: request.revision,
          sort: (request.sort || []).map(key => ({field: key.id, direction: key.direction}))})
      });
      if ([401, 403].includes(response.status)) return {status: "denied"};
      if (!response.ok) return {status: response.status === 409 ? "stale" : "failed"};
      const reply = await response.json();
      if (seek && reply.valid && response.headers.get("X-Workspace-Offset") !== String(request.cursor)) {
        return {status: "stale"};
      }
      // When the page's own table holds the display filter, the panels beside it follow the
      // same filter through the command list, after the table has its answer.
      const expression = typeof request.expression === "string" ? request.expression : "";
      if (panelled && !filterInput && expression !== (requests["context.filter"]?.expression ?? "")) {
        requests["context.filter"] = {expression};
        invoke("context.filter", {expression});
      }
      return reply;
    }

    // The decoded fields of one row, read through the command list without redrawing the results.
    async function detail(request) {
      const outcome = await settle(addressed("packets.fields",
        {expression: "", cursor: "", frame: request.key}), true);
      const reply = outcome.result;
      if (outcome.state !== "done" || reply?.frame !== request.key) throw new Error("Unavailable");
      const spans = new Map(reply.byteSpans.map(span => [span.path.join("."), span]));
      const nodes = new Map();
      const fields = [];
      for (const item of reply.paths) {
        const key = item.path.join(".");
        const span = spans.get(key);
        const node = {id: key, label: item.label, value: item.value, start: span?.start, end: span?.end,
          children: []};
        nodes.set(key, node);
        (nodes.get(item.path.slice(0, -1).join("."))?.children || fields).push(node);
      }
      return {documentId: request.documentId, revision: request.revision, key: request.key, fields,
        captured: reply.captured, original: reply.original, bytesWithheld: reply.bytesWithheld,
        bytes: Array.from(reply.bytesHex.match(/../g) || [], pair => Number.parseInt(pair, 16))};
    }

    async function selectedRows(event) {
      if (event.type === "copy") {
        try {
          await win.navigator.clipboard.writeText(event.text);
        } catch {
          status.textContent = "Clipboard unavailable. Export the selected rows instead.";
        }
      } else if (event.type === "export") {
        const link = doc.createElement("a");
        link.download = route.slug + ".csv";
        link.href = win.URL.createObjectURL(new win.Blob([event.text], {type: "text/csv;charset=utf-8"}));
        link.click();
        win.setTimeout(() => win.URL.revokeObjectURL(link.href), 1000);
      }
    }

    function pageEvent(event, detail) {
      if (typeof event === "string") event = {...detail, type: event};
      switch (event?.type) {
        case "refreshSafety": return frame.refreshSafety();
        case "status": return gridEvent(event);
        case "select": return showStatus({selected: event.keys?.length});
        case "field": return showStatus({field: event.field});
        case "deviceChanged": return live.choose(event.deviceId);
        case "refreshDevices": return live.refresh();
        case "connectionError":
          status.textContent = event.message;
          return;
        case "document":
          if (!event.document) break;
          return showStatus({file: event.document.file, shown: event.document.shown, total: event.document.total,
            selected: event.document.selected, field: event.document.field});
        case "invoke":
          if (!event.command) break;
          return emit(event, undefined, false);
        case "cancelConfirmation":
        case "openDock": return emit(event.type, event);
        // Pass page notifications to listeners without treating them as commands.
        case "addToFilter":
        case "cancel":
        case "collapse":
        case "columns":
        case "dismiss":
        case "expand":
        case "filterByValue":
        case "flashChoice":
        case "navigate":
        case "openDraft":
        case "openOperate":
        case "paneChanged":
        case "requestChanged":
        case "reset":
        case "resize":
        case "result":
        case "selectionChanged":
        case "simulation":
        case "sort":
        case "submit":
        case "subtabChanged":
        case "volume":
        case "windowNotice":
          return notifyPage();
        case "copy":
        case "export": return typeof event.text === "string" ? selectedRows(event) : notifyPage();
      }
      win.console.error("Unknown workspace page event:", event?.type);

      function notifyPage() {
        return host.dispatchEvent(new win.CustomEvent("workspace-" + event.type, {detail: event}));
      }
    }

    function rowIndex(view, key) {
      const state = view.state();
      if (state.status !== "ready" || state.revision !== snapshot.revision) return -1;
      const field = snapshot.rowKey || "id";
      const index = state.page.findIndex(row => row[field] === key);
      return index < 0 ? -1 : state.start + index;
    }

    function selectRow({documentId, revision, key}) {
      if (signal.aborted || documentId !== snapshot.documentId ||
          revision !== snapshot.revision) return false;
      for (const view of [resultGrid, grid]) {
        if (!view) continue;
        const index = rowIndex(view, key);
        if (index < 0) continue;
        view.select(index);
        return true;
      }
      return false;
    }

    function rowEvent(view, event) {
      if (signal.aborted || (view !== grid && view !== resultGrid) || event.type !== "select" ||
          event.hidden || event.keys.length !== 1) return;
      const {documentId, revision, keys: [key]} = event;
      if (rowIndex(view, key) < 0) return;
      host.dispatchEvent(new win.CustomEvent("workspace-row", {
        detail: Object.freeze({documentId, revision, key})
      }));
    }

    function gridEvent(event) {
      if (event.type === "copy" || event.type === "export") return selectedRows(event);
      rowEvent(grid, event);
      if (event.type === "status") {
        showStatus({shown: event.matched, total: event.total, selected: event.selected});
      } else if ((event.type === "filterByValue" || event.type === "addToFilter") && filterInput) {
        const column = initial.columns.find(field => field.id === event.id);
        filterInput.value = event.type === "filterByValue" ? win.CCQuery.filterByValue(column, event.value)
          : win.CCQuery.addToFilter(filterInput.value, column, event.value);
        filterInput.oninput();
        filterInput.focus();
      }
    }

    function words(key) {
      const text = String(key).replace(/([a-z])([A-Z])/g, "$1 $2").replace(/[_.-]+/g, " ");
      return text.charAt(0).toUpperCase() + text.slice(1);
    }

    // Rows held in the page, sorted and paged for the grid. Filters run on app tables only.
    function localTable(rows) {
      return async (url, request) => {
        if (request.expression) {
          return {revision: request.revision, valid: false, page: [], matched: null, total: null,
            diagnostic: {message: "Filter result rows with the column tools.", start: 0,
              end: request.expression.length}};
        }
        const order = request.sort?.[0];
        const sorted = !order ? rows : rows.slice().sort((a, b) => {
          const x = a[order.id];
          const y = b[order.id];
          const compared = x == null ? 1 : y == null ? -1 : typeof x === "number" && typeof y === "number"
            ? x - y : String(x).localeCompare(String(y), undefined, {numeric: true});
          return order.direction === "desc" ? -compared : compared;
        });
        const start = Number(request.cursor) || 0;
        const part = sorted.slice(start, start + request.limit);
        return {revision: request.revision, valid: true, page: part, matched: rows.length,
          total: rows.length, nextCursor: start + part.length < rows.length ? String(start + part.length) : null};
      };
    }

    function tables(result, id, own) {
      resultGrid = undefined;
      for (const view of resultViews.splice(0)) view.destroy();
      results.replaceChildren();
      if (!result || typeof result !== "object" || !own) return;
      const title = snapshot.registry.commands.find(item => item.id === id)?.label || "Result";
      for (const [key, value] of Object.entries(result)) {
        if (!Array.isArray(value) || !value.length ||
            !value.every(row => row && typeof row === "object" && !Array.isArray(row))) continue;
        const ids = [...new Set(value.slice(0, 64).flatMap(Object.keys))].filter(name =>
          value.every(row => row[name] == null || typeof row[name] !== "object" ||
            (Array.isArray(row[name]) && row[name].every(item => typeof item !== "object"))));
        const field = key === "page" ? snapshot.rowKey || "id" : "id";
        const keys = value.map(row => row[field]);
        const keyed = ids.includes(field) && new Set(keys).size === keys.length &&
          keys.every(id => typeof id === "string" ? id.length : Number.isSafeInteger(id));
        const rows = keyed ? value : value.map((row, index) => ({"#": index + 1, ...row}));
        const fields = (keyed ? ids : ["#", ...ids]).map(name => {
          const sample = rows.find(row => row[name] != null)?.[name];
          return {id: name, label: name === "#" ? "#" : words(name), unit: null, cardinality: "one",
            nullable: true, pinned: name === "#", type: typeof sample === "number" ? "number" :
              typeof sample === "boolean" ? "boolean" : "string"};
        });
        const section = add(results, "section");
        section.className = "ws-result";
        add(section, "h2", title + " · " + words(key) + " · " + value.length).className = "ws-header";
        const linked = key === "page" && keyed;
        const view = win.CCGrid.mount(section, {documentId: snapshot.documentId, table: key,
          schemaVersion: 1, rowKey: keyed ? field : "#", fields, revision: snapshot.revision,
          label: words(key), density: doc.body.dataset.density, post: localTable(rows),
          emit: event => {
            if (linked && event.type === "select") rowEvent(view, event);
            else return selectedRows(event);
          }});
        resultViews.push(view);
        if (linked) resultGrid = view;
      }
    }

    function render(result, id, own) {
      raw.textContent = JSON.stringify(result, null, 2);
      rawToggle.hidden = false;
      status.textContent = result?.interrupted ? "Interrupted. State unknown." : result?.error || "";
      model.result = result;
      model.shown = result?.page?.length;
      model.total = result?.total;
      host.dispatchEvent(new win.CustomEvent("result", {detail: result}));
      if (id === "context.filter") {
        grid?.load({expression: requests["context.filter"].expression});
        return;
      }
      tables(result, id, own);
    }

    // Some page views were made against test recordings and have no live source in the app.
    // When such a view can only ask for a recording, the shell says plainly that the page is
    // not connected yet.
    const notice = doc.createElement("p");
    notice.className = "ws-unconnected-notice";
    notice.textContent = page.label + " is not connected in this build yet. Nothing on it is simulated.";
    function unconnected() {
      const own = Array.from(pageHost.children).filter(node => node !== notice);
      const usable = ":is(button, input, select, textarea):enabled, a[href]";
      const controls = own.some(node => node.matches(usable) || node.querySelector(usable));
      const recorded = /\b(synthetic|fixtures?|simulat\w*)\b/i.test(own.map(node =>
        node.textContent).join(" "));
      const simulated = !controls && recorded;
      pageHost.classList.toggle("ws-unconnected", simulated);
      if (simulated && !notice.isConnected) pageHost.prepend(notice);
      else if (!simulated && notice.isConnected) notice.remove();
    }

    function mountOwnPage() {
      if (unbuilt || legacyPages[route.slug] === null) {
        const message = add(pageHost, "div");
        message.className = "ws-unconnected-notice";
        add(message, "h2", unbuilt ? page.label + " / " + route.refs.pane : page.label);
        add(message, "p", "Not built in this version.");
        const link = unbuilt ? "Open " + page.label + " in the existing pages" : "Open the existing pages";
        add(message, "a", link).href = unbuilt || "/reform?workspace=legacy";
        doc.body.dataset.component = "none";
        return;
      }
      const name = /^CC\w+\.mount$/.test(owner?.entry || "") ? owner.entry.slice(0, -6) :
        "CC" + initial.scope.split("-").map(part => part[0].toUpperCase() + part.slice(1)).join("");
      const caps = snapshot.capabilities;
      // The page sends as itself for its whole life, from every snapshot it is given.
      const ownPanel = "page/" + initial.scope;
      const own = sender(ownPanel);
      const context = {...snapshot, route, refs: route.refs, pane: route.refs.pane, manifest: catalog,
        ...display(),
        local: caps.local === true, csrf, state: initial.display, fetch: readOnlyFetch, post: query,
        table: initial.hasTable ? snapshot.documentId : undefined, detail, emit: pageEvent,
        onEvent: pageEvent, stopAll: () => invoke("stop-all", {}),
        openTerminal: event => settle(event), ...own};
      if (!owner) {
        notice.textContent = page.label + " has no page in this build yet.";
        pageHost.append(notice);
        doc.body.dataset.component = "none";
        return;
      }
      try {
        if (!win[name]) throw new Error("Page script missing.");
        const view = mountComponent(win[name], pageHost, context);
        doc.body.dataset.component = "mounted";
        // Keep a page with distinct controls beside its panels only when it opts in.
        const protocols = initial.scope === "protocols" && initial.hasTable;
        if (panelled && view.beside !== true && !protocols && !pageHost.querySelector(".cc-grid")) {
          view.destroy();
          reads.retire(ownPanel);
          pageHost.replaceChildren();
          pageHost.dataset.view = "panels";
          return;
        }
        views.push({update: next => view.update({...next, ...own}), destroy: () => view.destroy()});
        unconnected();
        new win.MutationObserver(unconnected).observe(pageHost, {childList: true, subtree: true,
          characterData: true});
      } catch (error) {
        win.console?.error?.(error);
        pageHost.replaceChildren();
        add(pageHost, "p", page.label + " could not open its view. STOP ALL and the rest of the " +
          "workspace still work.").className = "ws-warning";
        doc.body.dataset.component = "failed";
      }
    }

    // The page draws first. The app's table and its filter show here only when the page draws
    // no table of its own.
    mountOwnPage();
    if (route.slug === "help" && disconnected.length) {
      const details = add(host, "details");
      add(details, "summary", "Pages not connected in this build");
      const list = add(details, "ul");
      for (const stage of catalog.stages) {
        for (const page of stage.pages) {
          if (disconnected.includes(page.slug)) add(list, "li", stage.label + " / " + page.label);
        }
      }
    }
    if (initial.hasTable && !pageHost.querySelector(".cc-grid")) {
      const label = add(bar, "label", "Display filter");
      label.prepend(win.CCWorkspaceTokens.symbol("filter"));
      filterInput = add(label, "input");
      filterInput.className = "ws-data";
      requests["context.filter"] = {expression: ""};
      filterInput.oninput = () => {
        reads.retireAll();
        gate.advance("edit");
        requests["context.filter"] = {expression: filterInput.value};
      };
      const apply = () => invoke("context.filter");
      add(bar, "button", "Apply").onclick = apply;
      const clear = add(bar, "button", "Clear");
      bar.append(rawToggle);
      clear.onclick = () => {
        filterInput.value = "";
        filterInput.oninput();
        apply();
      };
      filterInput.onkeydown = e => { if (e.key === "Enter" && !e.repeat) apply(); };
      // The grid orders view revisions, but the server uses unordered document digests.
      const inventoryQuery = async (url, request) => {
        const revision = wireRevision;
        const reply = await query(url, {...request, revision});
        return reply.revision === revision ? {...reply, revision: request.revision} : reply;
      };
      grid = win.CCGrid.mount(output, {documentId: snapshot.documentId, table: snapshot.documentId,
        schemaVersion: 1, rowKey: initial.rowKey, fields: initial.columns, revision: initial.revision,
        label: page.label, density: doc.body.dataset.density,
        post: route.slug === "inventory" ? inventoryQuery : query, emit: gridEvent});
      output.insertBefore(grid.root || output.lastElementChild, raw);
      snapshot.grid = {state: () => grid.state()};
      views.push({update(next) {
        if (route.slug === "inventory") grid.load({revision: next.revision});
      }, destroy: () => grid.destroy()});
      views.push(win.CCContext.mount(output, snapshot));
    }
    showStatus({});

    views.push(win.CCMenus.mount(get("menus"), snapshot));
    const destinations = catalog.stages.flatMap(stage => stage.pages.map(({slug, label}) => ({
      slug, label, stage: stage.label,
      open() {
        const target = router.resolve("/work/" + stage.id + "/" + slug);
        win.location.assign(target.fallback || target.href);
      }
    })));
    palette = win.CCWorkspacePalette.mount(get("tools"), snapshot, destinations);
    views.push(palette);
    get("page-name").hidden = true;
    doc.querySelector(".stage").hidden = true;
    if (route.refs.pane) get("breadcrumb").textContent += " / " + route.refs.pane;
    const opened = restoreFiles();
    const composed = frame.compose({catalog, router, disconnected, readOnlyTables, files: opened,
      route: {...route, scope: initial.scope}, trigger, symbol: name => win.CCWorkspaceTokens.symbol(name)});
    composed.update(snapshot);
    views.push(composed);
    dock = win.CCDock.mount(get("dock"), {...snapshot, pane: route.refs.pane, manifest: catalog,
      notices: frame.notices, showDraft: (id, field) => drafts.set(id, field)});
    views.push(dock);
    if (typeof frame.setStatus !== "function" || typeof dock.setStatus !== "function") {
      throw new TypeError("The workspace frame and dock must both implement setStatus.");
    }
    const sounds = win.CCNoticeAudio.mount(doc, initial.receiptKey);
    views.push({
      update(next) {
        if (!next.connected || next.role !== "operator" || !next.capabilities.local) sounds.accept(null);
      },
      destroy: sounds.destroy
    });
    refreshStatus = statusFeed(win, live, headers, signal, next => {
      const current = local() && snapshot.connected && next.operator && win.WorkspaceFrame.current(next.alerts, Date.now());
      sounds.accept(current ? next.alerts : null, next.instance);
      frame.setStatus(next);
      dock.setStatus(next);
    }, (reason, denied, last) => {
      sounds.accept(null);
      frame.statusFailed(reason, denied);
      if (denied && last) dock.setStatus(last);
    });
    let tabs;
    if (win.CCDocuments) {
      tabs = openTabs();
      views.push(tabs);
    }
    if (win.CCDetach) {
      detacher = win.CCDetach.mount(host, snapshot);
      views.push(detacher);
    }
    const mounting = new Set([route.slug, initial.scope, ...(route.slug === "access" ? ["startup"] : [])]);
    for (const slug of mounting) {
      if (catalog.modules.find(item => item.slug === slug)?.panels?.some(panel => panel.described)) {
        await describe(slug);
      }
    }
    for (const slug of mounting) {
      const module = catalog.modules.find(item => item.slug === slug);
      if (!module?.panels?.length) continue;
      // Inventory keeps its feature panels in the dock. Other pages show every panel in place.
      const view = await router.mountPage(slug, null, host, snapshot,
        route.slug === "inventory" ? dock : undefined);
      if (signal.aborted) view.destroy();
      else views.push(view);
    }
    composed.followStart(host.querySelector("button[data-start-command]"));
    win.CCLayouts?.install(doc, {route, display: initial.display, grid: grid && output.querySelector(":scope > .cc-grid"),
      raw, signal});
    rawToggle.setAttribute("aria-controls", raw.id);

    // A command of the page runs through the page's own control when it has one, so the
    // request the page holds goes with it. Otherwise it is sent with the saved request.
    function trigger(command) {
      const file = command.menuPath[0] === "File" && /^Open\b/.test(command.label) &&
        host.querySelector("input[type=file]:enabled");
      const label = command.label.toLowerCase();
      const control = file || Array.from(host.querySelectorAll("button:enabled")).find(node =>
        node.textContent.trim().toLowerCase().startsWith(label));
      if (control) {
        control.focus();
        control.click();
      } else deliver(addressed(command.id, requests[command.id] || {}), true);
    }

    function readSaved(key) {
      try {
        const saved = JSON.parse(win.sessionStorage.getItem(key));
        return initial.receiptKey && saved?.session === initial.receiptKey &&
          Array.isArray(saved.items) ? saved.items : [];
      } catch {
        return [];
      }
    }

    function save(key, items) {
      if (!initial.receiptKey) return;
      try {
        win.sessionStorage.setItem(key, JSON.stringify({session: initial.receiptKey, items}));
      } catch {
        // When storage is off, the list lasts only for this page.
      }
    }

    function restoreFiles() {
      const files = readFiles();
      save("workspace.files", files);
      return files;
    }

    function readFiles() {
      return readSaved("workspace.files").filter(item => typeof item?.name === "string" &&
        allowedFiles.has(item.href)).slice(0, 12);
    }

    // A port that opened or closed changes the picker. Inventory's Terminal opens the dock's
    // terminal on its board.
    host.addEventListener("result", async ({detail: result}) => {
      if (!["portChange", "terminal"].includes(result?.kind)) return;
      await live.refresh(result.action === "connect" && result.web_owned ? result.port : null);
      if (result.kind === "terminal" && !signal.aborted && live.choose(result.port)) {
        dock.open("terminal", doc.activeElement, "board");
      }
    }, {signal});

    // Opened captures stay in the session list for this browser tab.
    host.addEventListener("capture-selection", ({detail: {result, name}}) => {
      if (snapshot.role !== "operator" || !name || result?.kind !== "capture" ||
          result.fieldsUnavailable || !result.fileRef || !Array.isArray(result.frames)) return;
      const href = fileHref(result.fileRef);
      allowedFiles.add(href);
      const files = [{name, href},
        ...readFiles().filter(item => item.href !== href)].slice(0, 12);
      save("workspace.files", files);
      composed.files(files);
    }, {signal});

    // Open pages keep their tabs for this browser tab. Choosing a tab opens its page.
    function openTabs() {
      const here = route.href;
      const state = win.history.state || {};
      const sessionKey = initial.receiptKey;
      if (!state.documents || state.workspaceSession !== sessionKey) {
        const saved = readSaved("workspace.tabs").slice(-8);
        const match = saved.find(item => item?.href === here);
        win.history.replaceState({workspaceSession: sessionKey, documents: saved,
          active: match?.documentId}, "", win.location.href);
      }
      // An opened capture's tab shows the file's name rather than its reference.
      const name = (key, value) => key === "file" && readFiles().find(item =>
        new URL(item.href, win.location.href).searchParams.get("file") === value)?.name;
      return win.CCDocuments.mount(get("tabs"), {host: win, router, manifest: catalog, name, sessionKey,
        documentId: snapshot.documentId, revision: 0, emit(event) {
          save("workspace.tabs", event.documents);
          if (event.route && event.route.href !== here) win.location.reload();
        }});
    }

    doc.addEventListener("keydown", event => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.metaKey) return;
      if (event.ctrlKey && !event.shiftKey && event.key.toLowerCase() === "f" &&
          !event.target.closest?.("dialog, [data-terminal]")) {
        const find = get("tools").querySelector('[data-verb="find"]:not([aria-disabled="true"])');
        const box = filterInput && !filterInput.closest("[hidden]") ? filterInput :
          host.querySelector("input[type=search], .ws-page input:not([type]), .ws-page input[type=text]");
        event.preventDefault();
        if (find) find.click();
        else if (box) box.focus();
        else dock.find();
        return;
      }
      if (event.target.closest?.("input, textarea, select, [contenteditable], dialog, [data-terminal]")) return;
      const key = event.key.length === 1 ? event.key.toUpperCase() : event.key;
      const chord = (event.ctrlKey ? "Ctrl+" : "") + (event.shiftKey ? "Shift+" : "") + key;
      const command = snapshot.registry.commands.find(item => item.shortcut === chord &&
        !snapshot.registry.reason(item.id, snapshot));
      if (!command || command.id === "palette" || command.id === "stop-all") return;
      event.preventDefault();
      // A described panel withholds the request while a field is open: show that field instead.
      if (!requests[command.id] && CCPanel.hint(command.id) != null) {
        CCPanel.focus(command.id);
        return;
      }
      if (!event.repeat) deliver(addressed(command.id, requests[command.id] || {}), true);
    }, {signal});
    function update(next) {
      if (signal.aborted || next.documentId !== snapshot.documentId ||
          !Number.isSafeInteger(next.revision) || next.revision < wireRevision) return false;
      const updated = {...snapshot, ...next, ...display()};
      if (next.revision === wireRevision && updated.host === snapshot.host && updated.role === snapshot.role &&
          updated.capabilities.canQuitFallback === snapshot.capabilities.canQuitFallback &&
          updated.registry.revision === snapshot.registry.revision) return false;
      updated.revision = Math.max(snapshot.revision + 1, next.revision);
      reads.retireAll();
      gate.advance("document");
      closeMap();
      wireRevision = next.revision;
      for (const view of views) view.update(updated);
      snapshot = updated;
      return true;
    }
    return {invoke, attempt, destroy, update};
  }

  return Object.freeze({version: 1, createRouter, bindHistory, mountComponent, registerExtension, confirmationSignal, boot});
});
