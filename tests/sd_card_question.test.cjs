const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

async function question(danger) {
  const nodes = {};
  const get = id => nodes[id] ||= {
    addEventListener(name, fn) { this[name] = fn; },
    replaceChildren() {},
    add() {}
  };
  const requests = [];
  const questions = [];
  const context = vm.createContext({
    document: { getElementById: get },
    window: { confirm(text) { questions.push(text); return false; } },
    Option: function () {},
    async fetch(url) {
      requests.push(url);
      const data = url.endsWith("/drives")
        ? { drives: [{ device: "disk", name: "Card", bus: "SD", size: 8e9 }] }
        : { images: [{ name: "sample.img" }] };
      return { ok: true, json: async () => data };
    }
  });
  for (const file of ["firmware_end.js", "sd.js"]) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, "../src/ui/web/static", file), "utf8"),
      context);
  }
  get("sd-profile").value = "sample";
  get("sd-profile").selectedOptions = [{ dataset: { danger } }];
  await get("sd-find-images").click();
  await get("sd-find-drives").click();
  get("sd-image").value = "sample.img";
  get("sd-drive").value = "disk";
  get("sd-drive").change();
  assert.equal(get("sd-write").disabled, false);
  await get("sd-write").click();
  assert.deepEqual(requests, ["/api/sd/images?profile=sample", "/api/sd/drives"]);
  assert.equal(questions.length, 1);
  return questions[0];
}

test("the SD write question repeats the chosen profile's warning", async () => {
  assert.match(await question("test warning"), /This profile is labelled test warning\./);
});

test("a profile without a warning keeps the original SD write question", async () => {
  assert.equal(await question(""), "Write sample.img to disk (Card)?\n\n" +
    "All data on this drive will be overwritten. Cancellation waits for a safe stop.");
});
