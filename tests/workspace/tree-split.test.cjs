"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const path = require("node:path");
const { writeFile } = require("node:fs/promises");
const { withOfflinePage } = require("./headless.cjs");
const kit = path.resolve(__dirname, "../../src/ui/web/workspace/kit");
const { signatures } = require(path.join(kit, "routes.json"));
const tokens = require(path.join(kit, "tokens.json")).layout;
const split = require(path.join(kit, "tree-split.js"));
const manifest = require(path.join(kit, "tree-split.json"));

function sample() {
  const paths = [];
  const byteSpans = [];
  function field(path, label, type, value, start, end, flags) {
    paths.push({ path, label, type, value, ...flags });
    if (start != null) byteSpans.push({ path, start, end });
  }
  field(["header"], "Record header", "group", "", 0, 8);
  field(["header", "version"], "Version", "integer", 1, 0, 1);
  field(["header", "time"], "Sample time", "group", "", 1, 4);
  field(["header", "time", 0], "Hour", "integer", 12, 1, 2);
  field(["header", "time", "0"], "Minute", "integer", 30, 2, 3);
  field(["header", "time", 2], "Second", "integer", 0, 3, 4);
  field(["header", "name"], "Station", "string", "West", 4, 8);
  field(["reading"], "Reading", "group", "", 8, 10, { expanded: true });
  field(["reading", "raw"], "Count", "integer", 42, 8, 10);
  field(["reading", "average"], "Mean", "number", 21, null, null, { derived: true });
  field(["note"], "Note", "string", "Sample", 10, 16, { truncated: true });
  return { documentId: "samples", revision: 3, recordId: 7, paths, byteSpans,
    bytes: [1, 12, 30, 0, 87, 101, 115, 116, 0, 42, 83, 97, 109, 112, 108, 101, 0] };
}

test("the kit exposes the workspace lifecycle and field events", () => {
  assert.equal(split.version, 1);
  assert.equal(manifest.version, split.version);
  assert.equal(manifest.slug, "tree-split");
  assert.deepEqual(manifest.inputs, signatures[manifest.slug].inputs);
  assert.deepEqual(manifest.events, signatures[manifest.slug].events);
});

test("typed paths resolve the narrowest full cover, then the deepest matching field", () => {
  const data = sample();
  data.paths.reverse();
  const tree = split.indexFields(data);
  const pathFor = (start, end) => tree.covering({ start, end })?.path;
  assert.deepEqual(pathFor(1, 2), ["header", "time", 0]);
  assert.deepEqual(pathFor(2, 3), ["header", "time", "0"]);
  assert.deepEqual(pathFor(1, 3), ["header", "time"]);
  assert.deepEqual(pathFor(0, 4), ["header"]);
  assert.deepEqual(pathFor(8, 10), ["reading", "raw"]);
  assert.deepEqual(pathFor(15, 16), ["note"]);
  assert.equal(pathFor(7, 9), undefined);
  assert.equal(pathFor(16, 17), undefined);
});

test("missing, malformed or out-of-capture offsets cannot produce a highlight", () => {
  for (const [start, end] of [[-1, 1], [0, 0], [2, 1], [0.5, 2], [0, 18], [0, Infinity]]) {
    const data = sample();
    data.byteSpans = [{ path: ["header"], start, end }];
    const tree = split.indexFields(data);
    assert.equal(tree.covering({ start: 0, end: 1 }), null);
    assert.equal(split.indexFields(sample()).covering({ start, end }), null);
  }
  const data = sample();
  data.paths.push(data.paths[0]);
  assert.throws(() => split.indexFields(data), /duplicate/i);
});

test("the divider reserves its target and respects both pane and list limits", () => {
  const width = 1024;
  const min = parseInt(tokens["pane-min"]);
  const list = parseInt(tokens["list-min"]);
  const target = parseInt(tokens["splitter-target"]);
  const layout = ratio => split.layout(width, ratio, min, list, target);
  assert.equal(layout(0).size, min);
  assert.equal(layout(1).size, width - target - list);
  assert.equal(layout(0.5).size, (width - target) / 2);
  assert.equal(split.layout(min + list + target - 1, 0.5, min, list, target), null);
  assert.equal(split.layout(min + list + target, 0.5, min, list, target).size, min);
});

if (process.env.TREE_SPLIT_PROOF) test("offline field and byte navigation, resize and tabs", async t => {
  const { chromium } = require("playwright-core");
  const browser = await chromium.launch({
    channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"]
  });
  t.after(() => browser.close());
  const fixture = {
    html: '<!doctype html><style>body{margin:0}main{height:100vh}</style><main data-workspace></main>',
    fixtures: {},
    mount() {}
  };
  const viewport = { width: 1120, height: 320 };
  const proof = await withOfflinePage(browser, { viewport }, fixture, async page => {
    for (const sheet of ["tokens.css", manifest.style]) {
      await page.addStyleTag({ path: path.join(kit, sheet) });
    }
    for (const script of ["routes.js", "tokens.js", manifest.script]) {
      await page.addScriptTag({ path: path.join(kit, script) });
    }
    await page.evaluate(snapshot => {
      window.events = [];
      window.sample = snapshot;
      window.instance = WorkspaceRoutes.mountComponent(CCTreeSplit, document.querySelector("main"),
        { ...snapshot, emit: event => events.push(event) });
    }, sample());
    const press = key => page.keyboard.press(key);
    const active = () => page.evaluate(() => document.activeElement.textContent);
    const last = () => page.evaluate(() => events.at(-1));
    const bar = page.getByRole("separator");
    const width = async () => Number(await bar.getAttribute("aria-valuenow"));
    const items = page.getByRole("treeitem");
    const selected = page.getByRole("treeitem", { selected: true });
    const marked = page.getByRole("gridcell", { selected: true });
    const bounds = async () => {
      const overflow = await page.evaluate(async () => {
        await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
        const nodes = [document.documentElement, ...document.querySelectorAll("main, main *")];
        return nodes.filter(n => n.clientWidth && n.scrollWidth > n.clientWidth)
          .map(n => n.className || n.nodeName);
      });
      assert.deepEqual(overflow, []);
      assert.ok(await page.evaluate(() => document.documentElement.scrollHeight <= innerHeight));
    };

    await bounds();
    assert.equal(await items.count(), 5);
    await press("Tab");
    assert.equal(await active(), "Record header");
    await press("ArrowRight");
    assert.equal((await last()).type, "expand");
    await press("ArrowRight");
    assert.equal(await active(), "Version1");
    await press("ArrowDown");
    assert.equal(await marked.count(), 3);
    await press("ArrowRight");
    await press("ArrowRight");
    assert.equal(await active(), "Hour12");
    await press("ArrowDown");
    assert.deepEqual(await last(), { type: "select", source: "tree",
      documentId: "samples", revision: 3, recordId: 7, fieldType: "integer",
      path: ["header", "time", "0"], span: { start: 2, end: 3 },
      byteSpan: { start: 2, end: 3 }, derived: false, truncated: false });
    assert.equal(await marked.textContent(), "1e");
    assert.equal(await page.locator(".ts-mark").count(), 1);
    assert.ok(await selected.evaluate(n => n.matches(":focus-visible") &&
      getComputedStyle(n).outlineStyle !== "none"));
    const png = await page.screenshot();
    await press("ArrowLeft");
    await press("ArrowLeft");
    assert.equal((await last()).type, "collapse");
    await press("ArrowDown");
    assert.equal(await active(), "StationWest");
    await press("End");
    assert.equal((await last()).truncated, true);
    assert.equal(await marked.count(), 6);
    await press("ArrowUp");
    assert.equal((await last()).derived, true);
    assert.equal((await last()).span, null);
    assert.equal(await marked.count(), 0);
    await press("Home");
    await press("ArrowLeft");
    assert.equal(await items.count(), 5);

    await press("Tab");
    assert.ok(await bar.evaluate(n => n.matches(":focus-visible")));
    const initial = await width();
    const step = parseInt(tokens["splitter-step"]);
    const min = parseInt(tokens["pane-min"]);
    const target = parseInt(tokens["splitter-target"]);
    assert.equal(initial, Math.round((viewport.width - target) * parseFloat(tokens["packet-tree"]) / 100));
    await press("ArrowRight");
    assert.equal(await width(), initial + step);
    assert.equal((await last()).type, "resize");
    await press("ArrowLeft");
    assert.equal(await width(), initial);
    await press("Home");
    await press("ArrowLeft");
    assert.equal(await width(), min);
    await press("End");
    await press("ArrowRight");
    assert.equal(await width(), viewport.width - min - target);
    await bounds();
    await bar.dblclick();
    assert.equal(await width(), initial);
    assert.equal((await last()).type, "reset");
    const rect = await bar.boundingBox();
    await page.mouse.move(rect.x + target / 2, rect.y + 1);
    await page.mouse.down();
    await page.mouse.move(rect.x + target / 2 - step, rect.y + 1);
    await page.mouse.up();
    assert.equal(await width(), initial - step);

    await press("Tab");
    assert.equal(await active(), "01");
    await press("ArrowRight");
    assert.equal(await selected.textContent(), "Hour12");
    assert.equal(await active(), "0c");
    await press("Shift+ArrowRight");
    assert.equal(await selected.textContent(), "Sample time");
    assert.equal(await marked.count(), 2);
    assert.deepEqual((await last()).byteSpan, { start: 1, end: 3 });
    await press("End");
    assert.equal(await selected.count(), 0);
    await page.getByRole("gridcell").nth(8).click();
    assert.equal(await selected.textContent(), "Count42");
    assert.equal(await page.evaluate(() => {
      const reply = { documentId: "samples", revision: 3, recordId: 7, start: 4, end: 8 };
      return instance.selectBytes(reply);
    }), true);
    assert.equal(await selected.textContent(), "StationWest");
    assert.deepEqual(await page.evaluate(() => {
      const reply = { documentId: "samples", revision: 3, recordId: 7, start: 0, end: 1 };
      return [{ revision: 2 }, { documentId: "other" }, { recordId: 8 }, { end: 18 }]
        .map(change => instance.selectBytes({ ...reply, ...change }));
    }), [false, false, false, false]);
    assert.equal(await selected.textContent(), "StationWest");
    await page.evaluate(listMin => {
      document.querySelector("main").dataset.theme = "light";
      instance.update({ ...sample, revision: 4, limits: { fields: listMin }, ratios: { fields: 0.1 } });
    }, parseInt(tokens["list-min"]));
    assert.equal(await width(), parseInt(tokens["list-min"]));
    assert.equal(await page.evaluate(() => instance.update(sample)), false);
    await bounds();
    await page.emulateMedia({ forcedColors: "active", reducedMotion: "reduce" });
    await page.setViewportSize({ width: 560, height: 160 });
    const tabs = page.getByRole("tab");
    await tabs.first().waitFor();
    assert.equal(await bar.count(), 0);
    await tabs.first().focus();
    await press("ArrowRight");
    assert.equal(await active(), "Bytes");
    await press("Tab");
    assert.equal(await active(), "01");
    await bounds();
    await press("Shift+Tab");
    await press("ArrowLeft");
    await press("Tab");
    assert.equal(await active(), "Record header");
    await page.evaluate(() => {
      document.querySelector("main").dataset.density = "touch";
      const label = "<b>Untrusted</b>".repeat(40);
      instance.update({ ...sample, revision: 5, paths: [{ path: ["label"], label, type: "string" }],
        byteSpans: [] });
    });
    assert.equal(await page.locator("b").count(), 0);
    await bounds();
    await page.evaluate(() => instance.destroy());
    assert.equal(await page.locator("main > *").count(), 0);
    return png;
  });
  await withOfflinePage(browser, {
    viewport: { width: viewport.width / 2, height: viewport.height / 2 }, deviceScaleFactor: 2
  }, fixture, async page => {
    for (const sheet of ["tokens.css", manifest.style]) {
      await page.addStyleTag({ path: path.join(kit, sheet) });
    }
    for (const script of ["tokens.js", manifest.script]) {
      await page.addScriptTag({ path: path.join(kit, script) });
    }
    await page.evaluate(snapshot => {
      const main = document.querySelector("main");
      main.dataset.density = "touch";
      CCTreeSplit.mount(main, snapshot);
    }, sample());
    await page.getByRole("tab", { name: "Bytes" }).click();
    await page.getByRole("gridcell").first().waitFor();
    assert.equal(await page.evaluate(() => devicePixelRatio), 2);
    assert.ok(await page.locator(".ts-bytes").evaluate(n => n.scrollWidth <= n.clientWidth));
  });
  await writeFile(process.env.TREE_SPLIT_PROOF, proof, { flag: "wx" });
});
