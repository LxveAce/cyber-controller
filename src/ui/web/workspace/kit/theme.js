(function (root) {
  "use strict";

  const key = "cc.appearance.theme";
  const theme = value => value === "dark" || value === "light";
  const choice = value => value === "workspace" || theme(value);
  const density = value => ["default", "touch", "compact"].includes(value);

  function create(doc, display, {storage, signal} = {}) {
    const win = doc.defaultView;
    const listeners = new Set();
    let revision = -1;
    let profile = theme(display?.theme) ? display.theme : "dark";
    let rows = density(display?.density) ? display.density : "default";
    let preview = null;
    let saved = readChoice();

    function readChoice() {
      try {
        const value = (storage ?? win.localStorage).getItem(key);
        return choice(value) ? value : "workspace";
      } catch {
        return null;
      }
    }

    function read() {
      const active = preview ?? saved;
      return Object.freeze({theme: theme(active) ? active : profile, density: rows, profile, saved, preview});
    }

    function draw() {
      const state = read();
      for (const name of ["theme", "density"]) {
        if (doc.body.dataset[name] !== state[name]) doc.body.dataset[name] = state[name];
      }
      for (const listener of listeners) listener(state);
    }

    draw();
    win.addEventListener("storage", event => {
      if (event.key !== null && event.key !== key) return;
      saved = readChoice();
      draw();
    }, {signal});
    signal?.addEventListener("abort", () => listeners.clear(), {once: true});

    return Object.freeze({
      read,
      profile(display, number) {
        if (!Number.isSafeInteger(number) || number < 0 || number < revision ||
            !theme(display?.theme) || !density(display.density)) return;
        revision = number;
        profile = display.theme;
        rows = display.density;
        draw();
      },
      preview(value) {
        if (value !== null && !choice(value)) return;
        preview = value;
        draw();
      },
      save(value) {
        if (!choice(value)) return false;
        preview = null;
        try {
          (storage ?? win.localStorage).setItem(key, value);
        } catch {
          draw();
          return false;
        }
        saved = value;
        draw();
        return true;
      },
      subscribe(listener) {
        listeners.add(listener);
        listener(read());
        return () => listeners.delete(listener);
      }
    });
  }

  if (typeof module === "object" && module.exports) module.exports = {create};
  else root.CCTheme = Object.freeze({create});
})(globalThis);
