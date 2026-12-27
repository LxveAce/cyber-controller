(function (root) {
  "use strict";

  const policies = {
    both: "Both password and key", either: "Either password or key",
    password: "Password only", key: "Key only"
  };
  const changes = {
    policy: ["policy", "Policy not changed."],
    password: ["password", "Admin password not changed."],
    key: ["key", "Physical key not created."],
    make: ["recovery-code", "No recovery code was made."],
    confirm: ["recovery-code/confirm", "Recovery code not confirmed."],
    remove: ["recovery-code/remove", "Recovery code not removed."],
    duress: ["duress", "Duress self-wipe not changed."],
    clear: ["remove", "Access gate not removed."]
  };
  const id = name => "access-setup." + name;
  const catalog = {
    pages: ["access"], contexts: ["document"], roles: ["operator", "viewer"],
    capabilities: ["local"], handlers: ["status", "drives", "close", ...Object.keys(changes)].map(id)
  };

  function validState(state) {
    return ["configured", "unconfigured"].includes(state?.state) &&
      Object.hasOwn(policies, state.policy) && ["absent", "ok", "corrupt"].includes(state.vault) &&
      ["has_password", "has_key", "has_recovery", "locked", "recovery_confirmed",
        "recovery_unconfirmed", "change_pending"].every(key => typeof state[key] === "boolean") &&
      Number.isSafeInteger(state.duress_threshold) && state.duress_threshold >= 0;
  }

  function validThreshold(value, limits) {
    return /^(0|[1-9][0-9]{0,2})$/.test(value) &&
      (value === "0" || (+value >= limits.floor && +value <= limits.limit));
  }

  function snapshot(state) {
    return JSON.stringify([state.state, state.policy, state.has_password, state.has_key, state.key_id,
      state.has_recovery, state.recovery_confirmed, state.recovery_unconfirmed, state.recovery_proven,
      state.vault, state.vault_factors, state.vault_both, state.change_pending, state.locked,
      state.duress_threshold, state.unlocked_with_recovery]);
  }

  function outcome(name, result, request) {
    const s = result?.state;
    if (result?.ok !== true || result.error || !validState(s)) return;
    switch (name) {
      case "policy":
        if (s.policy === request.policy) return "Policy set to " + policies[s.policy] + ".";
        break;
      case "password":
        if (s.has_password) return "Admin password set for the next launch.";
        break;
      case "key":
        if (s.has_key && result.key_id && result.key_id === s.key_id)
          return "Physical key " + s.key_id + " created on " + request.drive + " for the next launch.";
        break;
      case "duress":
        if (s.duress_threshold === request.threshold && result.duress?.threshold === request.threshold)
          return request.threshold ? "Duress self-wipe is on after " + request.threshold +
            " consecutive wrong secrets. Applies immediately." : "Duress self-wipe is off immediately.";
        break;
      case "make":
        if (s.has_recovery && s.recovery_unconfirmed && typeof result.code === "string" && result.code)
          return "New recovery code awaiting confirmation.";
        break;
      case "confirm":
        if (s.has_recovery && s.recovery_confirmed && !s.recovery_unconfirmed)
          return "Recovery code confirmed. Any previous code no longer works.";
        break;
      case "remove":
        if (!s.has_recovery && typeof result.gate_only === "boolean")
          return result.gate_only ? "Removed from the gate only. The code may still open the vault file until the next unlock." :
            "Recovery code removed from the gate and any open vault.";
        break;
      case "clear":
        if (s.state === "unconfigured" && !s.has_password && !s.has_key && !s.has_recovery &&
            !s.duress_threshold && typeof result.vault_kept === "boolean")
          return "Access gate removed. The app starts without asking." + (result.vault_kept ?
            " Only account file permissions protect the retained vault. Set a password or create a key to protect it." : "");
    }
  }

  function mount(host, context) {
    let pane = render(host, context);
    return {
      get ready() { return pane.ready; },
      update(next) {
        if (!pane || next.documentId !== context.documentId || !Number.isSafeInteger(next.revision) ||
            next.revision <= context.revision) return false;
        pane.destroy();
        context = { ...context, ...next };
        pane = render(host, context, true);
        return true;
      },
      destroy() { pane?.destroy(); pane = null; }
    };
  }

  function render(host, context, changed) {
    const doc = host.ownerDocument;
    const { registry, documentId, revision } = context;
    const access = { ...context, context: "document", capabilities: context.capabilities || {} };
    const lifetime = new AbortController();
    const { signal } = lifetime;
    const csrf = () => typeof context.csrf === "function" ? context.csrf() : context.csrf;
    let ready, state, limits, drives, dialog, opener;
    const panel = add(host, "section", "", "access-setup");
    panel.setAttribute("aria-label", "Access gate setup");
    if (!host.closest("[data-workspace]")) {
      panel.dataset.workspace = "";
      panel.dataset.theme = doc.body.dataset.theme || "dark";
      panel.dataset.density = doc.body.dataset.density || "";
    }
    const lifecycle = {
      get ready() { return ready; },
      destroy() {
        lifetime.abort();
        dismiss();
        scrub(panel);
        panel.remove();
      }
    };

    function add(parent, tag, text = "", style = "") {
      const node = doc.createElement(tag);
      node.className = style;
      node.textContent = text;
      parent.append(node);
      return node;
    }

    function scrub(parent) {
      for (const field of parent.querySelectorAll('input[type="password"]')) field.value = "";
    }

    function row(parent) { return add(parent, "div", "", "setup-row"); }

    function button(parent, label, action) {
      const control = add(parent, "button", label);
      control.type = "button";
      control.onclick = () => { if (!signal.aborted && !control.matches(":disabled")) action(); };
      return control;
    }

    function input(parent, title, type = "password") {
      const label = add(parent, "label", title);
      const field = add(label, "input");
      field.type = type;
      field.autocomplete = "off";
      field.spellcheck = false;
      return field;
    }

    function section(parent, title, danger = false) {
      const box = add(parent, "section");
      add(box, "h3", title, danger ? "ws-danger" : "");
      return add(box, "div", "", "setup-body");
    }

    function blocked(name) {
      return registry.reason(id(name), access);
    }

    function resolve(name, request = {}) {
      const command = registry.resolve({ id: id(name), documentId, revision, request,
        registryRevision: registry.revision }, access);
      if (command.handler !== id(name) || command.page !== "access" ||
          (changes[name] && (command.confirmation !== "required" || !command.dangerClass.includes("ADMIN"))))
        throw Error("Command unavailable");
      return command;
    }

    function command(parent, name, action) {
      const item = registry.commands.find(c => c.id === id(name));
      const reason = blocked(name) || (name === "make" && blocked("confirm"));
      if (reason) return add(parent, "span", reason, "ws-warning");
      const control = button(parent, item.menuPath.at(-1), action);
      if (item.dangerClass.includes("ERASES")) control.className = "ws-danger";
      return control;
    }

    const unavailable = context.role !== "operator" ? "Gate setup requires operator access." :
      context.first_run_due ? "Complete the authorized use notice before setup." :
      context.document?.readOnly || context.readOnly ? "Open Access in an editable document." :
      context.connected === false ? "Reconnect to review gate setup." : blocked("status");
    if (unavailable) {
      add(panel, "p", unavailable, "ws-warning").role = "alert";
      return lifecycle;
    }

    const bar = row(panel);
    add(bar, "h2", "Access gate setup");
    const reload = command(bar, "status", () => { ready = load(); });
    command(bar, "close", () => {
      resolve("close");
      lifecycle.destroy();
      if (context.close) context.close();
      else doc.defaultView.location.assign("/work/settings/access");
    });
    add(panel, "p", "Owner use only. Protect the next launch with an admin password, a physical USB key or both. The app stores salted password hashes and encrypts the vault.", "ws-secondary");
    const summary = add(panel, "div", "", "setup-summary");
    const status = add(panel, "p");
    status.role = "status";
    const fields = add(panel, "fieldset");
    fields.hidden = true;
    const grid = add(fields, "div", "", "setup-grid");
    const signIn = section(grid, "Launch policy");
    const choices = row(signIn);
    const policy = add(add(choices, "label", "Policy"), "select");
    policy.setAttribute("aria-label", "Policy");
    for (const [value, label] of Object.entries(policies)) add(policy, "option", label).value = value;
    command(choices, "policy", () => review("policy", { policy: policy.value, without_code: false }));
    const vault = add(signIn, "p", "", "ws-secondary");

    const password = section(grid, "Admin password");
    const first = input(password, "New admin password");
    const second = input(password, "Confirm password");
    command(row(password), "password", () => {
      if (!first.value || first.value !== second.value) {
        report("Passwords are empty or do not match. Enter both again.", "ws-danger");
        scrub(fields);
        return first.focus();
      }
      review("password", {});
    });

    const usb = section(grid, "Physical USB key");
    const picker = row(usb);
    const drive = add(add(picker, "label", "Drive"), "select");
    drive.setAttribute("aria-label", "Drive");
    const refresh = command(picker, "drives", () => { ready = listDrives(); });
    const driveNote = add(usb, "p", "", "ws-secondary");
    const create = command(row(usb), "key", () => review("key", { drive: drive.value }));
    drive.onchange = () => {
      create.disabled = !drive.value;
      driveNote.textContent = drives.fixed.includes(drive.value) ? drives.fixed_note :
        "Keep the USB drive safe. Anyone with a copy of its key file holds the key.";
    };

    const recovery = section(grid, "Recovery code");
    add(recovery, "p", "If you forget the password or lose the key, enter the recovery code at the password prompt. It replaces both.", "ws-secondary");
    const proof = add(recovery, "p");
    const actions = row(recovery);
    command(actions, "make", () => review("make", {}));
    command(actions, "remove", () => state.has_recovery ?
      review("remove", { without_code: false, gate_only: false }) : report("The gate has no recovery code."));

    const wipe = section(fields, "Duress self-wipe (advanced, destructive)", true);
    const wipeRow = row(wipe);
    const limit = input(wipeRow, "Attempt limit", "text");
    limit.inputMode = "numeric";
    limit.maxLength = 3;
    const range = add(wipeRow, "span", "", "ws-secondary");
    command(wipeRow, "duress", () => {
      if (!validThreshold(limit.value, limits)) {
        report("Invalid attempt limit. " + range.textContent + " Nothing changed.", "ws-danger");
        return limit.focus();
      }
      review("duress", { threshold: Number(limit.value) });
    });
    add(wipe, "p", "Destroy this app’s keys after consecutive wrong passwords, recovery codes or keys from another gate. A missing key does not count. Cooldown still applies. Other files stay intact. This is irreversible. Overwriting an SSD cannot guarantee forensic erasure.", "ws-secondary");
    command(row(fields), "clear", () => review("clear", {}));

    function report(words, tone = "ws-secondary") {
      status.className = tone;
      status.textContent = words;
    }

    function stale(words) {
      scrub(fields);
      fields.hidden = true;
      summary.replaceChildren();
      report(words + " Reload the gate before trying again.", "ws-warning");
      reload.focus();
    }

    function paint(s) {
      state = s;
      summary.replaceChildren();
      const set = flag => flag ? "Set" : "Not set";
      for (const [title, value] of [["Gate", s.state === "configured" ? "Configured" : "Not set up"],
        ["Policy", policies[s.policy]], ["Password", set(s.has_password)],
        ["USB key", s.has_key ? s.key_id || "Set" : "Not set"],
        ["Recovery", s.recovery_unconfirmed ? (s.recovery_confirmed ? "Set · new code pending" : "Unconfirmed") : set(s.has_recovery)],
        ["Self-wipe", s.duress_threshold ? "After " + s.duress_threshold + " failures" : "Off"]]) {
        const fact = add(summary, "div");
        add(fact, "span", title, "ws-secondary");
        add(fact, "strong", value);
      }
      policy.value = s.policy;
      limit.value = s.duress_threshold;
      range.textContent = "Use 0 for off or " + limits.floor + " to " + limits.limit + " to enable.";
      const factors = s.vault_factors?.map(f => f === "both" ? "password and key together" : f).join(", ");
      vault.textContent = s.vault === "absent" ? "No encrypted vault yet." :
        s.vault === "corrupt" ? "Encrypted vault unreadable." :
        s.vault_kept_open ? "The app opens the vault automatically. Only file permissions protect it." :
        "Encrypted vault · " + (factors || "Unknown factors");
      proof.textContent = !s.has_recovery ? "No recovery code set." :
        s.recovery_proven === true ? "Recovery code verified for this vault." :
        s.recovery_proven === false ? "Recovery code did not open this vault." : "Vault recovery unverified.";
      proof.className = !s.has_recovery ? "ws-secondary" : s.recovery_proven ? "ws-valid" : "ws-warning";
      const warn = words => add(summary, "p", words, "ws-warning");
      if (s.vault_both === "waiting" || s.vault_both === "failed" || s.vault_opens_alone?.length)
        warn("A single factor still opens the vault beyond the launch policy. Check recovery before changing policy.");
      if (s.change_pending) warn("An earlier change is unfinished. Check the gate at the next unlock.");
      if (s.locked) warn("Cooldown active. Wait " + s.remaining_secs + " seconds and reload.");
      fields.hidden = false;
      fields.disabled = s.locked;
    }

    async function get(url) {
      const response = await context.fetch(url, { method: "GET", signal, credentials: "same-origin",
        mode: "same-origin", cache: "no-store", redirect: "error" });
      if (!response.ok) throw Error([401, 403].includes(response.status) ? "denied" : "unavailable");
      return response.json();
    }

    async function readDrives() {
      resolve("drives");
      const result = await get("/api/gate/drives");
      if (![result.drives, result.fixed].every(list => Array.isArray(list) &&
          list.every(value => typeof value === "string" && value)) ||
          (result.fixed.length && (!result.fixed_mark || !result.fixed_note))) throw Error();
      return result;
    }

    async function listDrives() {
      reload.disabled = fields.disabled = true;
      drive.replaceChildren();
      create.disabled = drive.disabled = refresh.disabled = true;
      driveNote.textContent = "Checking drives…";
      try {
        const result = await readDrives();
        if (signal.aborted) return;
        drives = result;
        add(drive, "option", drives.drives.length ? "Select a drive" : "No eligible drives").value = "";
        for (const path of drives.drives) {
          const mark = drives.fixed.includes(path) ? " (" + drives.fixed_mark + ")" : "";
          add(drive, "option", path + mark).value = path;
        }
        drive.disabled = !drives.drives.length;
        driveNote.textContent = drive.disabled ? "Insert an external drive and press Refresh." :
          "Select a drive to write a key file.";
      } catch (error) {
        if (signal.aborted) return;
        if (error.message === "denied") return stale("Drive access denied. Check local sign-in.");
        driveNote.textContent = blocked("drives") || "Drives unavailable. Press Refresh to try again.";
      } finally {
        refresh.disabled = false;
        fields.disabled = state.locked;
        reload.disabled = false;
      }
    }

    async function load() {
      reload.disabled = true;
      fields.hidden = true;
      scrub(fields);
      summary.replaceChildren();
      report("Loading access gate…");
      try {
        resolve("status");
        const [s, info] = await Promise.all([get("/api/gate-status"), get("/api/gate/duress")]);
        if (signal.aborted) return;
        if (s?.state === "corrupt" || s?.state === "wiped")
          return report(s.state === "corrupt" ? "Gate settings unreadable. Use native gate recovery." :
            "This copy was wiped. Use native recovery before setup.", "ws-danger");
        if (!validState(s) || !Number.isSafeInteger(info.floor) || info.floor < 1 ||
            !Number.isSafeInteger(info.limit) || info.limit < info.floor || info.threshold !== s.duress_threshold ||
            !validThreshold(String(info.threshold), info) || ![info.destroys, info.keeps].every(list =>
              Array.isArray(list) && list.length && list.every(item => typeof item === "string" && item))) throw Error();
        limits = info;
        paint(s);
        report(changed ? "Document changed. Review the latest settings and enter credentials again." :
          "Changes require fresh proof when the gate is set.");
        changed = false;
        await listDrives();
      } catch (error) {
        if (!signal.aborted) stale(error.message === "denied" ?
          "Access denied. Sign in locally." : "Gate status unavailable or inconsistent.");
      } finally {
        reload.disabled = false;
      }
    }

    function dismiss() {
      if (!dialog) return;
      scrub(dialog);
      dialog.close();
      dialog.replaceChildren();
      dialog.remove();
      dialog = null;
      opener?.focus();
    }

    function cancel() {
      if (dialog) {
        report(dialog.querySelector("code") ?
          "Not confirmed. The new code and any earlier confirmed code work until confirmation, use or replacement." :
          "Cancelled. Nothing was submitted.");
        dismiss();
      }
      scrub(fields);
    }
    doc.addEventListener("cancelConfirmation", cancel, { signal });
    fields.addEventListener("input", () => { if (dialog) cancel(); });
    doc.defaultView.addEventListener("pagehide", lifecycle.destroy, { signal });

    function review(name, request, code, warning) {
      const item = resolve(name, request);
      const token = csrf();
      if (!token) return stale("Session unavailable. Sign in again.");
      const password = name === "password" ? first.value : null;
      scrub(fields);
      dialog = add(panel, "dialog");
      const title = name === "confirm" ? "Recovery code" : name === "remove" ?
        (request.gate_only ? "Remove it from the gate anyway" : "Remove the recovery code") :
        name === "duress" ? "Duress self-wipe" : name === "clear" ? "Remove the access gate" : item.label;
      dialog.setAttribute("aria-label", title);
      dialog.oncancel = event => { event.preventDefault(); cancel(); };
      const head = row(dialog);
      add(head, "h2", title);
      const stop = button(head, "STOP ALL", () => {
        cancel();
        if (context.stopAll) context.stopAll();
        else doc.getElementById("stop-all")?.click();
      });
      stop.className = "emergency";
      stop.setAttribute("aria-keyshortcuts", "Control+Shift+F12");
      const body = add(dialog, "div", "", "setup-body");
      const line = (words, style) => add(body, "p", words, style);
      line("This computer · Revision " + revision + " · " + item.dangerClass.join(" + "),
        item.dangerClass.includes("ERASES") ? "ws-danger" : "ws-warning");
      let again, current;
      switch (name) {
        case "policy":
          line("Change the launch policy from “" + policies[state.policy] + "” to “" +
            policies[request.policy] + "”. This can change which factors open the vault.");
          break;
        case "password":
          line("Set the new admin password for the next launch and update the encrypted vault.");
          break;
        case "key":
          line("Write a physical key file to " + request.drive + ". Anyone with the file holds the key. Keep it safe.");
          if (drives.fixed.includes(request.drive)) line(drives.fixed_note, "ws-warning");
          break;
        case "make":
          line("Make a recovery code that opens the gate in place of both factors. Write it down when shown. A new code replaces any unconfirmed code.");
          break;
        case "confirm":
          line("Write this code down and keep it away from this computer. It appears only once. Confirming retires any previous code.");
          add(body, "code", code);
          break;
        case "remove":
          line("The gate will no longer accept recovery codes. A lost key or forgotten password could leave you locked out.");
          if (request.gate_only) line("The vault is closed. Remove the code from the gate only? It may still open the vault file until the next unlock. Cancel to open the vault first or restore a matching backup.", "ws-danger");
          break;
        case "duress":
          if (!request.threshold) {
            line("Turn off duress self-wipe immediately.");
            break;
          }
          line("After " + request.threshold + " consecutive wrong secrets, the app will permanently destroy the items below. This takes effect immediately and cannot be undone.", "ws-danger");
          for (const [label, items] of [["Destroys", limits.destroys], ["Keeps", limits.keeps]]) {
            add(body, "strong", label);
            const list = add(body, "ul");
            for (const words of items) add(list, "li", words);
          }
          again = input(body, "Repeat attempt limit", "text");
          again.inputMode = "numeric";
          break;
        case "clear":
          line("Remove the password, key, recovery code and duress threshold. The app will start without asking. It keeps any encrypted vault and opens it automatically. Only this account’s file permissions will protect it.", "ws-danger");
          break;
      }
      if (warning) line(warning, "ws-danger");
      if (request.without_code) line("Continue without a verified recovery code? Losing a required factor can permanently lock you out of the vault. Cancel to make and verify a recovery code first.", "ws-danger");
      if (state.state === "configured" && name !== "confirm") {
        current = input(body, "Current admin password");
        line("You can also enter a recovery code. Insert the key if required. Leave this blank only if the key is sufficient. A wrong answer counts toward cooldown.", "ws-secondary");
      }
      const error = line("", "ws-danger");
      error.role = "alert";
      const foot = row(dialog);
      const back = button(foot, name === "confirm" ? "Not yet" : "Cancel", cancel);
      back.autofocus = true;
      const accept = request.gate_only ? "Remove from gate only" : request.without_code ?
        "Continue without a recovery code" : name === "duress" ? (request.threshold ? "Enable self-wipe" : "Turn off self-wipe") :
        name === "remove" ? "Remove recovery code" : item.label;
      const active = dialog;
      const submit = button(foot, accept + " · " + item.dangerClass.join(" + "), () => {
        if (active !== dialog) return;
        if (again && again.value !== String(request.threshold)) {
          error.textContent = "The limits must match. Type the same number again.";
          return again.focus();
        }
        const body = {};
        if (current) body.current = current.value;
        if (password) body.new = password;
        if (code) body.code = code;
        if (again) body.again = again.value;
        for (const [key, value] of Object.entries(request)) {
          if (value !== false) body[key] = value === true ? "yes" : String(value);
        }
        dismiss();
        ready = send(name, request, body, token);
      });
      if (item.dangerClass.includes("ERASES")) submit.className = "ws-danger";
      if (name !== "confirm" && !request.without_code && !request.gate_only) opener = doc.activeElement;
      dialog.showModal();
      back.focus();
    }

    async function send(name, request, body, token) {
      const confirmation = WorkspaceRoutes.confirmationSignal(doc);
      fields.disabled = reload.disabled = true;
      report("Checking the gate before applying this change…");
      let submitted = false;
      try {
        resolve("status");
        const fresh = await get("/api/gate-status");
        if (signal.aborted) return;
        if (!validState(fresh) || snapshot(fresh) !== snapshot(state)) return stale("Gate settings changed.");
        if (name === "key") {
          const found = await readDrives();
          if (!found.drives.includes(request.drive) ||
              found.fixed.includes(request.drive) !== drives.fixed.includes(request.drive))
            return stale("The selected drive changed.");
        }
        if (signal.aborted) return;
        if (confirmation.aborted) return report("Cancelled before submission.");
        if (csrf() !== token) return stale("Session changed. Sign in again.");
        resolve(name, request);
        const init = { method: "POST", credentials: "same-origin", mode: "same-origin",
          redirect: "error", cache: "no-store", signal, body: JSON.stringify(body),
          headers: { "Content-Type": "application/json", "X-CSRF-Token": token } };
        submitted = true;
        report("Applying change…");
        const response = await context.fetch("/api/gate/" + changes[name][0], init);
        if (signal.aborted) return;
        if (response.status === 401) return stale("Session expired. Sign in again.");
        const result = await response.json();
        if (signal.aborted) return;
        if (csrf() !== token) return stale("Change status unknown.");
        if (!response.ok) {
          const { error } = result;
          if (confirmation.aborted && response.status === 409 &&
              ["needs_answer", "needs_open_vault"].includes(error)) return report("Cancelled. No change made.");
          const warning = typeof result.message === "string" &&
            ![body.current, body.new, body.code].some(value => value && result.message.includes(value))
            ? result.message : "";
          if (response.status === 409 && error === "needs_answer" &&
              ["policy", "remove"].includes(name) && !request.without_code) {
            return review(name, { ...request, without_code: true }, null, warning);
          }
          if (response.status === 409 && error === "needs_open_vault" && name === "remove" && !request.gate_only) {
            return review(name, { ...request, gate_only: true });
          }
          if (error === "not_proved") return stale(changes[name][1] + " Credentials rejected. Check the current password, key or recovery code and any cooldown.");
          if (response.status === 403) return stale("Access denied. Check local sign-in.");
          if (error === "unfinished") return stale((name === "remove" ?
            "Recovery code removal unfinished. The code may still open the vault." :
            "Change unfinished. Gate and vault may differ.") + " Unlock with the accepted factors to check.");
          if (error === "not_written" && name === "key")
            return report("Physical key not created. The drive could not be written. Refresh drives and check permissions.", "ws-danger");
          if (error === "refused" && warning) return stale(changes[name][1] + " " + warning);
          if (["invalid", "refused", "corrupt"].includes(error))
            return stale(changes[name][1] + " Check the factors, vault and recovery status.");
          throw Error();
        }
        const words = outcome(name, result, request);
        if (!words) throw Error();
        paint(result.state);
        if (name === "make" && confirmation.aborted) {
          return report("A new recovery code exists but is not confirmed. Select Make a recovery code to replace it.", "ws-warning");
        }
        report(words, result.gate_only || name === "make" ? "ws-warning" : "ws-valid");
        if (name === "make") review("confirm", {}, result.code);
      } catch {
        if (!signal.aborted) stale(submitted ? "Change status unknown." : "Could not verify the gate. Nothing was submitted.");
      } finally {
        if (!signal.aborted) {
          reload.disabled = false;
          fields.disabled = state.locked;
          if (!dialog) (fields.hidden || fields.disabled ? reload : opener)?.focus();
        }
      }
    }

    ready = load();
    return lifecycle;
  }

  const api = Object.freeze({ version: 1, mount, catalog, validThreshold, outcome });
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCAccessSetup = api;
})(globalThis);
