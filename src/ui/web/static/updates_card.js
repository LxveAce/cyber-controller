/* Request ownership and response validation for the Updates card. */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory();
  else root.CCUpdatesCard = factory();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";
  const RELEASES = "https://github.com/LxveAce/cyber-controller/releases";
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const version = value => typeof value === "string" && value.length <= 120 && value.trim() === value &&
    /^[vV]?[0-9][A-Za-z0-9._+-]*$/.test(value);
  const tag = value => typeof value === "string" && value.length <= 120 && value.trim() === value &&
    /^[A-Za-z0-9][A-Za-z0-9._+-]*$/.test(value);
  const has = (value, key) => Object.prototype.hasOwnProperty.call(value, key);
  const UNREADABLE = "GitHub sent an answer this app could not read. Try again later.";
  const FAILURES = new Map([
    ["offline", "Could not reach GitHub. Check the internet connection and try again."],
    ["timeout", "GitHub took too long to answer. Try again."],
    ["rate_limited", "GitHub is limiting requests from this network. Try again in about an hour."],
    ["http_error", "GitHub answered with an error. Try again later."],
    ["payload", UNREADABLE],
    ["too_large", UNREADABLE],
  ]);

  function describe(state) {
    const prefix = state.current ? "v" + state.current.replace(/^[vV]/, "") + " · " : "";
    if (state.kind === "newer") {
      return { text: prefix + "update available: ", link: { text: state.latestTag, url: state.latestURL } };
    }
    const lines = {
      checking: "checking…",
      error: "check failed",
      cancelled: "check interrupted. Try again.",
      offline: prefix + (FAILURES.get(state.reason) || "The update check did not finish. Try again."),
      up_to_date: prefix + "up to date",
      version: "Current " + prefix.slice(0, -3),
    };
    return { text: has(lines, state.kind) ? lines[state.kind] : "version unavailable", link: null };
  }

  function releaseURL(value) {
    return typeof value === "string" && value.length <= 400 && value.trim() === value &&
      /^https:\/\/github\.com\/LxveAce\/cyber-controller\/releases(?:\/tag\/[A-Za-z0-9][A-Za-z0-9._+-]{0,119})?$/.test(value)
      ? value : RELEASES;
  }

  function installationNotice(installation) {
    if (!record(installation)) return "";
    const prior = installation.recorded;
    const from = version(prior) && /^\d+\.\d+\.\d+(?:-(?:alpha|beta|rc)(?:\.\d+)?)?$/.test(prior)
      ? "v" + prior : "";
    switch (installation.outcome) {
      case "fresh": return "New installation.";
      case "same": return "The installed version matches this build.";
      case "legacy": return "This installation predates version tracking.";
      case "record_failed": return sentence(installation.warning);
      case "upgrade": return "Upgraded from " + (from || "an earlier version") + ".";
      case "downgrade":
        return "Downgrade warning. This build is using settings from " + (from || "a newer version") +
          ". The newer version record was kept.";
      case "unknown": return "The installed version record was unreadable. It was kept and no migration ran.";
      default: return "";
    }
  }

  const UNAVAILABLE = "Update installation status unavailable.";
  const sentence = value => (typeof value === "string" && value.trim() ? value : "");

  /* Prefer the server's explanation of a failed swap when available. */
  function notApplied(value) {
    return sentence(value.not_applied) ||
      (sentence(value.last_update_not_applied) ? "The previous update failed to apply." : "");
  }

  function updateNotice(value) {
    if (!record(value)) return UNAVAILABLE;
    const notices = [notApplied(value)];
    switch (value.phase) {
      case "downloading": notices.push("Downloading and checking the update."); break;
      case "staged": notices.push("The update was downloaded and checked. It is not installed yet."); break;
      case "handed_over": notices.push("Check the running version after restart to confirm installation."); break;
      case "going_back": notices.push("Check the running version after restart to confirm the change."); break;
      case "failed": notices.push("Installation failed. The running program was unchanged."); break;
    }
    return notices.filter(Boolean).join(" ");
  }

  /* The server can explain why this installation cannot update in place. */
  function review(value) {
    if (!record(value)) return UNAVAILABLE;
    return [sentence(value.not_in_place), sentence(value.replaces)].filter(Boolean).join(" ") || UNAVAILABLE;
  }

  /* Keep the last failed swap visible during the next attempt. */
  function outcome(value) {
    if (!record(value)) return UNAVAILABLE;
    return sentence(value.said) ? [notApplied(value), value.said].filter(Boolean).join(" ") : updateNotice(value);
  }

  function keptNotice(value) {
    return record(value) && record(value.kept) ? sentence(value.kept.said) : "";
  }

  /* Confirmation must name both versions before we offer a rollback. */
  function goBack(value) {
    const offer = record(value) && record(value.go_back) ? value.go_back : null;
    if (!offer || !version(offer.from) || !version(offer.to)) return null;
    return { from: offer.from, to: offer.to,
      question: "Go back to version " + offer.to + "? It takes the place of version " + offer.from +
        ", the one running now, and version " + offer.from + " is kept beside it in its turn. " +
        "Settings stay as they are. The app closes when no work would be cut, and starts again." };
  }

  function mountInstall() {
    if (typeof document === "undefined") return;
    const reviewed = document.getElementById("set-update-install-review");
    const result = document.getElementById("set-update-install-result");
    const install = document.getElementById("set-update-install");
    const restart = document.getElementById("set-update-restart");
    const status = document.getElementById("set-update-status");
    const kept = document.getElementById("set-update-kept");
    const back = document.getElementById("set-update-go-back");
    const ask = document.getElementById("set-update-go-back-ask");
    const question = document.getElementById("set-update-go-back-question");
    const yes = document.getElementById("set-update-go-back-yes");
    const no = document.getElementById("set-update-go-back-no");
    if (!reviewed || !result || !install || !restart || !status || !kept || !back || !ask || !question ||
        !yes || !no) return;
    let busy = false, timer = null, last = null, asking = null, refusal = "";

    async function request(path, body) {
      const options = { credentials: "same-origin", cache: "no-store", redirect: "error" };
      if (body !== undefined) {
        options.method = "POST";
        options.headers = { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" };
        options.body = JSON.stringify(body);
      }
      const response = await fetch(path, options);
      const value = await response.json();
      if (!response.ok) throw new Error(typeof value.message === "string" ? value.message : "Update request failed.");
      return value;
    }

    /* Rollback requires both a server offer and a fresh confirmation. */
    function showKept(value) {
      const offer = goBack(value);
      if (!offer || busy || (asking && (asking.from !== offer.from || asking.to !== offer.to))) asking = null;
      kept.textContent = keptNotice(value);
      back.hidden = !offer || busy || asking !== null;
      ask.hidden = asking === null;
      question.textContent = asking ? asking.question : "";
    }

    function show(value) {
      const offered = status.querySelector("a");
      const offeredTag = offered && tag(offered.textContent) ? offered.textContent : null;
      const allowed = value && value.in_place === true;
      last = value;
      reviewed.textContent = review(value);
      result.textContent = refusal || outcome(value);
      install.hidden = !allowed || !offeredTag || busy || value.phase === "downloading" ||
        value.phase === "handed_over" || value.phase === "going_back";
      restart.hidden = !allowed || busy || value.phase !== "staged";
      showKept(value);
      if (value && value.phase === "downloading") {
        timer = setTimeout(read, 1000);
      }
    }

    async function read() {
      clearTimeout(timer);
      try { show(await request("/api/updates/install")); }
      catch (error) {
        last = asking = null;
        reviewed.textContent = error.message;
        install.hidden = restart.hidden = true;
        showKept(null);
      }
    }

    async function act(path, body) {
      if (busy) return;
      busy = true;
      refusal = "";
      install.disabled = restart.disabled = back.disabled = yes.disabled = true;
      try { show(await request(path, body)); }
      catch (error) { refusal = error.message; result.textContent = refusal; }
      finally {
        busy = false;
        install.disabled = restart.disabled = back.disabled = yes.disabled = false;
        await read();
      }
    }

    install.addEventListener("click", function () {
      const offered = status.querySelector("a");
      const offeredTag = offered && offered.textContent;
      if (tag(offeredTag)) act("/api/updates/install", { confirm: "install-update", tag: offeredTag });
    });
    restart.addEventListener("click", function () {
      act("/api/updates/install/restart", { confirm: "restart-to-install" });
    });
    back.addEventListener("click", function () {
      asking = goBack(last);
      showKept(last);
    });
    no.addEventListener("click", function () {
      asking = null;
      showKept(last);
    });
    yes.addEventListener("click", function () {
      const sure = asking;
      asking = null;
      if (sure) act("/api/updates/install/go-back", { confirm: "go-back", from: sure.from, to: sure.to });
      else showKept(last);
    });
    new MutationObserver(read).observe(status, { childList: true, characterData: true, subtree: true });
    window.addEventListener("pagehide", function () { clearTimeout(timer); });
    read();
  }

  function parseReply(value, cachedVersion) {
    if (!record(value) || typeof value.ok !== "boolean") throw new Error("Invalid update reply");
    const current = has(value, "current") ? value.current : null;
    if (has(value, "current") && !version(current)) throw new Error("Invalid current version");
    if (value.status === "OFFLINE") {
      if ((has(value, "behind") && value.behind !== 0) ||
          (has(value, "latest_tag") && value.latest_tag !== "") ||
          (has(value, "latest_url") && value.latest_url !== "")) throw new Error("Invalid offline reply");
      return { kind: "offline", reason: FAILURES.has(value.reason) ? value.reason : null,
        current: current || (version(cachedVersion) ? cachedVersion : null) };
    }
    if (!value.ok || !version(current) || !Number.isSafeInteger(value.behind)) throw new Error("Invalid update result");
    if (value.status === "UP_TO_DATE" && value.behind === 0 &&
        (value.latest_tag === "" || tag(value.latest_tag))) return { kind: "up_to_date", current };
    if (value.status === "NEWER" && value.behind > 0 && tag(value.latest_tag)) {
      return { kind: "newer", current, latestTag: value.latest_tag, latestURL: releaseURL(value.latest_url) };
    }
    throw new Error("Unknown update result");
  }

  function create(options) {
    const getVersion = options.getVersion, request = options.check, observer = options.onState;
    const now = options.now || (() => performance.now());
    const later = options.setTimeout || setTimeout, cancelTimer = options.clearTimeout || clearTimeout;
    const timeout = options.timeoutMs === undefined ? 30000 : options.timeoutMs;
    if (typeof getVersion !== "function" || typeof request !== "function" || typeof observer !== "function" ||
        !Number.isInteger(timeout) || timeout < 100 || timeout > 120000) throw new Error("Invalid Updates card options");
    let cached = null, epoch = 0, manualID = 0, suspended = false, manualStarted = false, initialStarted = false;
    let initial = null, active = null, initialPromise = null, installation = "";
    let state = Object.freeze({ kind: "version_loading", current: null, busy: false });

    function publish(next) {
      state = Object.freeze({ ...next, installation });
      if (!suspended) {
        try { observer(state); } catch (_) { /* A renderer cannot retain a request slot. */ }
      }
    }
    function owns(op) { return !op.done && !suspended && op.epoch === epoch && (op.manual ? active : initial) === op; }
    function currentGeneration(op) { return !suspended && op.epoch === epoch && (!op.manual || op.id === manualID); }
    function clear(op, abort) {
      const timer = op.timer;
      op.timer = null;
      try { if (timer !== null) cancelTimer(timer); } catch (_) { /* A timer failure must not prevent abort. */ }
      try { if (abort) op.controller.abort(); } catch (_) { /* Late callbacks still check ownership. */ }
    }
    function finish(op, ok, data, abort) {
      if (!owns(op)) return;
      let next = null, found = null;
      if (now() >= op.deadline) { ok = false; abort = true; }
      try {
        if (ok) {
          if (op.manual) { next = parseReply(data, cached); found = next.current; }
          else if (record(data) && version(data.version)) {
            found = data.version;
            // The app may have checked for updates already, at start. Open on that result.
            if (record(data.update)) {
              try { next = parseReply(data.update, found); } catch (_) { next = null; }
            }
          }
          else ok = false;
        }
      } catch (_) { ok = false; }
      if (!owns(op)) return;
      if (now() >= op.deadline) { ok = false; abort = true; }
      op.done = true;
      if (op.manual) active = null;
      else initial = null;
      // Timer and abort callbacks can start a retry synchronously.
      clear(op, abort);
      if (currentGeneration(op)) {
        if (ok && found && (op.manual || cached === null)) cached = found;
        if (op.manual) publish(ok ? { ...next, busy: false } : { kind: "error", current: cached, busy: false });
        else {
          const notice = ok ? installationNotice(data.installation) : "";
          const changed = notice && notice !== installation;
          if (changed) installation = notice;
          if (!manualStarted && next && ok) publish({ ...next, busy: false });
          else if (!manualStarted && (state.kind === "version_loading" || state.kind === "version_unavailable")) {
            publish({ kind: ok ? "version" : "version_unavailable", current: cached, busy: false });
          } else if (changed) publish(state);
        }
      }
      op.resolve(ok && currentGeneration(op));
    }
    function launch(manual) {
      const op = { manual, id: manual ? ++manualID : 0, epoch, done: false, timer: null,
        controller: new AbortController(), deadline: now() + timeout, promise: null, resolve: null };
      op.promise = new Promise(resolve => { op.resolve = resolve; });
      if (manual) { active = op; manualStarted = true; }
      else initial = op;
      if (manual) publish({ kind: "checking", current: cached, busy: true });
      if (!owns(op)) return op.promise;
      const timer = later(() => finish(op, false, null, true), Math.max(0, op.deadline - now()));
      if (owns(op)) op.timer = timer;
      else cancelTimer(timer);
      Promise.resolve().then(function () {
        if (owns(op) && now() >= op.deadline) { finish(op, false, null, true); return; }
        if (owns(op)) return (manual ? request : getVersion)(op.controller.signal);
      }).then(value => finish(op, true, value, false), () => finish(op, false, null, false));
      return op.promise;
    }
    return {
      start: function () {
        if (suspended) return Promise.resolve(false);
        if (initialStarted) return initialPromise || (initial ? initial.promise : Promise.resolve(false));
        initialStarted = true;
        initialPromise = launch(false);
        return initialPromise;
      },
      refresh: async function () {
        if (suspended || manualStarted) return false;
        await (initial ? initial.promise : launch(false));
        return !suspended && !manualStarted && (state.kind === "version" || state.kind === "version_unavailable");
      },
      check: function () {
        if (suspended) return Promise.resolve(false);
        return active ? active.promise : launch(true);
      },
      suspend: function () {
        if (suspended) return;
        suspended = true; epoch++;
        const old = [initial, active];
        initial = active = null;
        if (state.kind === "checking") state = Object.freeze({ kind: "cancelled", current: cached, busy: false });
        else if (state.kind === "version_loading") state = Object.freeze({ kind: "version_unavailable", current: cached, busy: false });
        // Detach both owners before an abort listener can resume and start another operation.
        old.forEach(op => { if (op) op.done = true; });
        old.forEach(op => { if (op) { clear(op, true); op.resolve(false); } });
      },
      resume: function () {
        if (!suspended) return;
        suspended = false;
        publish({ ...state });
      },
    };
  }
  mountInstall();
  return { create, describe, parseReply, releaseURL, updateNotice, review, outcome, keptNotice, goBack, RELEASES };
});
