CCPanel.view("guide-text", (host, api) => {
  "use strict";
  const text = api.el("pre");
  text.style.whiteSpace = "pre-wrap";
  text.style.overflowWrap = "anywhere";
  text.style.userSelect = "text";
  host.append(text);
  return {
    update(value) {
      text.hidden = !value;
      if (text.textContent !== value) text.textContent = value;
    },
    destroy() { text.remove(); }
  };
});
