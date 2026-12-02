(function () {
  "use strict";

  var notice = document.getElementById("desktop-close-notice");
  if (!notice) return;
  var words = document.getElementById("desktop-close-words");
  var status = document.getElementById("desktop-close-status");
  var keep = document.getElementById("desktop-close-keep");
  var whenSafe = document.getElementById("desktop-close-when-safe");
  var pending = false;
  var waiting = false;
  var generation = 0;

  function ask(path) {
    return fetch("/api/desktop-close/" + path, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": window.CSRF_TOKEN || "" },
      body: "{}"
    }).then(function (response) {
      if (!response.ok) throw new Error("close status unavailable");
      return response.json();
    });
  }

  function render(answer) {
    notice.hidden = !answer.requested;
    if (!answer.requested) {
      waiting = false;
      keep.disabled = false;
      whenSafe.disabled = false;
      return;
    }
    words.textContent = answer.work.map(function (work) {
      return work.kind + " " + (work.relation || "on") + " " + work.target + ": " + work.phase + ". " + work.consequence;
    }).join("\n") || (answer.error ? "Close did not finish." : "Work has ended. Closing the app.");
    status.textContent = answer.error
      ? "Close did not finish: " + answer.error + ". The app is still open."
      : waiting ? "The app will close when this work is safe to leave." : "";
    keep.disabled = waiting;
    whenSafe.disabled = waiting;
  }

  function refresh() {
    if (pending) return Promise.resolve();
    pending = true;
    var observed = generation;
    return ask("status").then(function (answer) {
      if (observed === generation) render(answer);
    }).catch(function () {
      if (!notice.hidden) status.textContent = "Could not check the work. Keep the app open.";
    }).finally(function () { pending = false; });
  }

  keep.addEventListener("click", function () {
    generation += 1;
    return ask("dismiss").then(render).catch(function () {
      status.textContent = "Could not dismiss the close request. Keep the app open.";
    });
  });
  whenSafe.addEventListener("click", function () {
    generation += 1;
    waiting = true;
    keep.disabled = true;
    whenSafe.disabled = true;
    return ask("when-safe").then(render).catch(function () {
      status.textContent = "Could not ask the app to close. Keep the app open.";
      waiting = false;
      keep.disabled = false;
    });
  });
  setInterval(refresh, 500);
  refresh();
})();
