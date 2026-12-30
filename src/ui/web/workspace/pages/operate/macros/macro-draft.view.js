"use strict";

{
  // A panel drawn again shows its last reply again. That must not put an old copy over what the
  // editor holds now.
  const handed = new WeakSet();

  CCPanel.view("macro-draft", (host, api) => ({
    update(draft) {
      if (handed.has(draft)) return;
      handed.add(draft);
      const doc = host.ownerDocument;
      const taken = !doc.dispatchEvent(new doc.defaultView.CustomEvent("macroDraft",
        {detail: draft, cancelable: true}));
      host.replaceChildren(api.el("p", {textContent: taken
        ? "“" + draft.name + "” went to the editor."
        : "No editor is open here. Open Operate, Macros and try again."}));
    }
  }));
}
