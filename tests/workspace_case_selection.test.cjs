"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const Module = require("node:module");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const red = [
  ["broadcast.test.cjs", "One Tab from the menu reaches Existing pages before STOP ALL."],
  ["evidence.test.cjs", "After Escape closes Silence this drive, the focus check misses its button."],
  ["host-adapters.test.cjs", "The light touch layout reports an overflowing div after selecting a capture file."],
  ["missions.test.cjs", "Tab from Reconnect reaches Existing pages before STOP ALL."],
  ["packets.test.cjs", "The Packets grid does not expose cell 12 for the initial click."],
  ["remote.test.cjs", "The stop receipt and footer block Range test at 512 by 384."],
  ["sharing.test.cjs", "The stop receipt and footer block Queue selected after STOP ALL."],
  ["window.test.cjs", "The offline Run menu has no Quit command for the keyboard check."]
];

function register(dir, file, answer, report) {
  const cases = [];
  const names = new Set();
  function record(title, options = {}) {
    cases.push({ title, options });
  }
  record.test = record;
  record.before = record.after = record.beforeEach = record.afterEach = () => {};
  const load = Module._load;
  const env = process.env;
  const entry = path.join(dir, file);
  try {
    process.env = new Proxy({}, {
      get(_, name) {
        names.add(name);
        return answer(name);
      },
      has(_, name) {
        names.add(name);
        return answer(name) !== undefined;
      }
    });
    Module._load = function (request, parent, isMain) {
      if (request === "node:test") return record;
      if (request === "playwright-core") return {};
      if (request.endsWith(".test.cjs") && request !== entry) report("imports " + request);
      return load.call(this, request, parent, isMain);
    };
    require(entry);
  } catch (error) {
    report("load failed: " + error.message);
  } finally {
    Module._load = load;
    process.env = env;
  }
  for (const name of names) report("reads " + String(name) + " while loading");
  if (!cases.length) report("no cases registered");
  return cases;
}

function inspect(dir, rows, answer = () => undefined) {
  const errors = [];
  const titles = {};
  const remaining = rows.slice();
  const cache = () => Object.keys(require.cache).filter(key => key.startsWith(dir + path.sep));
  const saved = cache().map(key => [key, require.cache[key]]);
  function clear() {
    for (const key of cache()) delete require.cache[key];
  }
  try {
    for (const file of fs.readdirSync(dir).filter(name => name.endsWith(".cjs"))) {
      const report = message => errors.push(file + ": " + message);
      const text = fs.readFileSync(path.join(dir, file), "utf8");
      for (const pattern of [/\.\s*(?:skip|todo|only)\s*\(/g, /\b\w+_HEADLESS\b/g,
        /\breturn\b.*process\.env|process\.env.*\breturn\b/g]) {
        for (const match of text.matchAll(pattern)) report("forbidden " + match[0]);
      }

      // Nested checks never register until their parent runs.
      const reasons = Array.from(text.matchAll(/\bskip\s*:\s*(["'])(.*?)\1/g), m => m[2]);
      if (file.endsWith(".test.cjs")) {
        clear();
        const cases = register(dir, file, answer, report);
        titles[file] = cases.map(item => item.title);
        const literals = reasons.slice();
        for (const { title, options } of cases) {
          for (const key of ["only", "todo"]) {
            if (Object.hasOwn(options, key)) report(title + " uses " + key);
          }
          if (Object.hasOwn(options, "skip")) {
            const index = literals.indexOf(options.skip);
            if (index < 0) report(title + " needs a literal skip reason");
            else literals.splice(index, 1);
          }
        }
      }
      for (const reason of reasons) {
        const index = remaining.findIndex(([name, why]) => name === file && why === reason);
        if (index < 0) report("unlisted skip: " + reason);
        else remaining.splice(index, 1);
      }
    }
  } finally {
    clear();
    for (const [key, value] of saved) require.cache[key] = value;
  }
  for (const [file, reason] of remaining) errors.push(file + ": unused row: " + reason);
  return { errors, titles };
}

test("workspace files register their cases without switches", () => {
  const { errors } = inspect(path.join(__dirname, "workspace"), red);
  if (errors.length) assert.fail(errors.join("\n"));
});

test("selection checks distinguish switches from data and optional pictures", t => {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "selection-"));
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }));
  const files = {
    "switch.test": 'if (process.env.A) test("hidden", () => {});',
    "option.test": 'const { B } = process.env; test("case", { skip: !B }, () => {});',
    "computed.test": 'if (require("node:process")["env"]["C" + "D"]) test("case", () => {});',
    helper: "module.exports = process.env.E;",
    "first.test": 'require("./helper.cjs"); test("one", () => {});',
    "second.test": 'require("./helper.cjs"); test("two", () => {});',
    "import.test": 'require("./first.test.cjs");',
    "body.test": 'test("case", t => t.skip());',
    "flags.test": 'test("case", { only: true, todo: true }, () => {});',
    "early.test": 'test("case", () => { if (process.env.LATE_HEADLESS) return; });',
    "listed.test": 'test("case", { skip: "Known." }, () => {});',
    "reason.test": 'test("case", { skip: "Broken." }, () => {});',
    "child.test": 'test("case", t => t.test("child", { skip: "Nested." }, () => {}));',
    "throw.test": 'throw Error("load error");',
    "good.test": 'for (const row of [{ skip: ["A", "A"] }]) // skip is data\n' +
      '  test("picture", () => process.env.PAGE_PROOF);'
  };
  for (const [name, body] of Object.entries(files)) {
    fs.writeFileSync(path.join(dir, name + ".cjs"), 'const test = require("node:test");\n' + body);
  }
  const { errors, titles } = inspect(dir, [["listed.test.cjs", "Known."], ["old.test.cjs", "Fixed."]]);
  assert.deepEqual(titles["good.test.cjs"], ["picture"]);
  assert.deepEqual(errors.sort(), [
    "switch.test.cjs: reads A while loading", "switch.test.cjs: no cases registered",
    "option.test.cjs: reads B while loading", "option.test.cjs: case needs a literal skip reason",
    "computed.test.cjs: reads CD while loading", "computed.test.cjs: no cases registered",
    "first.test.cjs: reads E while loading", "second.test.cjs: reads E while loading",
    "import.test.cjs: imports ./first.test.cjs", "import.test.cjs: reads E while loading",
    "body.test.cjs: forbidden .skip(", "reason.test.cjs: unlisted skip: Broken.",
    "flags.test.cjs: case uses only", "flags.test.cjs: case uses todo",
    "early.test.cjs: forbidden LATE_HEADLESS", "early.test.cjs: forbidden process.env.LATE_HEADLESS) return",
    "child.test.cjs: unlisted skip: Nested.", "old.test.cjs: unused row: Fixed.",
    "throw.test.cjs: load failed: load error", "throw.test.cjs: no cases registered"
  ].sort());
});
