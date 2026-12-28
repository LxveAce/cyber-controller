(function () {
  "use strict";

  var notice = document.getElementById("desktop-close-notice");
  if (!notice) return;
  var title = document.getElementById("desktop-close-title");
  var words = document.getElementById("desktop-close-words");
  var status = document.getElementById("desktop-close-status");
  var keep = /** @type {HTMLButtonElement} */ (document.getElementById("desktop-close-keep"));
  var whenSafe = /** @type {HTMLButtonElement} */ (document.getElementById("desktop-close-when-safe"));
  var endNow = /** @type {HTMLButtonElement} */ (document.getElementById("desktop-close-end-now"));
  var choices = document.getElementById("desktop-close-choices");
  var confirmation = document.getElementById("desktop-close-confirmation");
  var confirmWords = document.getElementById("desktop-close-confirm-words");
  var back = document.getElementById("desktop-close-back");
  var confirmEnd = /** @type {HTMLButtonElement} */ (document.getElementById("desktop-close-confirm-end"));
  var fileMenu = /** @type {HTMLDetailsElement} */ (document.querySelector?.("[data-desktop-file]"));
  var fallback = fileMenu?.hasAttribute("data-fallback");
  var quit = fileMenu?.querySelector("button");
  var pending = false;
  var confirming = false;
  var current = null;
  var reviewed = null;
  var changed = false;
  var ending = false;
  var generation = 0;

  function running(answer) {
    return answer.work.some(function (work) { return work.phase !== "stopped"; });
  }

  function canEnd(answer) {
    return answer.requested && !answer.may_close && (running(answer) || !!answer.error);
  }

  // Work that has ended may leave the review. Anything new in it needs another decision.
  function gotWorse(before, now) {
    if (now.error && now.error !== before.error) return true;
    function key(work) {
      return JSON.stringify([work.job, work.kind, work.relation, work.target, work.phase, work.consequence]);
    }
    var left = before.work.map(key);
    return now.work.some(function (work) {
      var index = left.indexOf(key(work));
      if (index < 0) return true;
      left.splice(index, 1);
      return false;
    });
  }

  function ask(path, body) {
    return fetch("/api/desktop-close/" + path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      body: JSON.stringify(body || {})
    }).then(function (response) {
      if (fallback && (response.status === 401 || response.status === 404)) {
        generation += 1;
        fileMenu.hidden = true;
        notice.hidden = true;
      }
      if (!response.ok) throw new Error("close status unavailable");
      return response.json();
    });
  }

  function render(answer) {
    var wasOpen = !notice.hidden;
    var withdrawn = confirming && answer.requested && !answer.may_close &&
      (!canEnd(answer) || gotWorse(reviewed, answer));
    if (withdrawn) {
      confirming = false;
      changed = true;
    }
    if (!canEnd(answer)) changed = false;
    if (confirming) reviewed = answer;
    current = answer;
    notice.hidden = !answer.requested;
    if (!answer.requested) {
      confirming = false;
      keep.disabled = false;
      whenSafe.disabled = false;
      endNow.disabled = false;
      confirmation.hidden = true;
      choices.hidden = false;
      if (wasOpen && fileMenu) summary.focus();
      return;
    }
    var active = running(answer);
    title.textContent = active ? "Work is still running" : "Close requested";
    words.textContent = answer.work.map(function (work) {
      return work.kind + " " + (work.relation || "on") + " " + work.target + ": " + work.phase + ". " + work.consequence;
    }).join("\n") || (answer.error ? "Close did not finish." : "");
    confirmWords.textContent = answer.work.map(function (work) {
      var line = work.kind + " " + (work.relation || "on") + " " + work.target + ": " + work.consequence;
      if (work.phase === "stopped") return line;
      if (work.kind === "OS image" && (work.phase === "writing" || work.phase === "read-back")) {
        return line + " This raw write has no stop in the app. It may continue in the background until it ends or the 15-minute close ceiling is reached.";
      }
      return line + " The app will ask it to stop. If its tool cannot stop, it may continue in the background until it ends or the 15-minute close ceiling is reached.";
    }).join("\n");
    status.textContent = answer.may_close
      ? "Closing Cyber Controller." + (answer.error ? " " + answer.error : "")
      : answer.error ? "Close did not finish: " + answer.error + ". The app is still open."
      : answer.waiting ? "The app will close when this work is safe to leave."
      : active ? "" : "Work has ended.";
    if (changed) status.textContent = ("Work changed. Check it before ending it. " + status.textContent).trim();
    whenSafe.textContent = answer.error ? "Keep waiting" : active ? "Close when this work is safe to leave" : "Close now";
    keep.disabled = !!answer.waiting;
    whenSafe.disabled = !!answer.waiting;
    endNow.disabled = !canEnd(answer);
    confirmation.hidden = !confirming;
    choices.hidden = confirming;
    // A key still held on Yes must not press a button that takes its place.
    if (withdrawn) words.focus?.();
  }

  function refresh() {
    if (pending || ending || quit?.disabled || fileMenu?.hidden) return Promise.resolve();
    pending = true;
    var observed = generation;
    return ask("status").then(function (answer) {
      if (observed === generation) render(answer);
    }).catch(function () {
      if (!notice.hidden) status.textContent = "Could not check the work. Keep the app open.";
    }).finally(function () { pending = false; });
  }

  if (fileMenu) {
    var quitStatus = /** @type {HTMLElement} */ (document.querySelector("[data-quit-status]"));
    var summary = fileMenu.querySelector("summary");
    function requestQuit() {
      if (quit.disabled || document.querySelector('dialog[open], [aria-modal="true"]:not([hidden]):not(dialog)')) return;
      fileMenu.open = false;
      summary.focus();
      quit.disabled = true;
      quitStatus.hidden = true;
      generation += 1;
      return ask("request").then(function (answer) {
        render(answer);
        if (answer.requested && !answer.waiting) keep.focus();
      }).catch(function () {
        quitStatus.hidden = false;
        quitStatus.textContent = "Could not confirm the close request. Try Quit again.";
      }).finally(function () { quit.disabled = false; });
    }
    quit.addEventListener("click", requestQuit);
    document.addEventListener("click", function (event) {
      var target = /** @type {Node} */ (event.target);
      if (fileMenu.open && !fileMenu.contains(target)) fileMenu.open = false;
    });
    document.addEventListener("keydown", function (event) {
      if (event.defaultPrevented || event.isComposing) return;
      if (fileMenu.open && event.key === "Escape") {
        fileMenu.open = false;
        summary.focus();
        event.preventDefault();
      }
      if (fallback || !event.ctrlKey || event.altKey ||
          event.shiftKey || event.metaKey || event.key.toLowerCase() !== "q") return;
      event.preventDefault();
      if (!event.repeat) requestQuit();
    });
  }

  keep.addEventListener("click", function () {
    generation += 1;
    return ask("dismiss").then(render).catch(function () {
      status.textContent = "Could not dismiss the close request. Keep the app open.";
    });
  });
  whenSafe.addEventListener("click", function () {
    generation += 1;
    keep.disabled = true;
    whenSafe.disabled = true;
    return ask("when-safe").then(render).catch(function () {
      status.textContent = "Could not ask the app to close. Keep the app open.";
      keep.disabled = false;
      whenSafe.disabled = false;
    });
  });
  endNow.addEventListener("click", function () {
    if (!current || !canEnd(current)) return;
    generation += 1;
    reviewed = current;
    changed = false;
    confirming = true;
    confirmEnd.disabled = false;
    render(current);
    back.focus?.();
  });
  function goBack() {
    generation += 1;
    confirming = false;
    if (current) render(current);
    endNow.focus?.();
  }
  back.addEventListener("click", goBack);
  function refuseKeyboardChoice(event) {
    if (event.key === "Enter" || event.key === "Escape") {
      event.preventDefault();
      if (event.key === "Escape") goBack();
    }
  }
  confirmEnd.addEventListener("keydown", refuseKeyboardChoice);
  confirmation.addEventListener("keydown", refuseKeyboardChoice);
  confirmEnd.addEventListener("click", function () {
    if (!confirming || confirmEnd.disabled) return;
    var asked = generation += 1;
    confirmEnd.disabled = true;
    ending = true;
    return ask("status").then(function (latest) {
      if (asked !== generation || !confirming) return;
      render(latest);
      if (!confirming || !canEnd(latest)) return;
      return ask("end-now", { confirm: "end-this-work", work: latest.work }).then(render);
    }).catch(function () {
      if (asked !== generation) return;
      status.textContent = "Could not send the close request. The app is still open.";
      confirmEnd.disabled = false;
    }).finally(function () { ending = false; });
  });
  setInterval(refresh, 500);
  refresh();
})();
