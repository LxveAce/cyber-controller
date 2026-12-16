(function (root) {
  "use strict";

  const stages = {
    devices: "M2 4H18V16H2Z M2 10H18 M5 7H6 M5 13H6 M10 7H15 M10 13H15",
    scan: "M2 10H5L8 3L12 17L15 10H18",
    capture: "M10 2A8 8 0 1 1 10 18A8 8 0 1 1 10 2Z M10 6A4 4 0 1 1 10 14A4 4 0 1 1 10 6Z",
    analyze: "M2 17V11H5V17Z M8.5 17V7H11.5V17Z M15 17V3H18V17Z",
    operate: "M2 3H18V17H2Z M5 7L8 10L5 13 M11 13H15",
    reports: "M4 2H12L16 6V18H4Z M12 2V6H16 M7 10H13 M7 14H13",
    settings: "M2 5H5 M9 5H18 M5 3H9V7H5Z M2 15H11 M15 15H18 M11 13H15V17H11Z",
  };

  const actions = {
    open: "M2 16V4H8L10 6H16V9 M2 16L5 9H18L15 16Z",
    save: "M3 2H14L17 5V18H3Z M6 2V7H13V2 M6 18V11H14V18",
    start: "M5 3L17 10L5 17Z",
    stop: "M4 4H16V16H4Z",
    restart: "M17 8A7.25 7.25 0 1 0 16 14 M17 3V8H12",
    find: "M8.5 2A6.5 6.5 0 1 1 8.5 15A6.5 6.5 0 1 1 8.5 2Z M13 13L18 18",
    export: "M10 13V2 M6 6L10 2L14 6 M3 12V17H17V12",
    detach: "M9 4H3V17H16V11 M10 10L18 2 M11 2H18V9",
    "stop-all": "M7 2H13L18 7V13L13 18H7L2 13V7Z M7 7H13V13H7Z",
    filter: "M2 3H18L12 10V15L8 18V10Z",
    valid: "M3 10L8 15L17 5",
    warning: "M10 2L18 17H2Z M10 8V11 M10 14V14.1",
    collapsed: "M7 4L13 10L7 16",
    expanded: "M4 7L10 13L16 7",
    "sort-up": "M10 17V3 M4 9L10 3L16 9",
    "sort-down": "M10 3V17 M4 11L10 17L16 11",
  };

  const namespace = "http://www.w3.org/2000/svg";

  function symbol(name, { document = root.document, label } = {}) {
    const stage = Object.hasOwn(stages, name);
    if (!stage && !Object.hasOwn(actions, name)) throw new RangeError("Unknown workspace symbol");

    const svg = document.createElementNS(namespace, "svg");
    const size = stage ? 18 : 16;
    svg.setAttribute("class", stage ? "ws-symbol ws-symbol-stage" : "ws-symbol");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("width", size);
    svg.setAttribute("height", size);
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.65");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("focusable", "false");
    if (label) {
      svg.setAttribute("role", "img");
      svg.setAttribute("aria-label", label);
    } else {
      svg.setAttribute("aria-hidden", "true");
    }
    const path = document.createElementNS(namespace, "path");
    path.setAttribute("d", stage ? stages[name] : actions[name]);
    svg.append(path);
    return svg;
  }

  const api = Object.freeze({ symbol });
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.CCWorkspaceTokens = api;
})(globalThis);
