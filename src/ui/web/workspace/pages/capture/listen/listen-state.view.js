"use strict";

CCPanel.view("listen-state", (node, api) => {
  const doc = node.ownerDocument;
  const files = new Map();
  let sequence = 0;
  return {
    update(changes) {
      if (changes.sequence <= sequence) return;
      sequence = changes.sequence;
      const seen = new Set();
      for (const {runId, record, file} of changes.targets) {
        if (!file) continue;
        seen.add(runId);
        if (!files.has(runId)) {
          const line = api.el("p");
          files.set(runId, line);
          node.append(line);
        }
        files.get(runId).textContent = "Run " + runId + " · " + (record ? "Previous " : "") + file.says;
      }
      for (const [run, line] of files) if (!seen.has(run)) {
        line.remove();
        files.delete(run);
      }
      doc.dispatchEvent(new CustomEvent("listen-state", {detail: changes}));
    },
    destroy() {
      files.clear();
      node.replaceChildren();
    }
  };
});
