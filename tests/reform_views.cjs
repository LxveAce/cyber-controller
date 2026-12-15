const fs = require("node:fs");
const path = require("node:path");

const web = path.join(__dirname, "../src/ui/web");
const include = /{%\s*include\s+['"]([^'"]+)['"]\s*%}/g;
const script = /<script\b[^>]*filename=['"]([^'"]+\.js)['"]/g;

function template(root = path.join(web, "templates")) {
  const seen = new Set();
  function expand(name) {
    if (seen.has(name)) throw new Error("Repeated or cyclic include " + name);
    seen.add(name);
    return fs.readFileSync(path.join(root, name), "utf8").replace(include, (_, file) => expand(file));
  }
  return expand("reform.html");
}

function scripts() {
  const files = new Map();
  for (const [, name] of template().matchAll(script)) {
    if (files.has(name)) throw new Error("Repeated script " + name);
    files.set(name, fs.readFileSync(path.join(web, "static", name), "utf8"));
  }
  return files;
}

function source() {
  return [...scripts()]
    .filter(([name]) => name === "reform.js" || name.startsWith("views/"))
    .map(([, text]) => text).join("\n");
}

module.exports = { template, scripts, source };
