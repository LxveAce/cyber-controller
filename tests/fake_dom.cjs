/* A document small enough to read, and just large enough for the page modules that build
   their own DOM. A node keeps its children, attributes and listeners. Nothing is laid out. */

class FakeNode {
  constructor(doc, tag) {
    this.ownerDocument = doc; this.tagName = tag.toUpperCase();
    this.children = []; this.parentNode = null; this.attributes = {}; this.listeners = {};
    this.own = ""; this.className = ""; this.id = ""; this.hidden = false; this.disabled = false;
    this.value = ""; this.checked = false; this.open = false; this.style = {};
    this.scrollTop = 0; this.scrollLeft = 0; this.scrollHeight = 0; this.clientHeight = 0;
  }
  append(...nodes) { for (const node of nodes) { node.remove(); node.parentNode = this; this.children.push(node); } }
  appendChild(node) { this.append(node); return node; }
  get classList() {
    const names = () => this.className.split(" ").filter(Boolean);
    const set = list => { this.className = list.join(" "); };
    return {
      contains: name => names().includes(name),
      add: name => { if (!names().includes(name)) set([...names(), name]); },
      remove: name => set(names().filter(other => other !== name)),
      toggle: (name, on) => {
        const want = on === undefined ? !names().includes(name) : !!on;
        set(want ? [...names().filter(other => other !== name), name] : names().filter(other => other !== name));
        return want;
      },
    };
  }
  replaceChildren(...nodes) {
    for (const child of this.children) child.parentNode = null;
    this.children = []; this.own = "";
    this.append(...nodes);
  }
  remove() {
    if (!this.parentNode) return;
    this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1);
    this.parentNode = null;
  }
  get textContent() { return this.own + this.children.map(child => child.textContent).join(""); }
  set textContent(value) { for (const child of this.children) child.parentNode = null; this.children = []; this.own = String(value); }
  setAttribute(name, value) { this.attributes[name] = String(value); }
  getAttribute(name) { return name in this.attributes ? this.attributes[name] : null; }
  removeAttribute(name) { delete this.attributes[name]; }
  addEventListener(type, handler) { (this.listeners[type] ||= []).push(handler); }
  fire(type, fields = {}) {
    const event = { type, target: this, key: "", prevented: false, preventDefault() { event.prevented = true; }, ...fields };
    for (const handler of this.listeners[type] || []) handler(event);
    return event;
  }
  click() { if (!this.disabled) this.fire("click"); }
  focus() { this.ownerDocument.activeElement = this; }
  showModal() { this.open = true; }
  close() { this.open = false; }
  get shown() { for (let node = this; node; node = node.parentNode) if (node.hidden) return false; return true; }
}

/* A document that makes nodes and remembers which one has the focus. */
function fakeDocument() {
  const doc = { activeElement: null };
  doc.createElement = tag => new FakeNode(doc, tag);
  return doc;
}

function walk(node, visit) { visit(node); for (const child of node.children) walk(child, visit); }
function all(root, wanted) { const found = []; walk(root, node => { if (wanted(node)) found.push(node); }); return found; }
const byId = (root, id) => all(root, node => node.id === id)[0];
const tagged = (root, tag) => all(root, node => node.tagName === tag.toUpperCase());
const button = (root, label) => all(root, node => node.tagName === "BUTTON" && node.textContent === label && node.shown)[0];

module.exports = { FakeNode, fakeDocument, walk, all, byId, tagged, button };
