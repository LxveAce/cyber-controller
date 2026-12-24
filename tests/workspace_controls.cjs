"use strict";

function controls() {
  const nodes = [];
  const doc = {
    body: {dataset: {}},
    addEventListener() {},
    createElement(tag) {
      const node = {
        tag, ownerDocument: doc, dataset: {}, files: [], classList: {add() {}},
        selectedOptions: [{text: "Default"}],
        append() {}, prepend() {}, replaceChildren() {}, focus() {}, closest() {},
        showModal() {}, close() {}, remove() {},
        addEventListener(name, fn) { this["on" + name] = fn; },
        setAttribute(name, value) { this[name] = value; }
      };
      nodes.push(node);
      return node;
    }
  };
  return {root: doc.createElement("div"), nodes};
}

module.exports = {controls};
