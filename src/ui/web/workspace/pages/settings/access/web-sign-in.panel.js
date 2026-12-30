"use strict";

CCPanel.arrange("access", "web-sign-in", {
  says: {"access.login": result => result.words, "access.reset": result => result.words,
    "access.webStatus": () => ""},
  unknown: Object.fromEntries(["access.login", "access.reset"].map(id =>
    [id, "Change uncertain. Check sign-in before trying again."])),
  parts: [
    {omit: "access.login"}, {omit: "access.reset"},
    {row: [{press: "access.webStatus"}]},
    {result: "access.webStatus"},
    {row: [{field: "access.login.username"}, {field: "access.login.current"}]},
    {row: [{field: "access.login.new"}, {field: "access.login.again"},
      {offer: "access.webStatus.login"}]},
    {row: [{field: "access.reset.current"}, {offer: "access.webStatus.reset"}]}
  ]
});

CCPanel.view("mobile-guide", (host, api) => {
  const guide = api.el("a", {target: "_blank", rel: "noopener noreferrer",
    href: "https://github.com/LxveAce/cyber-controller/blob/dev/docs/MOBILE-REMOTE.md"});
  const connection = api.el("p", {role: "status"});
  connection.style.minHeight = "1lh";
  host.append(guide, connection);
  const win = host.ownerDocument.defaultView;
  const panel = host.closest("[data-result]").closest("section");
  const show = event => { connection.textContent = event.detail; };
  const clear = () => {
    for (const field of panel.querySelectorAll("input[type=password]")) field.value = "";
  };
  win.addEventListener("webLoginStream", show);
  win.addEventListener("pagehide", clear);
  return {
    update(value) { guide.textContent = value; },
    destroy() {
      clear();
      win.removeEventListener("webLoginStream", show);
      win.removeEventListener("pagehide", clear);
    }
  };
});
