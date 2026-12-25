(function (root) {
  "use strict";

  const unseenKey = "workspace.unseen";

  function mount(host, {storage, session, signal, announce}) {
    function entries() {
      let saved;
      try {
        saved = JSON.parse(storage.getItem(unseenKey));
      } catch (error) {
        console.error("Could not read sent acts.", error);
        return [];
      }
      return saved?.session === session && Array.isArray(saved.items) ? saved.items : [];
    }

    function save(items) {
      storage.setItem(unseenKey, JSON.stringify({session, items}));
    }

    function sent({requestId, label, page, port}) {
      const entry = {key: requestId, requestId, label, page, time: Date.now()};
      if (typeof port === "string" && port) entry.port = port;
      try {
        if (!session) throw new Error("No session to keep the entry under.");
        save([...entries(), entry]);
      } catch (error) {
        console.error("Could not keep the sent act for the next page.", error);
        announce("The result of " + label + " can only be shown on this page. Stay on it until it ends.");
      }
      return entry.key;
    }

    function shown({key}) {
      if (signal.aborted || !key || !session) return;
      try {
        save(entries().filter(entry => entry?.key !== key));
      } catch (error) {
        console.error("Could not clear the sent act.", error);
      }
    }

    return {sent, shown};
  }

  const api = {mount};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCOutcomes = api;
})(globalThis);
