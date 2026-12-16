(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("../../kit/registry.js"));
  else root.CCUpdates = factory(root.CCCommandRegistry);
})(globalThis, function (commands) {
  "use strict";

  const release = /^v?(\d+)\.(\d+)(?:\.(\d+))?(?:-(alpha|beta|rc)(?:\.?(\d+))?)?(?:\+[A-Za-z0-9.-]+)?$/;
  const version = value => typeof value === "string" && value.length <= 120 && release.test(value);

  function newer(tag, current) {
    function parts(value) {
      const [, major, minor, patch = "0", stage, serial = "0"] = release.exec(value);
      return [BigInt(major), BigInt(minor), BigInt(patch), ["alpha", "beta", "rc", undefined].indexOf(stage),
        BigInt(serial)];
    }
    const running = parts(current);
    const offered = parts(tag);
    const index = offered.findIndex((value, i) => value !== running[i]);
    return index !== -1 && offered[index] > running[index];
  }

  const words = text => typeof text === "string" ? text.trim() : "";
  const failures = new Map([
    ["offline", "Couldn't reach GitHub to check for updates. You can keep working offline."],
    ["timeout", "GitHub took too long to respond. Try again later."],
    ["rate_limited", "GitHub is limiting requests. Try again in about an hour."],
    ["http_error", "GitHub returned an error. Try again later."],
    ["payload", "The release list was unreadable."],
    ["too_large", "The release list was too large to read."]
  ]);

  function createRegistry({ slug, version, commands: items }) {
    if (slug !== "updates") throw Error("Wrong page.");
    return commands.createRegistry({ version, commands: items, revision: "updates-v1", disabled: {} }, {
      pages: [slug], contexts: ["document", slug], roles: ["operator", "viewer"],
      capabilities: ["localOnly", "madeHere"],
      handlers: ["check", "auto", "suppress", "quiet", "release", "download", "restart", "rollback"]
        .map(key => "updates." + key)
    });
  }

  function checkResult(reply, current) {
    const invalid = { kind: "invalid", message: "Check failed. Check the running version and try again." };
    if (!reply || (reply.current !== undefined && reply.current !== current)) return invalid;
    const { status, ok, behind, latest_tag: tag } = reply;
    if (status === "OFFLINE" && ok === false && (behind === undefined || behind === 0) &&
        (tag === undefined || tag === "") && (reply.latest_url === undefined || reply.latest_url === "")) {
      return { kind: "offline", message: failures.get(reply.reason) || "Update check unavailable. Try again later." };
    }
    if (ok !== true || !version(current) || !reply.current || !Number.isSafeInteger(behind)) return invalid;
    if (status === "UP_TO_DATE" && behind === 0 && (tag === "" || (version(tag) && !newer(tag, current)))) {
      return { kind: "current", message: "You're up to date." };
    }
    if (status === "NEWER" && behind > 0 && version(tag) && newer(tag, current)) {
      return { kind: "newer", tag, behind, message: tag + " is available. You are " + behind +
        (behind === 1 ? " release behind." : " releases behind.") };
    }
    return invalid;
  }

  function describe(snapshot) {
    const current = version(snapshot.version) ? snapshot.version : null;
    const check = snapshot.update === undefined || snapshot.update === null ?
      { kind: "unchecked", message: "No completed check. Choose Check now." } :
      checkResult(snapshot.update, current);
    const install = snapshot.install || {};
    const { phase, tag, go_back: back, kept } = install;
    const stationary = ["idle", "failed", "staged"].includes(phase);
    const offered = stationary && install.in_place === true && check.kind === "newer" ? check.tag : null;
    const restart = offered && phase === "staged" && tag === offered ? tag : null;
    const rollback = stationary && current && back?.from === current && version(back.to) &&
      kept?.version === back.to && back.to !== current ? { from: current, to: back.to } : null;
    return { current, check, install, restart, rollback, download: restart ? null : offered };
  }

  function versionNotice(record, current) {
    if (!current || record?.current !== current) return "Installed version record unavailable.";
    const prior = version(record.recorded) ? record.recorded : null;
    switch (record.outcome) {
      case "fresh": return "New installation.";
      case "legacy": return "This installation predates version tracking.";
      case "same": return prior === current ? "The installed version matches the running build." :
        "The installed version could not be verified.";
      case "upgrade": return "Upgraded from " + (prior || "an earlier version") + ".";
      case "downgrade": return "Downgrade warning. Settings came from " + (prior || "a newer version") +
        ". The app kept the newer record.";
      default: return "The app could not read the version record. It kept the record and skipped migration.";
    }
  }

  function installNotice({ phase, tag, progress, said }) {
    const target = version(tag) ? tag : "Unknown";
    switch (phase) {
      case "idle": return "No download in progress.";
      case "downloading": {
        const { done, total } = progress || {};
        const count = Number.isSafeInteger(done) && Number.isSafeInteger(total) && done >= 0 && total >= done ?
          " " + done + " of " + total + " bytes." : "";
        return "Updating · Downloading and checking " + target + "." + count;
      }
      case "staged": return version(tag) ? "Verified download · " + tag + " is not installed yet." :
        "The downloaded version is unknown. Check again.";
      case "handed_over": return "Restart requested. Check the running version after restart.";
      case "going_back": return "Rollback requested. Check the running version after restart.";
      case "failed": return "Update failed. " + (words(said) || "Check again before retrying.");
      default: return "Update installation status unavailable.";
    }
  }

  function mount(host, initial) {
    const doc = host.ownerDocument;
    const life = new AbortController();
    const page = add(host, "section", "", "updates");
    page.setAttribute("aria-label", "Updates");
    page.dataset.workspace = "";
    let context = initial;
    let snapshot = initial.updates || {};
    let pending = null;
    let dialog;
    let state;
    let feedback = "";

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    function button(parent, label, press) {
      const node = add(parent, "button", label);
      node.type = "button";
      node.onclick = () => {
        if (!node.disabled && page.contains(node)) press();
      };
      return node;
    }

    function close() {
      if (!dialog) return;
      if (context.requests) {
        delete context.requests["updates.quiet"];
        delete context.requests["updates.suppress"];
      }
      dialog.close();
      dialog.remove();
      dialog = null;
    }

    function open(title) {
      close();
      const box = dialog = add(page, "dialog");
      box.setAttribute("aria-label", title);
      const bar = add(box, "div", "", "update-bar");
      add(bar, "h2", title);
      button(bar, "STOP ALL", () => {
        close();
        if (context.stopAll) context.stopAll();
        else context.invoke("stop-all", {});
      }).className = "emergency";
      box.oncancel = event => {
        event.preventDefault();
        close();
      };
      return box;
    }

    function show(focus) {
      dialog.showModal();
      focus.focus();
    }

    const id = key => "updates." + key;
    const access = () => ({ ...context, context: context.context || "document" });
    const command = key => context.registry.commands.find(item => item.id === id(key));
    const risk = item => item.dangerClass.join(" · ");

    function reason(key) {
      return context.registry.reason(id(key), access()) ||
        (context.readOnly && key !== "check" ? "This document is read-only." : "") ||
        (typeof context.invoke !== "function" ? "Update service unavailable." : "") ||
        (pending ? "Wait for the current request." : "");
    }

    function bind(node, key, request, unavailable = "") {
      node.dataset.action = key;
      const blocked = reason(key) || unavailable;
      node.disabled = !!blocked;
      if (blocked) {
        node.title = blocked;
        node.setAttribute("aria-description", blocked);
      }
      if (context.requests && !blocked) context.requests[id(key)] = Object.freeze(request);
      return node;
    }

    function clearRequests() {
      if (!context.requests) return;
      for (const item of context.registry.commands) {
        if (item.page === "updates") delete context.requests[item.id];
      }
    }

    function action(parent, key, request, unavailable, label) {
      const item = command(key);
      if (!item) return;
      const node = button(parent, label || item.label, () => review(key, request));
      if (item.confirmation === "required") add(node, "span", risk(item), "ws-danger ws-status");
      return bind(node, key, request, unavailable);
    }

    function review(key, request) {
      if (reason(key)) return;
      const item = command(key);
      if (item.confirmation === "none") return run(key, request);
      const { from, to, tag, enabled } = request;
      const messages = {
        auto: (enabled ? "Enable" : "Disable") + " automatic GitHub release checks at launch.",
        quiet: "Hide future offline warnings. Release notifications stay on their current setting.",
        suppress: "Hide automatic prompts for " + tag + ". Manual checks still show the result.",
        download: "Download " + tag + " from GitHub and verify it. Restart requires a separate decision.",
        release: "Open the GitHub release page for " + tag + " in your browser.",
        restart: "Replace " + state.current + " with " + tag + " when work can safely stop. " +
          "The app will restart and keep the current version instead of the previous recovery copy.",
        rollback: "Go back from " + from + " to " + to + "? The app will restart when work can safely stop. " +
          "It will keep " + from + " for recovery. Settings stay as they are."
      };
      const box = open(item.label);
      add(box, "p", risk(item) + " · Revision " + context.revision, "ws-danger");
      add(box, "p", messages[key]);
      const row = add(box, "div", "", "update-actions");
      const cancel = button(row, key === "rollback" ? "Stay on this version" : "Cancel", close);
      const verbs = { rollback: "Go back when safe", auto: "Save setting", quiet: "Hide offline warnings",
        suppress: "Hide release prompt" };
      button(row, verbs[key] || item.label, () => run(key, request));
      show(cancel);
    }

    async function run(key, request) {
      if (reason(key)) return;
      const { registry, revision, documentId } = context;
      const event = { id: id(key), request, registryRevision: registry.revision, revision, documentId };
      close();
      pending = event;
      try {
        const item = registry.resolve(event, access());
        if (item.page !== "updates" || item.handler !== event.id) throw Error("Unknown command");
        feedback = key === "check" ? "Checking version…" : "Waiting for a response…";
        draw();
        const reply = await context.invoke(event.id, request);
        if (pending !== event) return;
        feedback = "";
        if (reply?.denied || reply?.status === 403 || reply?.status === 401) {
          deny();
          return;
        }
        if (key === "check") {
          snapshot = { ...snapshot, update: reply || {} };
        } else if (key === "release") {
          feedback = reply?.ok === true ? "Release page requested." : "Release page unavailable.";
        } else if (["auto", "quiet", "suppress"].includes(key)) {
          const saved = reply?.updates;
          const matches = key === "suppress" ? saved?.suppressed === true &&
            saved.dismissed_version === request.tag && saved.suppressed_at_behind === request.behind :
            Object.entries(request).every(([name, value]) => saved?.[name] === value);
          if (reply?.ok !== true || !matches) throw Error("Unconfirmed setting");
          snapshot = { ...snapshot, settings: { ...snapshot.settings, ...saved } };
          feedback = "Update preference saved.";
        } else {
          const expected = { download: ["downloading", "staged", "failed"], restart: ["handed_over", "failed"],
            rollback: ["going_back", "failed"] };
          if (!expected[key].includes(reply?.phase) || reply.tag !== (request.tag || request.to)) {
            throw Error("Unconfirmed change");
          }
          snapshot = { ...snapshot, install: reply };
        }
      } catch (error) {
        if (pending !== event) return;
        if (error?.status === 401 || error?.status === 403) return deny();
        if (key === "check") snapshot = { ...snapshot, update: {} };
        else if (key === "release") feedback = "Release page unavailable.";
        else if (["auto", "quiet", "suppress"].includes(key)) {
          feedback = "Preference change unconfirmed. Reopen Updates to check the setting.";
        } else {
          feedback = "Change unconfirmed. Reopen Updates to verify the result.";
          snapshot = { ...snapshot, install: null };
        }
      }
      pending = null;
      draw();
      const opener = page.querySelector('[data-action="' + key + '"]:enabled');
      (opener || page.querySelector('[data-action="check"]'))?.focus();
      if (key === "check") notice();
      if (["download", "restart", "rollback"].includes(key) &&
          ["downloading", "failed"].includes(state.install.phase)) {
        const box = open(state.install.phase === "failed" ? "Update failed" : "Updating");
        add(box, "p", installNotice(state.install));
        show(button(box, "OK", close));
      }
    }

    function checkbox(parent, key, label, checked, change) {
      const row = add(parent, "label");
      const input = add(row, "input");
      input.type = "checkbox";
      input.checked = checked;
      input.onchange = change;
      add(row, "span", label);
      add(row, "span", risk(command(key)), "ws-danger ws-status");
      return input;
    }

    function releaseActions(row, prompt) {
      const { check, download, install } = state;
      if (!check.tag || context.role !== "operator") return;
      if (install.in_place === true && (!prompt || download)) {
        action(row, "download", { tag: check.tag }, download ? "" : "Download already staged or in progress.",
          prompt ? "Download & install" : null);
      }
      action(row, "release", { tag: check.tag }, "", install.in_place === true ? null : "Update");
    }

    function notice() {
      const { check, install } = state;
      const available = check.kind === "newer";
      const offline = check.kind === "offline";
      const box = open(available ? "Update available" : offline ? "Update check unavailable" : "Check for Updates");
      add(box, "p", check.message);
      if (available) add(box, "p", "Running " + state.current + ". " +
        (install.in_place === true ? "The app verifies the download before you choose when to restart." :
          "Open the release page to download the new version."));
      const key = available ? "suppress" : "quiet";
      const request = available ? { tag: check.tag, behind: check.behind } : { offline_error_suppressed: true };
      let suppress;
      if ((available || offline) && context.role === "operator" && command(key)) {
        suppress = bind(checkbox(box, key, command(key).label, false), key, request);
      }
      const row = add(box, "div", "", "update-actions");
      const dismiss = button(row, available ? "Dismiss" : "OK", () => {
        if (suppress?.checked) review(key, request);
        else close();
      });
      releaseActions(row, true);
      show(dismiss);
    }

    function group(title) {
      const section = add(page, "section");
      add(section, "h2", title);
      return add(section, "div", "", "update-fields");
    }

    function deny() {
      close();
      clearRequests();
      pending = null;
      page.replaceChildren();
      add(page, "p", "Updates unavailable. Check your access and reopen the page.", "ws-warning")
        .setAttribute("role", "alert");
    }

    function draw() {
      close();
      clearRequests();
      if (context.registry.reason(id("check"), access())) return deny();
      page.replaceChildren();
      page.dataset.theme = context.theme || doc.body.dataset.theme || "dark";
      page.dataset.density = context.density || doc.body.dataset.density || "default";
      state = describe(snapshot);
      const { current, check, install, rollback, restart } = state;
      const checks = group("Updates");
      const top = add(checks, "div", "", "update-bar");
      add(top, "strong", "Running version · " + (current || "Unknown"), "ws-data");
      action(top, "check", {});
      add(checks, "p", versionNotice(snapshot.installation, current), "ws-secondary");
      const enabled = snapshot.settings?.enabled;
      if (command("auto") && context.role === "operator") {
        const input = checkbox(checks, "auto", command("auto").label, enabled === true, () => {
          input.checked = enabled;
          review("auto", { enabled: !enabled });
        });
        input.indeterminate = typeof enabled !== "boolean";
        bind(input, "auto", { enabled: !enabled }, input.indeterminate ? "Preference unknown." : "");
        add(checks, "p", "Automatically check for updates on GitHub when the app starts. " +
          "Packaged builds can verify downloads before restart.", "ws-secondary ws-status");
      }
      const status = add(checks, "p", pending ? feedback : check.message,
        check.kind === "offline" || check.kind === "invalid" ? "ws-warning" : "");
      status.setAttribute("role", "status");
      if (!pending && feedback) add(checks, "p", feedback).setAttribute("role", "status");
      if (pending || context.role !== "operator") return;
      const installGroup = group("Installation");
      const reviewText = [words(install.not_in_place), words(install.replaces)].filter(Boolean).join(" ");
      if (reviewText) add(installGroup, "p", reviewText, "ws-secondary");
      if (install.not_applied || install.last_update_not_applied) {
        add(installGroup, "p", words(install.not_applied) || "The last change could not be confirmed.", "ws-warning");
      }
      const result = add(installGroup, "p", installNotice(install),
        install.phase === "failed" ? "ws-danger" : restart ? "ws-valid" : "");
      result.setAttribute("role", "status");
      if (install.phase !== "failed" && words(install.said)) add(installGroup, "p", install.said);
      const row = add(installGroup, "div", "", "update-actions");
      releaseActions(row, false);
      if (install.in_place === true) {
        action(row, "restart", { tag: restart }, restart ? "" : "Check for a matching verified download first.");
      }
      const recovery = group("Kept version");
      add(recovery, "p", words(install.kept?.said) ||
        (install.kept === null ? "No kept version." : "Kept version unknown."));
      if (rollback) action(recovery, "rollback", rollback);
    }

    doc.addEventListener("cancelConfirmation", close, { signal: life.signal });
    doc.addEventListener("keydown", event => {
      if (event.key === "F12" && event.ctrlKey && event.shiftKey) close();
    }, { capture: true, signal: life.signal });
    draw();
    const settings = snapshot.settings || {};
    if (snapshot.startup && state && (state.check.kind === "offline" && !settings.offline_error_suppressed ||
        state.check.kind === "newer" && (!settings.suppressed || state.check.behind >= 2 ||
          state.check.behind > settings.suppressed_at_behind))) notice();

    return {
      update(next) {
        if (life.signal.aborted || next.documentId !== context.documentId ||
            !Number.isSafeInteger(next.revision) || next.revision <= context.revision) return false;
        pending = null;
        clearRequests();
        context = { ...context, ...next };
        snapshot = next.updates || {};
        feedback = "";
        draw();
        return true;
      },
      destroy() {
        life.abort();
        pending = null;
        clearRequests();
        close();
        page.remove();
      }
    };
  }

  return Object.freeze({ version: 1, mount, createRegistry, checkResult, describe });
});
