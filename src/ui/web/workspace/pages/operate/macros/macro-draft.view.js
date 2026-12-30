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
      const words = api.el("p");
      host.replaceChildren(words);
      const hand = () => {
        const taken = !doc.dispatchEvent(new doc.defaultView.CustomEvent("macroDraft",
          {detail: draft, cancelable: true}));
        words.textContent = taken
          ? (draft.name ? "“" + draft.name + "”" : "The recording") + " went to the editor."
          : "No editor is open here. Open Operate, Macros and try again.";
      };
      hand();
      if (draft.entry) return;
      // Nothing else holds a recording or a file's steps once the editor kept what it had.
      const again = api.el("button", {type: "button", textContent: "Put it in the editor again"});
      again.onclick = hand;
      host.append(again);
    }
  }));
}
