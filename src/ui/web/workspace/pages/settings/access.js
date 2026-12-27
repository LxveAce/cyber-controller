(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) module.exports = factory(require("../../kit/registry.js"));
  else root.CCAccess = factory(root.CCCommandRegistry);
})(globalThis, function (kit) {
  "use strict";

  const policies = {
    both: "the password and the key together", either: "the password or the key",
    password: "the password alone", key: "the key alone"
  };
  const handlers = [
    "load", "login", "reset", "setup", "password", "alone", "drives", "key", "policy",
    "make", "copy", "confirm", "drop", "removeCode", "remove", "wipe", "container", "confirmDanger", "suppress"
  ];

  function createRegistry({ slug, version, commands }) {
    if (slug !== "access") throw Error("Invalid Access page.");
    return kit.createRegistry({ version, commands, revision: "access-v1", disabled: {} }, {
      pages: [slug], contexts: ["document", slug], roles: ["operator", "viewer"],
      capabilities: ["madeHere", "localOnly"], handlers: handlers.map(key => "access." + key)
    });
  }

  function gateStatus(s) {
    const closed = message => ({ message, editable: false });
    if (s?.state === "corrupt") return closed("Gate settings are unreadable. Recover them with --recover-gate before restarting.");
    if (s?.state === "wiped") {
      const after = Number.isInteger(s.wiped_after) ? " after " + s.wiped_after + " failed attempts" : "";
      return closed(s.left_after_wipe > 0 ?
        "Wipe interrupted" + after + ". Protected files remaining: " + s.left_after_wipe + ". See --recover-gate or --reset-after-wipe." :
        "Keys destroyed" + after + ". Protected data cannot be recovered. A fresh start requires --reset-after-wipe.");
    }
    if (s?.state === "unconfigured") {
      if (s.vault !== "absent" && !s.vault_kept_open) return closed("Vault without a gate. The next start will fail. Use --recover-gate.");
      return { editable: true, message: "Off. The app starts without asking." +
        (s.vault_kept_open ? " The vault opens automatically. Only file permissions protect its contents." : "") };
    }
    if (s?.state !== "configured" || !Object.hasOwn(policies, s.policy) ||
        ![s.has_key, s.has_password, s.has_recovery].every(v => typeof v === "boolean") ||
        !(s.has_key || s.has_password) || (s.policy === "password" && !s.has_password) ||
        (s.policy === "key" && !s.has_key)) return closed("Gate status unavailable. Refresh access before editing.");
    const factor = s.has_key && s.has_password ? policies[s.policy] : s.has_key ? "the key" : "the password";
    const notes = ["On. Startup requires " + factor + ".", s.has_key && s.key_id ? "USB key " + s.key_id + "." : ""];
    if (s.unlocked_with_recovery) notes.push("Unlocked with recovery. Replace the password or key now.");
    if (s.locked) notes.push("Locked after failed attempts. Retry in " + s.remaining_secs + " seconds.");
    if (s.change_pending) notes.push("An interrupted change will be resolved at the next unlock.");
    if (s.vault === "absent") notes.push("The next unlock creates the encrypted vault.");
    if (s.vault === "corrupt") notes.push("The encrypted vault is unreadable.");
    if (s.vault_both === "done") notes.push("The vault requires both factors." +
      (s.vault_factors?.includes("recovery") ? " Recovery is the only alternative." : " Losing either factor means permanent loss."));
    if (["waiting", "failed"].includes(s.vault_both)) {
      const single = ["password", "key"].filter(k => s.vault_factors?.includes(k));
      notes.push(s.vault_both === "failed" ? "Vault change failed." : "Vault change pending.",
        "The vault and earlier copies can still open with " + (single.join(" or ") || "a single factor") + " alone. Earlier copies stay exposed.",
        s.both_needs_answer ? "Confirm a recovery code and apply the policy again." : "Retry at the next unlock with both factors.");
    } else if (s.vault_opens_alone?.length) {
      notes.push("The vault still accepts " + s.vault_opens_alone.join(" or ") + " alone. Apply the policy again to remove that access.");
    }
    if (s.duress_threshold > 0) notes.push("Keys will be destroyed after " + s.duress_threshold + " consecutive wrong secrets.");
    return { editable: true, message: notes.filter(Boolean).join(" ") };
  }

  function recoveryStatus(s) {
    if (!s.has_recovery) return "No recovery code. Losing a required factor can permanently lock you out.";
    const note = s.recovery_unconfirmed ? (s.recovery_confirmed ?
      "Both codes work until the replacement is confirmed." : "The unconfirmed code already works.") : "Recovery code set.";
    if (!s.recovery_confirmed || typeof s.recovery_proven !== "boolean") return note;
    return note + (s.recovery_proven ? " The confirmed code opened this vault." :
      " The confirmed code has yet to prove it can open this vault.");
  }

  function matchesEnding(code, text) {
    const normalize = value => value.toUpperCase().replace(/[\s-]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
    return normalize(text).length === 4 && normalize(text) === normalize(code).slice(-4);
  }

  function validWipe(w) {
    return [w?.floor, w?.limit, w?.threshold].every(Number.isSafeInteger) &&
      w.floor > 0 && w.floor <= w.limit && (w.threshold === 0 || (w.threshold >= w.floor && w.threshold <= w.limit)) &&
      [w.destroys, w.keeps].every(list => Array.isArray(list) && list.length &&
        list.every(text => typeof text === "string" && text.trim()));
  }

  function confirmsGate(key, request, data) {
    const s = data.state;
    if (!gateStatus(s).editable) return false;
    if (key === "remove") return s.state === "unconfigured" && typeof data.vault_kept === "boolean";
    if (s.state !== "configured") return false;
    switch (key) {
      case "password": return s.has_password;
      case "alone": return s.has_password && s.policy === "password";
      case "key": return s.has_key && typeof data.key_id === "string" && s.key_id === data.key_id;
      case "policy": return s.policy === request.policy;
      case "make": return s.has_recovery && s.recovery_unconfirmed === true;
      case "confirm": return s.has_recovery && s.recovery_confirmed === true && s.recovery_unconfirmed === false;
      case "drop": return s.recovery_unconfirmed === false;
      case "removeCode": return !s.has_recovery && typeof data.gate_only === "boolean";
      case "wipe": return validWipe(data.duress) && data.duress.threshold === request.threshold &&
        s.duress_threshold === request.threshold;
      default: return false;
    }
  }

  function mount(host, context) {
    let page = render(host, context);
    return {
      get ready() { return page?.ready; },
      update(next) {
        if (!page || next.documentId !== context.documentId || !Number.isSafeInteger(next.revision) ||
            next.revision <= context.revision) return false;
        page.destroy();
        context = { ...context, ...next };
        page = render(host, context);
        return true;
      },
      destroy() { page?.destroy(); page = null; }
    };
  }

  function render(host, context) {
    const { registry, documentId, revision } = context;
    const access = { ...context, context: context.context || "document" };
    const doc = host.ownerDocument;
    const life = new AbortController();
    const { signal } = life;
    const items = new Map(registry.commands.filter(item => item.page === "access").map(item => [item.id, item]));
    const item = key => items.get("access." + key);
    const reason = key => registry.reason("access." + key, access) ||
      (item(key).confirmation === "required" && (!context.csrf || !context.stopAll) ?
        "Reopen the workspace to review changes." : "");
    function authorized(key, request = {}) {
      if (signal.aborted || reason(key)) return false;
      const id = "access." + key;
      const command = registry.resolve({ id, request, documentId, revision, registryRevision: registry.revision }, access);
      return command.page === "access" && command.handler === id;
    }
    function add(parent, tag, text = "", className = "") {
      const node = doc.createElement(tag);
      node.className = className;
      node.textContent = text;
      parent.append(node);
      return node;
    }
    const row = parent => add(parent, "div", "", "access-row");
    const note = (parent, text, style = "ws-secondary") => add(parent, "p", text, "ws-status " + style);
    function group(parent, title) {
      const section = add(parent, "section");
      add(section, "h2", title);
      return add(section, "div", "", "access-stack");
    }
    function field(parent, label, type = "password") {
      const line = add(parent, "label", label, "access-field");
      const input = add(line, type === "select" ? "select" : "input");
      if (type !== "select") input.type = type;
      else input.setAttribute("aria-label", label);
      input.autocomplete = type === "password" ? "new-password" : "off";
      input.spellcheck = false;
      return input;
    }
    function button(parent, label, run) {
      const b = add(parent, "button", label);
      b.type = "button";
      b.addEventListener("click", () => run(b));
      return b;
    }
    const risk = key => [...item(key).dangerClass, ...item(key).qualifiers].join(" · ");
    function action(parent, key, run, label = item(key).label) {
      const b = button(parent, label, run);
      b.dataset.action = key;
      if (item(key).confirmation === "required") {
        add(b, "span", risk(key), item(key).dangerClass.includes("ERASES") ? "ws-status ws-danger" : "ws-status ws-warning");
      }
      if (reason(key)) {
        b.disabled = true;
        note(parent, reason(key), "ws-warning");
      }
      return b;
    }
    function link(parent, key, path) {
      if (!authorized(key)) return note(parent, reason(key), "ws-warning");
      const a = add(parent, "a", item(key).label);
      a.href = path;
      a.addEventListener("click", e => { if (!authorized(key)) e.preventDefault(); });
    }

    const page = add(host, "section", "", "access-page");
    page.dataset.workspace = "";
    page.dataset.theme = context.theme || doc.body.dataset.theme || "dark";
    page.dataset.density = context.density || doc.body.dataset.density || "";
    page.setAttribute("aria-label", "Access");
    if (!item("load")) {
      note(page, "Access settings require an operator on this computer.");
      return { ready: Promise.resolve(), destroy: () => page.remove() };
    }
    const bar = row(page);
    const refresh = action(bar, "load", load);
    const status = note(bar, "");
    status.setAttribute("role", "status");
    const settingsNotice = note(page, "", "ws-warning");
    settingsNotice.hidden = true;
    const form = add(page, "fieldset", "", "access-columns");
    const left = add(form, "div", "", "access-stack");
    const right = add(form, "div", "", "access-stack");
    let gate, wipe, drives, wanted, current;
    let dialog;
    function say(text, warn = false) {
      status.className = warn ? "ws-status ws-warning" : "ws-status";
      status.textContent = text;
    }
    function clearPrivate() {
      for (const input of page.querySelectorAll("input[type=password]")) input.value = "";
    }
    function dismiss(cancel = true) {
      if (!dialog) return;
      const closed = dialog;
      dialog = null;
      closed.panel.close();
      closed.panel.replaceChildren();
      closed.panel.remove();
      if (cancel) {
        clearPrivate();
        closed.cancel?.();
      }
      if (closed.opener.isConnected) closed.opener.focus();
      else refresh.focus();
    }
    function destroy() {
      life.abort();
      clearPrivate();
      dismiss(false);
      page.remove();
    }
    function modal(opener, key, title, cancel, cancelText = "Cancel") {
      const panel = add(page, "dialog");
      dialog = { panel, opener, cancel };
      panel.setAttribute("aria-label", title);
      panel.addEventListener("cancel", e => { e.preventDefault(); dismiss(); });
      const header = row(panel);
      button(header, "STOP ALL", () => { dismiss(); context.stopAll(); }).className = "emergency";
      add(header, "h2", title);
      note(panel, risk(key) + " · This computer · Revision " + revision, "ws-danger");
      const content = add(panel, "div", "", "access-stack");
      const footer = row(panel);
      const back = button(footer, cancelText, () => dismiss());
      back.autofocus = true;
      panel.showModal();
      back.focus();
      return { content, footer, panel };
    }
    doc.addEventListener("cancelConfirmation", () => {
      dismiss();
      if (left.querySelector(".access-question")) keepSettings();
    }, { signal });
    form.addEventListener("input", () => { if (dialog) dismiss(); });
    form.addEventListener("change", () => { if (dialog) dismiss(); }, true);
    function busy(value) {
      refresh.disabled = form.disabled = value;
      page.setAttribute("aria-busy", String(value));
    }
    async function read(path) {
      try {
        const res = await context.fetch(path, { credentials: "same-origin", cache: "no-store", redirect: "error", signal });
        if (res.ok) return await res.json();
        return { denied: res.status === 401 || res.status === 403 };
      } catch { return null; }
    }
    async function load() {
      if (dialog || !authorized("load")) return say(reason("load") || "Access denied.", true);
      settingsNotice.hidden = true;
      busy(true);
      clearPrivate();
      wanted = null;
      say("Reading gate status and checking access mode…");
      const [state, remote, settings, limits, media] = await Promise.all([
        read("/api/gate-status"), read("/api/remote-access"), read("/api/settings"),
        read("/api/gate/duress"), authorized("drives") ? read("/api/gate/drives") : null
      ]);
      if (signal.aborted) return;
      busy(false);
      if (!authorized("load") || [state, remote, settings].some(data => data?.denied)) {
        left.replaceChildren();
        right.replaceChildren();
        return say("Access denied. Sign in again and refresh access.", true);
      }
      gate = state;
      drives = media;
      wipe = limits;
      drawGate();
      right.replaceChildren();
      drawLogin(remote);
      drawSettings(settings, add(right, "div", "", "access-stack"));
      say("Review each change before applying it.");
    }

    function review(opener, key, message, change, { title, verb, cancel, cancelText } = {}) {
      if (dialog || form.disabled || !authorized(key, change.request)) return;
      const { content, footer, panel } = modal(opener, key, title || item(key).label, () => {
        cancel?.();
        say("Cancelled. No change sent.");
      }, cancelText);
      add(content, "p", message);
      button(footer, verb || item(key).label, () => {
        if (dialog?.panel !== panel || !panel.open) return;
        if (!authorized(key, change.request) || JSON.stringify(change.body()) !== frozen) {
          dismiss();
          return say("Access or inputs changed. Review again.", true);
        }
        dismiss(false);
        submit(key, change, frozen);
      });
      const frozen = JSON.stringify(change.body());
    }

    async function submit(key, change, body) {
      clearPrivate();
      busy(true);
      const confirmation = WorkspaceRoutes.confirmationSignal(doc);
      say("Waiting for the app…");
      try {
        const res = await context.fetch(change.path, { method: "POST", signal, credentials: "same-origin",
          cache: "no-store", redirect: "error", body,
          headers: { "Content-Type": "application/json", "X-CSRF-Token": context.csrf } });
        if (signal.aborted) return;
        const data = await res.json();
        if (signal.aborted) return;
        busy(false);
        if (!authorized(key, change.request)) throw Error();
        if (data?.error === "unfinished") throw Error();
        if (!res.ok && res.status < 500) {
          if (res.status === 409 && typeof data.message === "string" &&
              ((data.error === "needs_answer" && ["policy", "removeCode"].includes(key)) ||
               (data.error === "needs_open_vault" && key === "removeCode"))) {
            if (confirmation.aborted) return keepSettings();
            return warning(key, change.request, data);
          }
          if (res.status === 401 || (res.status === 403 && data.error !== "not_proved" &&
              change.path !== "/api/web-password")) {
            left.replaceChildren();
            right.replaceChildren();
            return say("Access denied. Check your sign-in and local access, then reopen the page.", true);
          }
          change.cancel?.();
          return say(data.message || data.error || "Change refused. Check the inputs and refresh access.", true);
        }
        if (!res.ok || data?.ok !== true || !change.done(data, confirmation)) throw Error();
      } catch {
        if (signal.aborted) return;
        busy(false);
        form.disabled = true;
        say("Uncertain write. Refresh access to check the result before trying again.", true);
      }
    }

    function drawLogin(remote) {
      const box = group(right, "Remote Access");
      if (typeof remote?.local_only !== "boolean" || typeof remote.username !== "string") {
        return note(box, "Server mode unavailable. Refresh access to check again.", "ws-warning");
      }
      const local = remote.local_only;
      const location = doc.location;
      const address = local ? location.origin : remote.lan_ip && remote.port ?
        location.protocol + "//" + remote.lan_ip + ":" + remote.port : "";
      add(box, "strong", local ? "This computer only" : "Network listening enabled");
      if (address && address !== "null") add(box, "code", address + "/reform");
      note(box, local ? "A phone needs a separate network server. The touch remote needs a running server." :
        "Suggested address only. The firewall may prevent access. On a phone, open over HTTPS and choose Install app or Add to Home Screen. A live server is required.");
      const source = { saved: "Saved on this computer", env: "From CC_WEB_PASS", generated: "One-time password" };
      const origin = add(box, "p", "Login password · " + (source[remote.source] || "Source unknown"));
      if (remote.source === "generated" && remote.generated === true && remote.revealed === true &&
          local && !reason("login") && access.capabilities.localOnly &&
          typeof remote.password === "string") {
        const reveal = add(box, "details");
        add(reveal, "summary", "Show one-time password");
        const password = add(reveal, "code");
        reveal.ontoggle = () => { password.textContent = reveal.open ? remote.password : ""; };
      } else if (remote.generated) note(box, remote.message || "Check the console on the host computer.");
      if (reason("login")) return note(box, "Login user · " + remote.username + ". " + reason("login"), "ws-warning");
      const old = field(box, "Current password");
      old.autocomplete = "current-password";
      const user = field(box, "Login username", "text");
      user.value = remote.username;
      const next = field(box, "New password");
      const buttons = row(box);
      const result = note(box, "Use at least 8 characters. A wrong current password counts as a failed sign-in.");
      result.setAttribute("role", "status");
      for (const key of ["login", "reset"]) action(buttons, key, opener => {
        const reset = key === "reset";
        if (!old.value) { old.focus(); result.textContent = "Type the current password first."; return; }
        if (!reset && next.value.length < 8) { next.focus(); result.textContent = "Use at least 8 characters."; return; }
        const username = user.value.trim() || remote.username;
        review(opener, key, (reset ?
          "Forget the saved password for " + remote.username + "? The current password works until restart. The next start uses CC_WEB_PASS or a one-time password." :
          "Save a new password for " + username + " on this computer. It takes effect immediately.") +
          " Other sessions and connections will be signed out. This session stays open.", {
          request: reset ? {} : { username }, path: "/api/web-password",
          body: () => reset ? { reset: true, current_password: old.value } :
            { username: user.value.trim() || remote.username, current_password: old.value, new_password: next.value },
          done(data) {
            if (reset ? data.reset !== true || typeof data.removed !== "boolean" :
                data.username !== username || data.source !== "saved") return false;
            if (!reset) {
              remote.username = user.value = username;
              box.querySelector("details")?.remove();
              origin.textContent = "Login password · Saved on this computer";
            }
            result.textContent = reset ? data.note || (data.removed ? "Saved password cleared." : "No saved password.") :
              "Password saved. Use it next time you sign in.";
            say(result.textContent);
            context.socket?.disconnect();
            context.socket?.connect();
            return true;
          }
        }, reset ? { title: "Forget the saved password?", verb: "Reset" } : {});
      });
    }

    function drawSettings(reply, controls) {
      controls.replaceChildren();
      settingsNotice.textContent = [reply?.recovery?.message || reply?.problem, reply?.invalid].filter(Boolean).join(" ");
      settingsNotice.hidden = !settingsNotice.textContent;
      const s = reply?.settings;
      if (!reply?.ok || ![s?.safety?.confirm_dangerous, s?.safety?.suppress_all_warnings,
          s?.security?.secure_container].every(value => typeof value === "boolean")) {
        return note(controls, "Settings unavailable. Refresh access to check again.", "ws-warning");
      }
      const container = group(controls, "Secure Container");
      const safety = group(controls, "Safety & Disclaimers");
      function toggle(parent, key, section, name, label, help) {
        const line = add(parent, "label", "", "access-toggle");
        const check = add(line, "input");
        check.type = "checkbox";
        check.name = name;
        check.checked = s[section][name];
        check.disabled = !!reason(key);
        add(line, "span", label);
        note(parent, risk(key) + " · " + (reason(key) || help), "ws-warning");
        const repair = reply.rejected?.includes(section + "." + name);
        function save(opener) {
          const enabled = check.checked;
          const cancel = () => { check.checked = s[section][name]; };
          const needsGate = key === "container" && enabled && gate?.state !== "configured";
          const choice = repair ? label + " · " + (enabled ? "On" : "Off") + ", the saved value could not be read" :
            (enabled ? "Turn on " : "Turn off ") + label;
          review(opener, key, choice + ". " + help, {
            request: { enabled }, path: "/api/settings", cancel,
            body: () => ({ [section]: { [name]: check.checked } }),
            done(data) {
              if (data.settings?.[section]?.[name] !== enabled) return false;
              drawSettings(data, controls);
              controls.querySelector("input[name=" + name + "]")?.focus();
              say(data.run_only ? "Changed for this run only. The setting was not saved." : "Setting saved.", data.run_only);
              return true;
            }
          }, { cancel, title: needsGate ? "Secure container needs the access gate" : item(key).label, verb: "Save setting" });
        }
        check.addEventListener("change", () => save(check));
        if (repair) action(row(parent), key, save, "Save as shown · " + label + (check.checked ? " · On" : " · Off"));
      }
      toggle(container, "container", "security", "secure_container", "Encrypt saved macros",
        "With encryption on, saving a macro requires an unlocked access gate. Exports stay in plaintext.");
      toggle(safety, "confirmDanger", "safety", "confirm_dangerous", item("confirmDanger").label,
        "When off, dangerous commands may run without a prompt.");
      toggle(safety, "suppress", "safety", "suppress_all_warnings", item("suppress").label,
        "Controlled lab use only. This overrides per-command confirmations after the first-use notice. You remain responsible for lawful, authorized use.");
    }

    function gateChange(opener, key, path, message, request, payload, success, options) {
      review(opener, key, message, {
        path: "/api/gate/" + path, request,
        body: () => ({ ...(current?.value ? { current: current.value } : {}), ...payload() }),
        done(data, confirmation) {
          if (!confirmsGate(key, request, data)) return false;
          gate = data.state;
          if (key === "wipe") wipe = data.duress;
          if (key !== "make") wanted = null;
          drawGate();
          say(typeof success === "function" ? success(data) : success);
          if (key === "make" && confirmation.aborted) say(unconfirmed, true);
          else if (key === "make") showCode(data.code);
          else left.querySelector("[data-action=" + key + "]")?.focus();
          return true;
        }
      }, options);
    }

    function keepSettings() {
      left.querySelector(".access-question")?.remove();
      clearPrivate();
      wanted = null;
      say("Kept the current settings.");
    }

    function warning(key, request, data) {
      left.querySelector(".access-question")?.remove();
      const gateOnly = data.error === "needs_open_vault";
      const question = add(left, "div", "", "access-question");
      question.setAttribute("role", "alert");
      add(question, "h3", key === "policy" ? "Policy warning" : "Recovery warning");
      add(question, "p", data.message);
      note(question, "Enter the current password or use the key again before continuing.");
      const buttons = row(question);
      const back = button(buttons, "Keep things as they are", () => {
        keepSettings();
        left.querySelector("[data-action=" + key + "]")?.focus();
      });
      if (key === "policy") {
        wanted = request.policy;
        action(buttons, "make", opener => makeCode(opener), "Make a recovery code first");
      }
      const verb = gateOnly ? "Remove it from the gate anyway" : "Yes, go on without a recovery code";
      action(buttons, key, opener => {
        if (key === "policy") applyPolicy(opener, request.policy, true, data.message);
        else removeCode(opener, !gateOnly || request.without_code, gateOnly, data.message);
      }, verb);
      left.prepend(question);
      back.focus();
      say("Review the warning before continuing.", true);
    }

    function applyPolicy(opener, policy, without, warning = "") {
      gateChange(opener, "policy", "policy", "A start will ask for " + policies[policy] + ". " +
        (policy === "both" ? "The vault will need both factors. A working recovery code is the only other way in. " : "") + warning,
        { policy, without_code: without }, () => ({ policy, ...(without ? { without_code: "yes" } : {}) }),
        "The policy is changed.", { verb: without ? "Yes, go on without a recovery code" : "Apply" });
    }

    function removeCode(opener, without = false, gateOnly = false, warning = "") {
      gateChange(opener, "removeCode", "recovery-code/remove", "Remove recovery access from the gate. " + warning,
        { without_code: without, gate_only: gateOnly },
        () => ({ ...(without ? { without_code: "yes" } : {}), ...(gateOnly ? { gate_only: "yes" } : {}) }),
        data => "The gate no longer accepts a recovery code." + (data.gate_only ?
          " It may still open the vault file until the vault is reopened and updated." : ""),
        { verb: gateOnly ? "Remove it from the gate anyway" : "Remove the recovery code" });
    }

    function makeCode(opener) {
      gateChange(opener, "make", "recovery-code", "The new code can open the app immediately. It replaces any pending code. Store it away from this computer.",
        {}, () => ({}), "Recovery code created.");
    }

    const unconfirmed = "Not confirmed. The code still works until used, replaced or dropped.";
    function showCode(code) {
      if (typeof code !== "string" || code.length < 4) return say("The app did not return the new code. Make another.", true);
      const opener = left.querySelector("[data-action=make]");
      const { content, footer, panel } = modal(opener, "confirm", "Recovery code", () => {
        say(unconfirmed, true);
      }, "Not now");
      add(content, "p", "Write this down now. It appears only once. Keep it away from this computer. It can replace both the password and key at startup.");
      add(content, "code", code);
      note(content, recoveryStatus(gate), "ws-warning");
      const copyLine = row(content);
      const result = note(content, "");
      result.setAttribute("role", "status");
      const copy = action(copyLine, "copy", () => {
        copy.disabled = true;
        const choice = row(copyLine);
        note(choice, "Other apps can read the clipboard.", "ws-warning");
        function finish() {
          choice.remove();
          copy.disabled = false;
          copy.focus();
        }
        button(choice, "Cancel", finish).focus();
        button(choice, "Copy code", async () => {
          if (dialog?.panel !== panel || !authorized("copy")) return;
          finish();
          try {
            if (context.copy) await context.copy(code);
            else await doc.defaultView.navigator.clipboard.writeText(code);
            result.textContent = "Copied. Clear the clipboard after writing it down.";
          } catch { result.textContent = "Copy failed. Write down the code from the screen."; }
        });
      });
      const ending = field(content, "Recovery code ending");
      note(content, "Enter the last four characters. Confirmation retires the previous code.");
      const error = note(content, "", "ws-warning");
      error.setAttribute("role", "alert");
      action(footer, "confirm", () => {
        if (dialog?.panel !== panel || !authorized("confirm")) return;
        if (!matchesEnding(code, ending.value)) {
          error.textContent = "That is not how the code ends.";
          ending.focus();
          return;
        }
        const previous = gate.recovery_confirmed;
        dismiss(false);
        submit("confirm", {
          path: "/api/gate/recovery-code/confirm",
          done(data) {
            if (!confirmsGate("confirm", {}, data)) return false;
            gate = data.state;
            drawGate();
            say("Confirmed." + (previous ? " The previous code no longer works." : "") + " " + recoveryStatus(gate));
            left.querySelector("[data-action=make]").focus();
            return true;
          }
        }, JSON.stringify({ code }));
      });
    }

    function drawGate() {
      current = null;
      left.replaceChildren();
      const box = group(left, "Access Gate");
      const state = gateStatus(gate);
      const summary = add(box, "p", state.message, state.editable ? "" : "ws-warning");
      summary.setAttribute("role", "status");
      if (!state.editable) return;
      note(box, "A password or USB key protects startup. The app stores salted hashes. Changes apply at the next launch.");
      if (reason("setup") || drives?.denied) {
        note(box, reason("setup") || "Gate changes require a local session. Refresh access.", "ws-warning");
        if (gate.has_recovery) note(box, recoveryStatus(gate));
        return;
      }
      link(box, "setup", "/work/settings/access?pane=setup");
      const on = gate.state === "configured";
      if (on && (gate.has_password || gate.has_recovery)) {
        current = field(box, gate.has_password ? "Current admin password" + (gate.has_recovery ? ", or the recovery code" : "") : "Recovery code");
        current.autocomplete = "current-password";
      }
      if (on && gate.has_key) note(box, "Insert the key to prove access without typing a secret.");
      const password = field(box, "New admin password");
      const repeat = field(box, "The same again");
      const passActions = row(box);
      function setPassword(opener, alone) {
        if (!password.value || password.value !== repeat.value) {
          say("Type the same new admin password twice.", true);
          return repeat.focus();
        }
        gateChange(opener, alone ? "alone" : "password", "password", alone ?
          "Only the new password or recovery code will open the vault. The key will no longer work." :
          "Set the admin password for this app and its encrypted vault.", {},
          () => ({ new: password.value, ...(alone ? { alone: "yes" } : {}) }), "Admin password set.");
      }
      action(passActions, "password", b => setPassword(b, false), gate.has_password ? "Change the password" : "Set a password");
      if (gate.unlocked_with_recovery && gate.has_password && gate.has_key) {
        action(passActions, "alone", b => setPassword(b, true));
      }
      const drive = field(box, "Drive for the key", "select");
      const media = row(box);
      const fixed = note(box, "", "ws-warning");
      function listDrives() {
        drive.replaceChildren();
        const names = Array.isArray(drives?.drives) ? drives.drives.filter(v => typeof v === "string" && v) : [];
        const marked = Array.isArray(drives?.fixed) ? drives.fixed : [];
        for (const name of names) {
          const suffix = marked.includes(name) ? " (" + (drives.fixed_mark || "Fixed drive") + ")" : "";
          add(drive, "option", name + suffix).value = name;
        }
        if (!names.length) add(drive, "option", drives?.drives ? "No drive available" : "Drives unavailable").value = "";
        fixed.textContent = marked.length ? drives.fixed_note || "A fixed drive may stay connected." : "";
      }
      listDrives();
      action(media, "drives", async () => {
        if (!authorized("drives")) return;
        busy(true);
        drives = await read("/api/gate/drives");
        if (signal.aborted) return;
        busy(false);
        if (drives?.denied) return drawGate();
        listDrives();
        drive.focus();
      });
      action(media, "key", opener => {
        if (!drive.value) return say("Insert a drive and choose Look again.", true);
        const name = drive.value;
        gateChange(opener, "key", "key", "Write a new USB key to " + name + ". Any existing key will stop working. " + fixed.textContent,
          { drive: name }, () => ({ drive: drive.value }), data => "Key " + (data.key_id || "") + " written to " + name + ". Keep it safe.");
      }, gate.has_key ? "Make a new key" : "Make a key");
      if (!on) return;
      if (gate.has_password && gate.has_key) {
        const policy = field(box, "A start asks for", "select");
        for (const [value, label] of Object.entries(policies)) add(policy, "option", label).value = value;
        policy.value = wanted || gate.policy;
        policy.addEventListener("change", () => {
          left.querySelector(".access-question")?.remove();
          wanted = null;
        });
        const actions = row(box);
        action(actions, "policy", b => applyPolicy(b, policy.value, false));
        if (wanted && gate.recovery_proven) {
          note(actions, "Recovery verified. Apply the pending policy when ready.");
          action(actions, "policy", b => applyPolicy(b, policy.value, false), "Apply it now");
          button(actions, "Keep things as they are", () => { wanted = null; clearPrivate(); drawGate(); });
        }
      }
      const recovery = group(left, "Recovery");
      note(recovery, recoveryStatus(gate), gate.recovery_proven ? "ws-secondary" : "ws-warning");
      const codes = row(recovery);
      action(codes, "make", makeCode, gate.has_recovery ? "Make a new recovery code" : "Make a recovery code");
      if (gate.recovery_unconfirmed) action(codes, "drop", b => gateChange(b, "drop", "recovery-code/drop",
        "Discard the pending code. A previously confirmed code will still work.", {}, () => ({}), "Pending code dropped."));
      if (gate.has_recovery) action(codes, "removeCode", b => removeCode(b));
      drawWipe();
      action(row(left), "remove", opener => gateChange(opener, "remove", "remove",
        "Startup will no longer ask for proof. The app will open the encrypted vault automatically. Only file permissions will protect it.",
        {}, () => ({}), data => "Access gate removed." + (data.vault_kept ? " The vault is kept and opens automatically." : ""),
        { verb: "Remove the gate", cancelText: "Keep the gate" }));
    }

    function drawWipe() {
      const box = group(left, "Duress wipe");
      if (!validWipe(wipe)) return note(box, "Wipe details unavailable. Refresh access before changing the limit.", "ws-warning");
      note(box, (wipe.threshold ? "On after " + wipe.threshold + " consecutive wrong secrets." : "Off.") +
        " This cannot be undone. A wrong password, wrong recovery code or another gate’s key counts. A missing drive does not. Overwritten data may still be recoverable on solid-state drives.", "ws-warning");
      const details = add(box, "div", "", "access-lists");
      for (const name of ["destroys", "keeps"]) {
        const part = add(details, "div");
        const title = "What the wipe " + name;
        add(part, "strong", title);
        const list = add(part, "ul");
        list.setAttribute("aria-label", title);
        for (const text of wipe[name]) add(list, "li", text);
      }
      const first = field(box, "Wrong secrets in a row before the app destroys its keys", "text");
      const second = field(box, "The same number again, to turn it on", "text");
      first.inputMode = second.inputMode = "numeric";
      const range = "Enter 0 for off or " + wipe.floor + " to " + wipe.limit + " to turn it on.";
      note(box, range);
      action(row(box), "wipe", opener => {
        const typed = first.value.trim();
        const n = Number(typed);
        if (!/^\d{1,3}$/.test(typed) || (n && (n < wipe.floor || n > wipe.limit))) return say(range, true);
        if (n && second.value.trim() !== typed) return say("Enter the same limit twice.", true);
        gateChange(opener, "wipe", "duress", n ?
          "After " + n + " wrong secrets in a row, you permanently lose access. Destroys: " + wipe.destroys.join(", ") +
            ". Keeps: " + wipe.keeps.join(", ") + "." : "Turn off destruction of keys after failed attempts.",
          { threshold: n }, () => ({ threshold: first.value.trim(), ...(n ? { again: second.value.trim() } : {}) }),
          n ? "Duress wipe set after " + n + " wrong secrets." : "Duress wipe off.");
      });
    }

    return { ready: load(), destroy };
  }

  return Object.freeze({ version: 1, mount, createRegistry, gateStatus, recoveryStatus, matchesEnding, validWipe, confirmsGate });
});
