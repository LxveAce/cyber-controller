/* /api/gate-status exposes the same state as the command line through
 * access_gate.gate_state(). It contains no secrets.
 *
 * An unreadable response tells us nothing about whether a gate exists.
 * Offer no changes until the state is known.
 *
 * Changes under /api/gate/ require a request from this computer.
 * An existing gate checks the password, key or recovery code again.
 * Send the entered value once and never save it.
 *
 * The page shows a new recovery code only once. Closing the box
 * must also discard the code so a later render cannot reveal it
 * again.
 */
(function (root, factory) {
  "use strict";
  if (typeof module === "object" && module.exports) { module.exports = factory(); return; }
  root.CCGateCard = factory();
  const doc = root.document;
  if (!doc) return;
  function init() {
    const mountPoint = doc.getElementById("gate-card-root");
    if (!mountPoint) return;
    root.CCGate = root.CCGateCard.mount(doc, mountPoint, {
      fetch: (path, options) => root.fetch(path, options),
      csrf: root.CSRF_TOKEN || "",
      copy: text => root.navigator.clipboard.writeText(text),
    });
  }
  if (doc.readyState === "loading") doc.addEventListener("DOMContentLoaded", init);
  else init();
})(typeof globalThis !== "undefined" ? globalThis : this, function () {
  "use strict";

  const UNREADABLE = "The access gate's state could not be read.";
  const CORRUPT = "The access gate's settings cannot be read. Cyber Controller will not start " +
    "again until they are recovered: run it with --recover-gate.";
  const ELSEWHERE = "The access gate is changed only at this computer: in the app's own window, " +
    "or in a browser on it while the app is open to this computer alone.";
  const NO_ANSWER = "The app did not answer. Nothing is known to have changed.";
  const REMOVE_WARNING = "The app will then start without asking. The encrypted vault is kept and " +
    "the app opens it by itself, so nothing but the file permissions protects its data.";
  const CODE_ADVICE = "Write it down and keep it away from this computer. It is shown this once " +
    "and is stored nowhere. Typed where the password is asked for, it opens the app in place of " +
    "the password and the key.";
  const POLICIES = [
    ["both", "the password and the key together"], ["either", "the password or the key"],
    ["password", "the password alone"], ["key", "the key alone"]];
  const ALONE_WORDS = "Or make the new password the one thing the app asks for: the policy becomes 'password', and the encrypted vault then opens with that password alone, or with the recovery code. The key no longer opens it.";
  const BOTH_MEANS = "With both, the admin password and the key together open the app and the encrypted " +
    "vault. A recovery code, if one is set, is the one other way in.";
  const COPY_NOTE = "A copy of its files made before then opens that way too, and nothing can make that " +
    "copy secret again.";
  const WIPE_CAVEAT = "A wipe cannot be undone. With the keys gone nobody can read what they " +
    "protected, you included. Only a wrong password, a wrong recovery code or another gate's key " +
    "counts toward it. A stick that is not in does not. On a solid-state drive, laboratory tools " +
    "may still recover what was overwritten.";

  // Only server text belongs in a message.
  const message = value => (typeof value === "string" ? value : "");

  /* The wipe warning needs both lists, including what survives. */
  function readDuress(data) {
    const words = list => Array.isArray(list) && list.length > 0 && list.every(item => typeof item === "string" && item);
    if (!data || typeof data !== "object") return null;
    const whole = value => Number.isInteger(value) && value >= 0;
    if (!whole(data.threshold) || !whole(data.floor) || !whole(data.limit)) return null;
    if (!words(data.destroys) || !words(data.keeps)) return null;
    return { threshold: data.threshold, floor: data.floor, limit: data.limit,
      destroys: data.destroys.slice(), keeps: data.keeps.slice() };
  }

  /* Turning the wipe on requires a matching second entry. Zero turns it off. */
  function duressRefusal(duress, typed, again) {
    if (!/^[0-9]{1,3}$/.test(typed) || (Number(typed) !== 0 && (Number(typed) < duress.floor || Number(typed) > duress.limit))) {
      return "Type a whole number: 0 for off, or " + duress.floor + " to " + duress.limit + ".";
    }
    if (Number(typed) !== 0 && again !== typed) return "Type the number a second time to turn the wipe on.";
    return "";
  }

  function asked(state) {
    const password = "the admin password";
    const key = "the USB key" + (typeof state.key_id === "string" && state.key_id ? " " + state.key_id : "");
    if (state.policy === "password") return password;
    if (state.policy === "key") return key;
    const have = [];
    if (state.has_password) have.push(password);
    if (state.has_key) have.push(key);
    return have.join(state.policy === "either" ? " or " : " and ");
  }

  /* The vault can still accept a single factor after the gate policy changes. */
  function opensAlone(state) {
    const factors = Array.isArray(state.vault_factors) ? state.vault_factors : [];
    return ["password", "key"].filter(name => factors.includes(name)).map(name => "the " + name + " alone").join(" or ");
  }

  /* Requiring both factors at the gate can precede the vault change. */
  function bothNotes(state) {
    const factors = Array.isArray(state.vault_factors) ? state.vault_factors : [];
    if (state.vault_both === "done") {
      return ["The password and the key together open the encrypted vault." + (factors.includes("recovery") ?
        " The recovery code is the one other way in." :
        " There is no recovery code: if either one is lost, everything in the vault is lost for good.")];
    }
    if (state.vault_both === "failed") {
      return ["The last change-over of the encrypted vault to need both did not finish. It still opens with " +
        opensAlone(state) + ", and it is tried again at the next unlock with the password and the key.", COPY_NOTE];
    }
    const kept = Array.isArray(state.vault_opens_alone) ? state.vault_opens_alone : [];
    if (state.vault_both == null && kept.length === 1 && (state.policy === "password" || state.policy === "key")) {
      return ["The encrypted vault still opens with the " + kept[0] + " alone too, though a start asks only for the " +
        state.policy + ". Apply the policy again to take that away: after a recovery code is confirmed, or with " +
        "your yes to going on without one."];
    }
    if (state.vault_both !== "waiting") return [];
    return ["The encrypted vault still opens with " + opensAlone(state) + ", until it is changed over to need both.",
      COPY_NOTE, state.both_needs_answer === true ?
        "Apply the password and the key together to change it over, after a recovery code is confirmed." :
        "It is changed over at the next unlock with the password and the key."];
  }

  /* A confirmed code opens the gate. Claim it can recover this vault
   * only after the app has seen it open the vault. Leave the claim
   * out if the server gave no evidence either way. */
  function proof(state, which) {
    if (typeof state.recovery_proven !== "boolean") return "";
    return which + (state.recovery_proven ? " was seen to open this vault." :
      " has not been seen to open this vault yet: that is checked when it is next used at the gate.");
  }

  /* A policy remains unfinished while the vault still accepts
   * a way in that the gate no longer offers. */
  function unfinished(state) {
    if (state.vault_both === "waiting" || state.vault_both === "failed") return "both";
    const kept = Array.isArray(state.vault_opens_alone) ? state.vault_opens_alone : [];
    return state.vault_both == null && kept.length === 1 && ["password", "key"].includes(state.policy) ?
      state.policy : null;
  }

  function summary(state) {
    if (!state || typeof state !== "object") return UNREADABLE;
    if (state.state === "corrupt") return CORRUPT;
    if (state.state === "wiped") {
      const after = Number.isInteger(state.wiped_after) ? " after " + state.wiped_after + " failed unlocks" : "";
      const left = Number.isInteger(state.left_after_wipe) && state.left_after_wipe > 0 ? state.left_after_wipe : 0;
      return left ?
        "This copy began to destroy its keys" + after + " and did not finish: " + left + " protected file" +
          (left === 1 ? " is" : "s are") + " still there. It will not start again until it is started fresh " +
          "with --reset-after-wipe, or a gate is put back with --recover-gate." :
        "This copy destroyed its keys" + after + ". Nothing that was protected can be recovered. It will " +
          "not start again until it is started fresh with --reset-after-wipe.";
    }
    const notes = [];
    if (state.state === "unconfigured") {
      notes.push("No access gate is set. Cyber Controller starts without asking.");
      if (state.vault_kept_open === true) {
        notes.push("The encrypted vault is kept and the app opens it by itself, so nothing but the file " +
          "permissions protects its data. Set a password or make a key to protect it again.");
      } else if (state.vault !== "absent") {
        notes.push("An encrypted vault is on disk with no gate in front of it, so the next start will be refused.");
      }
      return notes.join(" ");
    }
    if (state.state !== "configured" || !asked(state)) return UNREADABLE;
    notes.push("On. A start asks for " + asked(state) + ".");
    if (state.unlocked_with_recovery === true) {
      notes.push("This session was unlocked with the recovery code. Set a new password or make a new key now.");
    }
    if (state.has_recovery === true) {
      notes.push(state.recovery_unconfirmed !== true ? "A recovery code is set." :
        state.recovery_confirmed === true ?
          "A recovery code is set, and a new one waits to be confirmed. Both work until then." :
          "A recovery code was made and waits to be confirmed. It works already.");
      const seen = state.recovery_unconfirmed !== true ? proof(state, "It") :
        state.recovery_confirmed === true ? proof(state, "The one that is set") : "";
      if (seen) notes.push(seen);
    }
    notes.push(...bothNotes(state));
    if (state.locked) {
      const seconds = Number.isInteger(state.remaining_secs) && state.remaining_secs > 0 ? state.remaining_secs : null;
      notes.push("Locked" + (seconds ? " for " + seconds + " more seconds" : "") + " after failed attempts.");
    }
    if (state.vault === "corrupt") notes.push("The encrypted vault cannot be read.");
    if (state.vault === "absent") notes.push("There is no encrypted vault yet. One is made at the next unlock.");
    if (state.change_pending) notes.push("A change was cut short. It is finished or dropped at the next unlock.");
    if (Number.isInteger(state.duress_threshold) && state.duress_threshold > 0) {
      notes.push("Duress wipe after " + state.duress_threshold + " wrong secrets in a row.");
    }
    return notes.join(" ");
  }

  /* Unreadable state allows no edits. Corrupt settings or a vault
   * without a gate require --recover-gate. */
  function offers(state) {
    const none = { any: false, current: null, password: null, key: null, alone: false, policy: false,
      code: null, dropCode: false, removeCode: false, removeGate: false, duress: false };
    if (!state || typeof state !== "object") return none;
    const set = state.state === "configured" && !!asked(state);
    const stranded = state.vault !== "absent" && state.vault_kept_open !== true;
    if (!set && !(state.state === "unconfigured" && !stranded)) return none;
    if (!set) return { ...none, any: true, password: "Set a password", key: "Make a key" };
    const ways = [];
    if (state.has_password === true) ways.push("Current admin password");
    if (state.has_recovery === true) ways.push(ways.length ? "or the recovery code" : "Recovery code");
    return {
      any: true,
      current: { label: ways.join(", ") || null,
        note: state.has_key === true ? (ways.length ? "With the key in its drive this can stay empty." :
          "Put the key in its drive before a change.") : "" },
      password: state.has_password === true ? "Change the password" : "Set a password",
      key: state.has_key === true ? "Make a new key" : "Make a key",
      // After an unlock by the code, with the key lost: a password that alone opens the app.
      alone: state.unlocked_with_recovery === true && state.has_password === true && state.has_key === true,
      policy: state.has_password === true && state.has_key === true,
      code: state.has_recovery === true ? "Make a new recovery code" : "Make a recovery code",
      dropCode: state.recovery_unconfirmed === true,
      removeCode: state.has_recovery === true,
      removeGate: true,
      duress: true,
    };
  }

  /* How a recovery code ends, the way a code is read: no spaces or dashes, upper case, and
     O, I and L as 0, 1 and 1. */
  function endsAs(code, typed) {
    const read = value => String(value).toUpperCase().replace(/[\s-]/g, "").replace(/O/g, "0").replace(/[IL]/g, "1");
    return read(typed) !== "" && read(typed) === read(code).slice(-4);
  }

  function mount(doc, root, deps) {
    const el = (tag, className, content) => {
      const node = doc.createElement(tag);
      if (className) node.className = className;
      if (content !== undefined) node.textContent = content;
      return node;
    };
    const button = (label, className) => {
      const made = el("button", className || "btn sm", label);
      made.type = "button";
      return made;
    };
    const field = (labelText, id, type) => {
      const label = el("label", "dim", labelText);
      label.htmlFor = id;
      const input = el("input", "field mono");
      input.id = id;
      input.type = type;
      input.autocomplete = type === "password" ? "new-password" : "off";
      input.spellcheck = false;
      return { label, input };
    };
    const row = (...nodes) => {
      const made = el("div", "row gate-row");
      nodes.forEach(node => made.appendChild(node));
      return made;
    };

    let state = null, read = false, elsewhere = false, busy = false;
    let shownCode = null;       // discard the code when its box closes
    let duress = null;          // null means the wipe settings are unknown
    let removing = false;       // removal still requires confirmation
    let asking = null;          // pending confirmation for {path, body, done, message}
    let wanted = null;          // keep the requested policy while a recovery code is made

    const words = el("div", "kv gate-summary");
    words.setAttribute("role", "status");
    const elsewhereNote = el("div", "footnote", ELSEWHERE);
    const forms = el("div", "gate-forms");

    // Changing an existing gate requires fresh credentials.
    const current = field("Current admin password", "gate-current", "password");
    current.input.autocomplete = "current-password";
    const currentNote = el("div", "footnote");
    const currentBox = el("div", "gate-current");
    currentBox.appendChild(current.label);
    currentBox.appendChild(current.input);
    currentBox.appendChild(currentNote);

    const newPassword = field("New admin password", "gate-new-password", "password");
    const again = field("The same again", "gate-new-password-again", "password");
    const setPassword = button("Set a password", "btn sm acc");
    const passwordBox = el("div", "gate-part");
    passwordBox.appendChild(row(newPassword.label, newPassword.input, again.label, again.input, setPassword));
    const setAlone = button("Set it as the only thing asked");
    const aloneNote = el("div", "footnote", ALONE_WORDS);
    passwordBox.appendChild(row(setAlone));
    passwordBox.appendChild(aloneNote);

    const driveLabel = el("label", "dim", "Drive for the key");
    driveLabel.htmlFor = "gate-drive";
    const drive = el("select", "field mono");
    drive.id = "gate-drive";
    const lookAgain = button("Look again");
    const makeKey = button("Make a key", "btn sm acc");
    const keyNote = el("div", "footnote",
      "Writes a key file to the drive. Whoever has that file, or a copy of it, has the key.");
    const fixedNote = el("div", "footnote gate-fixed-note");
    fixedNote.hidden = true;
    const keyBox = el("div", "gate-part");
    keyBox.appendChild(row(driveLabel, drive, lookAgain, makeKey));
    keyBox.appendChild(keyNote);
    keyBox.appendChild(fixedNote);

    const policyLabel = el("label", "dim", "A start asks for");
    policyLabel.htmlFor = "gate-policy";
    const policy = el("select", "field");
    policy.id = "gate-policy";
    POLICIES.forEach(([value, label]) => {
      const option = el("option", "", label);
      option.value = value;
      policy.appendChild(option);
    });
    const applyPolicy = button("Apply");
    const policyBox = el("div", "gate-part");
    policyBox.appendChild(row(policyLabel, policy, applyPolicy));
    policyBox.appendChild(el("div", "footnote", BOTH_MEANS));

    // Show the server's warning and require confirmation before dropping a retained
    // factor without proven recovery, or removing the recovery code when the vault
    // requires both factors. If the locked vault can't settle removal, ask whether
    // to remove the code from the gate alone. Never offer to override a refusal
    // to require both factors without proven recovery. Discard typed credentials
    // while waiting. Once the new code has opened the vault, offer the pending
    // policy again and wait for an explicit choice before applying it.
    const answerText = el("div", "kv");
    const goOn = button("Yes, go on without a recovery code", "btn sm warn");
    const codeFirst = button("Make a recovery code first", "btn sm acc");
    const keepAsIs = button("Keep things as they are");
    const answerBox = el("div", "gate-warning");
    answerBox.setAttribute("role", "group");
    answerBox.setAttribute("aria-label", "Before the change goes on");
    answerBox.appendChild(answerText);
    answerBox.appendChild(el("div", "footnote", "A password asked for above is typed again to go on."));
    answerBox.appendChild(row(goOn, codeFirst, keepAsIs));

    const makeCode = button("Make a recovery code");
    const dropCode = button("Drop the code that waits");
    const removeCode = button("Remove the recovery code");
    const codeNote = el("div", "footnote", "For the day the password is forgotten or the key is lost.");
    const codeBox = el("div", "gate-part");
    codeBox.appendChild(row(makeCode, dropCode, removeCode));
    codeBox.appendChild(codeNote);

    // Closing this box must discard the only displayed copy of the code.
    const shown = el("div", "gate-code");
    shown.setAttribute("role", "group");
    shown.setAttribute("aria-label", "Recovery code");
    const codeText = el("div", "mono gate-code-text");
    const copy = button("Copy");
    const copyNote = el("span", "footnote");
    copyNote.setAttribute("role", "status");
    const ending = field("Type its last four characters to confirm that you have it", "gate-code-ending", "text");
    const confirmCode = button("Confirm", "btn sm acc");
    const notNow = button("Not now");
    shown.appendChild(codeText);
    shown.appendChild(row(copy, copyNote));
    shown.appendChild(el("div", "footnote", CODE_ADVICE));
    shown.appendChild(row(ending.label, ending.input, confirmCode, notNow));

    const removeGate = button("Remove the access gate…");
    const warning = el("div", "gate-warning");
    warning.setAttribute("role", "group");
    warning.setAttribute("aria-label", "Remove the access gate");
    const reallyRemove = button("Remove the gate", "btn sm warn");
    const keepGate = button("Keep the gate");
    warning.appendChild(el("div", "kv", REMOVE_WARNING));
    warning.appendChild(row(reallyRemove, keepGate));
    const removeBox = el("div", "gate-part");
    removeBox.appendChild(row(removeGate));
    removeBox.appendChild(warning);

    // Use the server's lists of what the wipe destroys and preserves.
    // Enabling it requires the same threshold twice.
    const duressNow = el("div", "kv gate-duress-now");
    const duressLabel = el("label", "dim", "Wrong secrets in a row before the app destroys its keys");
    duressLabel.htmlFor = "gate-duress";
    const duressAgainLabel = el("label", "dim", "The same number again, to turn it on");
    duressAgainLabel.htmlFor = "gate-duress-again";
    const number = id => {
      const input = el("input", "field mono");
      input.id = id;
      input.type = "text";
      input.inputMode = "numeric";
      input.maxLength = 3;
      input.autocomplete = "off";
      return input;
    };
    const duressNumber = number("gate-duress"), duressAgain = number("gate-duress-again");
    const setDuress = button("Set the wipe", "btn sm warn");
    const destroys = el("ul", "footnote gate-duress-list"), keeps = el("ul", "footnote gate-duress-list");
    destroys.setAttribute("aria-label", "What the wipe destroys");
    keeps.setAttribute("aria-label", "What the wipe leaves");
    const duressBox = el("div", "gate-part gate-duress");
    duressBox.appendChild(duressNow);
    duressBox.appendChild(row(duressLabel, duressNumber, duressAgainLabel, duressAgain, setDuress));
    duressBox.appendChild(el("div", "footnote", "It destroys:"));
    duressBox.appendChild(destroys);
    duressBox.appendChild(el("div", "footnote", "It leaves:"));
    duressBox.appendChild(keeps);
    duressBox.appendChild(el("div", "footnote", WIPE_CAVEAT));
    const listed = (list, words) => {
      list.textContent = "";
      words.forEach(item => list.appendChild(el("li", "", item)));
    };

    const said = el("div", "footnote gate-said");
    said.setAttribute("role", "status");

    [currentBox, passwordBox, keyBox, policyBox, answerBox, codeBox, shown, duressBox, removeBox].forEach(part => forms.appendChild(part));
    root.textContent = "";
    [words, elsewhereNote, forms, said].forEach(part => root.appendChild(part));

    function say(message) { said.textContent = message || ""; }

    function render() {
      const offered = offers(state);
      words.textContent = read ? summary(state) : "Reading the gate's state…";
      elsewhereNote.hidden = !elsewhere;
      forms.hidden = elsewhere || !offered.any;
      currentBox.hidden = !offered.current;
      if (offered.current) {
        current.label.textContent = offered.current.label || "";
        current.label.hidden = current.input.hidden = !offered.current.label;
        currentNote.textContent = offered.current.note;
      }
      setPassword.textContent = offered.password || "";
      setAlone.hidden = aloneNote.hidden = !offered.alone;
      makeKey.textContent = offered.key || "";
      policyBox.hidden = !offered.policy;
      if (offered.policy && typeof state.policy === "string") policy.value = wanted || state.policy;
      codeBox.hidden = !offered.code;
      makeCode.textContent = offered.code || "";
      dropCode.hidden = !offered.dropCode;
      removeCode.hidden = !offered.removeCode;
      shown.hidden = shownCode === null;
      codeText.textContent = shownCode || "";
      removeBox.hidden = !offered.removeGate;
      duressBox.hidden = !offered.duress || duress === null;
      if (duress !== null) {
        duressNow.textContent = duress.threshold > 0 ?
          "Duress wipe: on, after " + duress.threshold + " wrong secrets in a row." : "Duress wipe: off.";
        duressLabel.textContent = "Wrong secrets in a row before the app destroys its keys (0 is off, or " +
          duress.floor + " to " + duress.limit + ")";
        listed(destroys, duress.destroys);
        listed(keeps, duress.keeps);
      }
      warning.hidden = !removing;
      removeGate.hidden = removing;
      answerBox.hidden = asking === null;
      answerText.textContent = asking ? asking.message : "";
      goOn.textContent = asking && asking.gateOnly ? "Remove it from the gate anyway" :
        asking && asking.resume ? "Apply it now" : "Yes, go on without a recovery code";
      codeFirst.hidden = !(asking && asking.offerCode);
      [setPassword, setAlone, makeKey, lookAgain, applyPolicy, makeCode, dropCode, removeCode, confirmCode,
        reallyRemove, removeGate, setDuress, goOn, codeFirst].forEach(control => { control.disabled = busy; });
    }

    async function ask(path, body) {
      const options = body === undefined ? {} : {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRF-Token": deps.csrf },
        body: JSON.stringify(body) };
      let response, data = null;
      try {
        response = await deps.fetch(path, options);
        data = await response.json();
      } catch (_) {
        if (!response) return { ok: false, status: 0, data: null };
      }
      const readable = data !== null && typeof data === "object" && !Array.isArray(data);
      return { ok: response.status === 200 && readable, status: response.status, data: readable ? data : null };
    }

    /* Only a reply from a local-only route (drive list or change) can tell
     * us the request came from elsewhere. Gate and wipe reads work remotely.
     * A missing body, a sign-in page or a rejected page token gives no
     * evidence that the route even checked the caller's location. */
    function placed(answer) {
      if (!answer.data) return;
      elsewhere = answer.data.error === "not_here";
      elsewhereNote.textContent = (elsewhere && message(answer.data.message)) || ELSEWHERE;
    }

    function refused(answer) {
      const body = answer.data || {};
      if (body.error === "not_here") return "";
      if (answer.status === 0) return NO_ANSWER;
      return message(body.message) || "The app refused the change and gave no reason.";
    }

    function loadDrives() {
      return ask("/api/gate/drives").then(answer => {
        const names = list => Array.isArray(list) ? list.filter(name => typeof name === "string") : [];
        const text = value => typeof value === "string" ? value : "";
        const drives = answer.ok ? names(answer.data.drives) : [];
        // A drive that reports as fixed may be an external one, or one that never leaves.
        const fixed = answer.ok ? names(answer.data.fixed).filter(name => drives.includes(name)) : [];
        const mark = answer.ok ? text(answer.data.fixed_mark) : "";
        placed(answer);
        drive.textContent = "";
        drives.forEach(name => {
          const option = el("option", "", fixed.includes(name) && mark ? name + " (" + mark + ")" : name);
          option.value = name;
          drive.appendChild(option);
        });
        if (!drives.length) {
          const option = el("option", "", "no drive that can hold a key is in");
          option.value = "";
          drive.appendChild(option);
        }
        drive.value = drives.length ? drives[0] : "";
        fixedNote.textContent = fixed.length ? text(answer.data.fixed_note) : "";
        fixedNote.hidden = !fixedNote.textContent;
        render();
      });
    }

    function loadDuress() {
      return ask("/api/gate/duress").then(answer => {
        duress = answer.ok ? readDuress(answer.data) : null;
        render();
      });
    }

    function refresh() {
      return ask("/api/gate-status").then(answer => {
        state = answer.ok ? answer.data : null;
        read = true;
        render();
        return loadDrives().then(loadDuress);
      });
    }

    /* Allow one change at a time. Clear secret fields on every reply,
     * including a refusal. */
    function change(path, body, done) {
      if (busy) return Promise.resolve();
      busy = true;
      asking = null;
      say("");
      render();
      return ask(path, body).then(answer => {
        busy = false;
        placed(answer);
        [current.input, newPassword.input, again.input].forEach(input => { input.value = ""; });
        if (answer.ok && answer.data.ok === true) {
          if (answer.data.state && typeof answer.data.state === "object") state = answer.data.state;
          say(done(answer.data) || "");
        } else if (answer.status === 200 && !answer.data) {
          say("The change may have been made. The app's answer could not be read. Checking the access gate again.");
          return refresh();
        } else if (answer.data && ["needs_answer", "needs_open_vault"].includes(answer.data.error) &&
                   typeof answer.data.message === "string") {
          const kept = { ...body };
          delete kept.current;
          asking = { path, body: kept, done, offerCode: path === "/api/gate/policy",
            gateOnly: answer.data.error === "needs_open_vault", message: answer.data.message };
        } else say(refused(answer));
        render();
      });
    }
    const typedCurrent = () => (current.input.value ? { current: current.input.value } : {});
    const hadEarlierCode = () => !!state && state.recovery_confirmed === true;
    /* A pending policy can come from a refused change or from a gate
     * whose vault still admits another factor. */
    const waits = () => (!offers(state).policy ? null :
      wanted && wanted !== state.policy ? wanted : unfinished(state));
    const asksFor = value => (POLICIES.find(([name]) => name === value) || [])[1] || value;
    const policyChanged = () => { wanted = null; return "The policy is changed."; };

    setPassword.addEventListener("click", () => {
      if (!newPassword.input.value) { say("Type the new admin password."); return; }
      if (newPassword.input.value !== again.input.value) { say("The two new passwords are not the same."); return; }
      change("/api/gate/password", { new: newPassword.input.value, ...typedCurrent() },
        () => "The admin password is set. The next start asks for it.");
    });
    setAlone.addEventListener("click", () => {
      if (!newPassword.input.value) { say("Type the new admin password."); return; }
      if (newPassword.input.value !== again.input.value) { say("The two new passwords are not the same."); return; }
      change("/api/gate/password", { new: newPassword.input.value, ...typedCurrent(), alone: "yes" }, () => {
        wanted = null;
        return "The admin password is set, and it is the only thing a start asks for.";
      });
    });
    lookAgain.addEventListener("click", () => { loadDrives(); });
    makeKey.addEventListener("click", () => {
      if (!drive.value) { say("Put the drive for the key in, then press Look again."); return; }
      const where = drive.value;
      change("/api/gate/key", { drive: where, ...typedCurrent() }, data =>
        "Key " + (typeof data.key_id === "string" ? data.key_id + " " : "") + "is on " + where + ". Keep it safe.");
    });
    applyPolicy.addEventListener("click", () => {
      wanted = policy.value;
      change("/api/gate/policy", { policy: wanted, ...typedCurrent() }, policyChanged);
    });
    function makeRecoveryCode() {
      return change("/api/gate/recovery-code", typedCurrent(), data => {
        shownCode = typeof data.code === "string" ? data.code : null;
        ending.input.value = "";
        copyNote.textContent = "";
        if (!shownCode) return "The app made a code and did not send it. Make another.";
        const next = waits();
        return next ? "Confirm the code to go on with a start that asks for " + asksFor(next) + "." : "";
      });
    }
    makeCode.addEventListener("click", makeRecoveryCode);
    goOn.addEventListener("click", () => {
      if (!asking) return;
      const yes = asking.resume ? {} : { [asking.gateOnly ? "gate_only" : "without_code"]: "yes" };
      change(asking.path, { ...asking.body, ...typedCurrent(), ...yes }, asking.done);
    });
    codeFirst.addEventListener("click", () => { asking = null; makeRecoveryCode(); });
    keepAsIs.addEventListener("click", () => { asking = wanted = null; render(); });
    copy.addEventListener("click", () => {
      Promise.resolve().then(() => deps.copy(shownCode)).then(
        () => { copyNote.textContent = "Copied. Clear the clipboard once it is written down."; },
        () => { copyNote.textContent = "It could not be copied. Write it down from the screen."; });
    });
    confirmCode.addEventListener("click", () => {
      if (!endsAs(shownCode, ending.input.value)) { say("That is not how the code ends."); return; }
      const code = shownCode, earlier = hadEarlierCode();
      change("/api/gate/recovery-code/confirm", { code }, data => {
        shownCode = null;
        const told = data.state && typeof data.state === "object" ? data.state : {};
        const next = waits();
        if (next && told.recovery_proven === true) {
          asking = { path: "/api/gate/policy", body: { policy: next }, done: policyChanged, resume: true,
            message: "The policy that waited can go on now: a start that asks for " + asksFor(next) + "." };
        }
        return "Confirmed. This is the gate's recovery code now" +
          (earlier ? ", and the one from before no longer works." : ".") + proof(told, earlier ? " The new one" : " It");
      });
    });
    notNow.addEventListener("click", () => {
      shownCode = null;
      say("Not confirmed. The code works all the same" + (hadEarlierCode() ? ", and so does the one from before," : "") +
        " until it is confirmed, used at the gate, or replaced by a new one.");
      render();
    });
    dropCode.addEventListener("click", () => {
      change("/api/gate/recovery-code/drop", typedCurrent(), () => {
        shownCode = null;
        return "The code that was waiting is dropped. A confirmed one still works.";
      });
    });
    removeCode.addEventListener("click", () => {
      change("/api/gate/recovery-code/remove", typedCurrent(), data => {
        shownCode = null;
        return "The gate accepts no recovery code any more." + (data.gate_only === true ?
          " The code may still open the vault's file as it stands until the vault is next opened and settled." : "");
      });
    });
    setDuress.addEventListener("click", () => {
      if (duress === null) return;
      const typed = duressNumber.value.trim(), again = duressAgain.value.trim();
      const refusal = duressRefusal(duress, typed, again);
      if (refusal) { say(refusal); return; }
      const on = Number(typed) !== 0;
      change("/api/gate/duress", { threshold: typed, ...(on ? { again } : {}), ...typedCurrent() }, data => {
        duress = readDuress(data.duress) || duress;
        duressNumber.value = duressAgain.value = "";
        return on ? "The duress wipe is set: after " + Number(typed) + " wrong secrets in a row the app destroys its keys." :
          "The duress wipe is off.";
      });
    });
    removeGate.addEventListener("click", () => { removing = true; say(""); render(); });
    keepGate.addEventListener("click", () => { removing = false; render(); });
    reallyRemove.addEventListener("click", () => {
      removing = false;
      change("/api/gate/remove", typedCurrent(), data => {
        shownCode = wanted = null;
        return "The access gate is removed. The app starts without asking." + (data.vault_kept === true ?
          " The encrypted vault is kept, with nothing but the file permissions to protect it." : "");
      });
    });

    render();
    refresh();
    return { refresh };
  }

  return { UNREADABLE, CORRUPT, ELSEWHERE, REMOVE_WARNING, CODE_ADVICE, WIPE_CAVEAT, BOTH_MEANS, ALONE_WORDS, summary, offers, endsAs,
    unfinished, readDuress, duressRefusal, mount };
});
