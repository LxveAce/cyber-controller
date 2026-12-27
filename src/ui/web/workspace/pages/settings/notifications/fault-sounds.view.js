CCPanel.view("fault-sounds", (host, api) => {
  "use strict";
  const doc = host.ownerDocument;
  const player = doc.defaultView.CCNoticeAudio.forDocument(doc);
  const controls = {};
  function button(textContent, click) {
    const node = api.el("button", {type: "button", textContent});
    node.addEventListener("click", click);
    return node;
  }
  host.append(api.el("strong", {textContent: "Warning sounds for this tab"}));
  for (const [key, name] of [["storage", "Storage"], ["position", "Position"]]) {
    const group = api.el("fieldset");
    const select = controls[key] = api.el("select", {"aria-label": name + " sound"});
    for (const tone of ["Silent", "Low", "High"]) {
      select.append(api.el("option", {textContent: tone, value: tone.toLowerCase()}));
    }
    select.addEventListener("change", () => player.set(key, select.value));
    group.append(api.el("legend", {textContent: name}), select,
      button("Preview silently", () => player.preview(key, false)),
      button("Test sound", () => player.preview(key, true)));
    host.append(group);
  }
  const status = api.el("p", {role: "status"});
  const enable = button("Enable sound", player.enable);
  host.append(status, enable);
  api.release(player.subscribe(({choices, blocked, message}) => {
    for (const [key, select] of Object.entries(controls)) select.value = choices[key];
    status.textContent = message;
    enable.hidden = !blocked;
  }));
  return {update(value) { host.hidden = !value; }};
});
