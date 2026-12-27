"use strict";

for (const [name, title, tone] of [
  ["inputs", "Selected files"],
  ["missing", "Missing files to recover"],
  ["present", "Already present"],
  ["rejected", "Rejected fragments", "warning"],
  ["conflicts", "Conflicts", "danger"]
]) {
  CCPanel.view("archive-" + name, (host, api) => {
    const box = name === "inputs" ? api.el("details") : host;
    if (box !== host) host.append(box);
    const heading = api.el(box === host ? "strong" : "summary");
    const list = api.el("ul", {className: tone ? "ws-" + tone : ""});
    box.append(heading, list);
    return {update(items) {
      host.hidden = !items.length;
      heading.textContent = title + " (" + items.length + ")";
      list.replaceChildren(...items.map(item => {
        const textContent = name === "inputs" ? "File " + item.index + ". " + item.name + " (" + item.bytes + " B)" : item;
        return api.el("li", {textContent});
      }));
    }};
  });
}
