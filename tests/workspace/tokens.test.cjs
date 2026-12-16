"use strict";

const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { join } = require("node:path");
const test = require("node:test");

const kit = join(__dirname, "../../src/ui/web/workspace/kit");
const tokens = require(join(kit, "tokens.json"));
const { symbol } = require(join(kit, "tokens.js"));
const css = readFileSync(join(kit, "tokens.css"), "utf8");

function properties(selector, source = css) {
  const block = source.split(selector + " {")[1];
  assert.ok(block, selector);
  const values = block.split("}")[0].matchAll(/--ws-([\w-]+):\s*([^;]+);/g);
  return Object.fromEntries(Array.from(values, ([, name, value]) => [name, value]));
}

function luminance(hex) {
  const [r, g, b] = hex.slice(1).match(/../g).map(pair => {
    const v = parseInt(pair, 16) / 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

const roles = [
  "canvas", "chrome", "header", "divider", "row-line", "text",
  "secondary", "focus", "selection", "valid", "warning", "danger",
];
const palettes = {
  dark: "10151B 171E26 202934 36414E 28323C E4EBF2 ABB9C8 86C8FF 1C405D 6ADAB4 F4C177 FF9696",
  light: "FFFFFF F5F7FA E9EEF3 BAC5D0 DCE3EB 17212E 495D71 005899 D5EAFD 006651 814800 A31E28",
};

for (const [theme, colors] of Object.entries(palettes)) {
  test(theme + " palette matches the stylesheet and keeps text readable on selection", () => {
    const palette = tokens.themes[theme];
    const selector = theme === "dark" ? "[data-workspace]" : '[data-workspace][data-theme="light"]';
    const styles = properties(selector);
    for (const [i, role] of roles.entries()) {
      assert.equal(palette[role], "#" + colors.split(" ")[i], role);
      assert.equal(styles[role], palette[role], role);
    }
    for (const bg of ["canvas", "chrome", "header", "selection"]) {
      for (const fg of ["text", "secondary", "focus", "valid", "warning", "danger"]) {
        const a = luminance(palette[bg]) + 0.05;
        const b = luminance(palette[fg]) + 0.05;
        assert.ok(Math.max(a / b, b / a) >= 4.5, fg + " on " + bg);
      }
    }
  });
}

test("the offline stylesheet exposes every shared metric", () => {
  const styles = properties("[data-workspace]");
  for (const group of [tokens.type, tokens.spacing, tokens.layout, tokens.symbols]) {
    for (const [name, value] of Object.entries(group)) assert.equal(styles[name], value, name);
  }
  assert.deepEqual(tokens.breakpoints, { narrow: 1120, drawer: 980, wrap: 640 });
  for (const width of Object.values(tokens.breakpoints)) {
    assert.ok(css.includes("@media (max-width: " + width + "px)"));
  }
  const narrow = css.split("@media (max-width: 1120px)")[1];
  assert.deepEqual(properties("[data-workspace]", narrow), tokens.narrow);
  assert.doesNotMatch(css, /@import|url\(/i);
});

test("compact rows and touch targets use separate density settings", () => {
  const normal = properties("[data-workspace]");
  const compact = properties('[data-workspace][data-density="compact"]');
  const touch = properties('[data-workspace][data-density="touch"]');
  for (const [mode, styles] of Object.entries({ default: normal, compact, touch })) {
    for (const [name, value] of Object.entries(tokens.density[mode])) {
      assert.equal(styles[name], value, name);
    }
  }
  assert.equal(normal["row-height"], "22px");
  assert.equal(compact["row-height"], "20px");
  for (const key of ["row", "control", "tool", "menu-control", "stage", "child", "settings"]) {
    assert.equal(touch[key + "-height"], "44px", key);
  }
});

test("keyboard focus, forced colors and reduced motion stay available", () => {
  assert.match(css, /:focus-visible\s*\{[^}]*outline: var\(--ws-focus-width\) solid var\(--ws-focus\)/);
  assert.match(css, /@media \(forced-colors: active\)/);
  assert.doesNotMatch(css, /forced-color-adjust:\s*none/);
  assert.match(css, /@media \(prefers-reduced-motion: reduce\)[\s\S]*animation: none[\s\S]*transition: none/);
});

const doc = {
  createElementNS(namespace, name) {
    return {
      namespace, name, attributes: {}, children: [],
      setAttribute(key, value) { this.attributes[key] = String(value); },
      append(child) { this.children.push(child); },
    };
  },
};

test("each stage and action has distinct local geometry and inherits its text color", () => {
  const stages = ["devices", "scan", "capture", "analyze", "operate", "reports", "settings"];
  const actions = [
    "open", "save", "start", "stop", "restart", "find", "export", "detach", "stop-all",
    "filter", "valid", "warning", "collapsed", "expanded", "sort-up", "sort-down",
  ];
  const shapes = new Set();
  for (const name of [...stages, ...actions]) {
    const svg = symbol(name, { document: doc });
    assert.equal(svg.namespace, "http://www.w3.org/2000/svg");
    assert.equal(svg.name, "svg");
    const attrs = svg.attributes;
    assert.equal(attrs.viewBox, "0 0 20 20");
    assert.equal(attrs.width, stages.includes(name) ? "18" : "16");
    assert.equal(attrs.height, attrs.width);
    assert.equal(attrs.stroke, "currentColor");
    assert.equal(attrs.fill, "none");
    assert.equal(attrs["stroke-width"], "1.65");
    assert.equal(attrs["stroke-linecap"], "round");
    assert.equal(attrs["stroke-linejoin"], "round");
    assert.equal(attrs["aria-hidden"], "true");
    assert.equal(attrs.focusable, "false");
    const [path] = svg.children;
    assert.equal(path.namespace, svg.namespace);
    assert.equal(path.name, "path");
    assert.match(path.attributes.d, /^M[MLHVACZ0-9., ]+$/i);
    shapes.add(path.attributes.d);
  }
  assert.equal(shapes.size, stages.length + actions.length);
});

test("a standalone symbol has a literal name and only registered paths can render", () => {
  const label = "Sort by <name> & age";
  const svg = symbol("sort-up", { document: doc, label });
  assert.equal(svg.attributes.role, "img");
  assert.equal(svg.attributes["aria-label"], label);
  assert.equal(svg.attributes["aria-hidden"], undefined);
  assert.equal(svg.children.length, 1);
  for (const name of ["__proto__", "constructor", "<path>"]) {
    assert.throws(() => symbol(name, { document: doc }), RangeError);
  }
});
