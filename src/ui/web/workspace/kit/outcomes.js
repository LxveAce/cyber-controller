(function (root) {
  "use strict";

  const unseenKey = "workspace.unseen";

  function mount(host, {fetch, storage, session, csrf, headers, signal, announce}) {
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

    let queued = [];
    let retry = [];
    let timer;

    async function post(requestIds, keepalive) {
      try {
        const response = await fetch("/api/work/outcomes/seen", {
          method: "POST", credentials: "same-origin", cache: "no-store", keepalive,
          headers: {...headers, "Content-Type": "application/json", "X-CSRF-Token": csrf},
          body: JSON.stringify({requestIds})
        });
        if (!response.ok) throw new Error("HTTP " + response.status);
        if (!Array.isArray((await response.json()).seen)) throw new Error("Unexpected reply.");
      } catch (error) {
        console.error("Could not acknowledge command results.", error);
        retry.push(...requestIds);
      }
    }

    function flush(keepalive) {
      const ids = retry.concat(queued);
      retry = [];
      queued = [];
      for (let i = 0; i < ids.length; i += 256) post(ids.slice(i, i + 256), keepalive);
    }

    function acknowledge(requestId) {
      queued.push(requestId);
      if (timer !== undefined) return;
      flush(false);
      timer = setTimeout(() => {
        timer = undefined;
        if (queued.length) flush(false);
      }, 1000);
    }

    function shown({key, requestId, heard}) {
      if (signal.aborted) return;
      if (key && session) {
        try {
          save(entries().filter(entry => entry?.key !== key));
        } catch (error) {
          console.error("Could not clear the sent act.", error);
        }
      }
      if (heard) acknowledge(requestId);
    }

    function destroy() {
      clearTimeout(timer);
      flush(true);
    }

    return {sent, shown, destroy};
  }

  const api = {mount};
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCOutcomes = api;
})(globalThis);
