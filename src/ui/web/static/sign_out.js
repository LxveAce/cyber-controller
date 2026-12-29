/* The Sign out button of the workspace and of the older pages. It stays hidden for a session no password signed in. */
(function () {
  "use strict";
  const button = document.getElementById("sign-out");
  const ask = options => fetch("/api/sign-out", { credentials: "same-origin", cache: "no-store", ...options })
    .then(response => response.ok ? response.json() : null).catch(() => null);

  // A new document ends this page's timers, requests and socket. One of them could make the
  // browser sign in again with the password it remembers.
  function leave(note) {
    const page = document.implementation.createHTMLDocument("Signed out");
    const again = page.createElement("a");
    again.href = location.href;
    again.textContent = "Sign in again";
    const said = page.createElement("p");
    said.textContent = note;
    page.body.append(said, again);
    location.replace(URL.createObjectURL(new Blob(["<!DOCTYPE html>" + page.documentElement.outerHTML],
      { type: "text/html;charset=utf-8" })));
  }

  button.addEventListener("click", async () => {
    button.disabled = true;
    const done = await ask({ method: "POST", headers: { "X-CSRF-Token": button.dataset.csrf } });
    button.textContent = done ? "Signed out" : "Sign out failed. Try again";
    button.disabled = !!done;
    if (done) leave(done.note);
  });
  ask().then(offer => { button.hidden = !(offer && offer.offered); });
})();
