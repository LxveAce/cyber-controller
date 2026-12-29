(() => {
  "use strict";

  const SPAN = 30, GAP = 3, HIGH = -30, LOW = -100;

  // The line's path. A device that was silent for a while leaves a hole and not a slope.
  function trace(points, width, height) {
    let path = "", last = null;
    for (const {age, dbm} of points || []) {
      const x = ((1 - Math.min(age, SPAN) / SPAN) * width).toFixed(1);
      const y = ((HIGH - Math.max(LOW, Math.min(HIGH, dbm))) / (HIGH - LOW) * height).toFixed(1);
      if (last === null || last - age > GAP) path += "M" + x + " " + y;
      path += "L" + x + " " + y;
      last = age;
    }
    return path;
  }

  function announce(previous, graph) {
    if (!graph || graph.level === null || graph.level === previous?.level) return null;
    return graph.word + ", minus " + Math.abs(graph.smoothed) + " dBm";
  }

  if (typeof module === "object" && module.exports) {
    module.exports = {trace, announce};
    return;
  }

  CCPanel.view("finder-meter", (host, api) => {
    const SVG = "http://www.w3.org/2000/svg", width = 600, height = 120;
    const draw = (tag, attributes) => {
      const node = host.ownerDocument.createElementNS(SVG, tag);
      for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
      return node;
    };
    const picture = draw("svg", {viewBox: `0 0 ${width} ${height}`, preserveAspectRatio: "none", role: "img",
      "aria-label": "Smoothed signal over the last 30 seconds", width: "100%", height});
    const line = draw("path", {fill: "none", stroke: "currentColor", "stroke-width": 2, "stroke-linecap": "round",
      "stroke-linejoin": "round", "vector-effect": "non-scaling-stroke"});
    const frame = draw("rect", {width, height, fill: "none", stroke: "currentColor", "stroke-opacity": 0.3,
      "vector-effect": "non-scaling-stroke"});
    const scale = api.el("p", {className: "ws-secondary",
      textContent: `Top ${HIGH} dBm, bottom ${LOW} dBm. Left ${SPAN} seconds ago, right now.`});
    const told = api.el("p", {role: "status", className: "ws-secondary"});
    let previous = null;
    picture.append(frame, line);
    host.append(told);
    return {
      update(graph) {
        const words = announce(previous, graph);
        if (!graph || graph.level === null) told.textContent = "";
        else if (words) told.textContent = words;
        previous = graph;
        if (!graph) {
          picture.remove();
          scale.remove();
          return;
        }
        if (!picture.isConnected) host.prepend(picture, scale);
        line.setAttribute("d", trace(graph.points, width, height));
      }
    };
  });
})();
