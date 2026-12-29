"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const kit = "../../src/ui/web/workspace/kit/";
const { createRegistry } = require(kit + "registry.js");
const { createRouter } = require(kit + "routes.js");
const routes = require(kit + "routes.json");
const palette = require(kit + "palette.js");
const manifest = require(kit + "palette.json");

const catalog = {
  pages: ["inventory", "palette", "broadcast"], handlers: ["palette.open", "sample", "stopRequested"],
  roles: ["operator", "viewer"], contexts: ["grid"], capabilities: ["selected"]
};
const current = {
  role: "operator", host: "browser", context: "grid", capabilities: { selected: true },
  documentId: "sample", revision: 4, requests: { rename: { row: 3 } }
};

function command(id, label, changes = {}) {
  return {
    id, label, page: "inventory", menuPath: ["Tools", "Inventory", label], shortcut: null,
    dangerClass: ["READ"], qualifiers: [], prerequisites: [], roles: ["operator"],
    hosts: ["browser"], context: ["grid"], handler: "sample", requestSchema: {},
    confirmation: "none", outputs: [], ...changes
  };
}

const snapshot = {
  version: 1, revision: "a", disabled: { archive: "Choose a saved recording." },
  commands: [
    ...manifest.commands,
    command("show.inventory", "Open inventory", { menuPath: ["Go", "Device list"] }),
    command("find", "Find a record", { menuPath: ["Edit", "Search"], shortcut: "Ctrl+F" }),
    command("rename", "Rename recording", {
      dangerClass: ["WRITES"], confirmation: "required", requestSchema: { row: "integer" },
      prerequisites: [{ capability: "selected", equals: true, reason: "Select a record." }]
    }),
    command("archive", "Archive recording", {
      dangerClass: ["WRITES", "SHARES"], qualifiers: ["lab-only"], confirmation: "required"
    }),
    command("transmit", "Transmit now", { dangerClass: ["TX"],
      qualifiers: ["lab-only"], confirmation: "required" }),
    command("stop-all", "STOP ALL", {
      page: "broadcast", menuPath: ["Run", "STOP ALL"], handler: "stopRequested",
      context: ["global"], shortcut: "Ctrl+Shift+F12", dangerClass: ["STOP"]
    })
  ]
};
const registry = createRegistry(snapshot, catalog);
const router = createRouter(routes);
const lookup = (query, changes) => palette.lookup({ ...current, registry, router, ...changes }, query);

test("registered labels, menu aliases, IDs and shortcut names return the same descriptor", () => {
  assert.equal(manifest.slug, "palette");
  assert.equal(registry.commands[0].shortcut, "Ctrl+K");
  for (const name of ["  FIND  a record ", "edit search", "Search", "Ctrl+F", "find"]) {
    const matches = lookup(name);
    assert.equal(matches.length, 1);
    assert.equal(matches[0].command, registry.commands[2]);
  }
  assert.deepEqual(lookup("sample"), []);
  assert.deepEqual(lookup("palette.open"), []);
});

test("legacy addresses only find authorized navigation commands, never fallback pages or tools", () => {
  for (const name of ["/devices", "#device", "show.inventory", "device list"]) {
    assert.deepEqual(lookup(name).map(row => row.command.id), ["show.inventory"]);
  }
  for (const name of ["#missing", "/missing", "/targets", "/device/test", "//example"]) {
    assert.deepEqual(lookup(name), []);
  }
  assert.deepEqual(lookup("/devices", { router: createRouter(routes, { authorize: () => false }) }), []);
});

test("access filters precede search and disabled reasons come from current and server state", () => {
  assert.deepEqual(lookup("", { role: "viewer" }), []);
  assert.deepEqual(lookup("", { host: "webview" }), []);
  assert.equal(lookup("rename", { capabilities: {} })[0].reason, "Select a record.");
  assert.equal(lookup("archive")[0].reason, "Choose a saved recording.");
  assert.equal(lookup("rename")[0].reason, null);
  assert.equal(lookup("rename", { context: "document" })[0].reason, "Move focus to the command area.");
});

test("all risk classes and stronger qualifiers survive lookup", () => {
  const item = command("example", "Review sample", {
    dangerClass: ["ADMIN", "TX", "ERASES"], qualifiers: ["lab-only", "illegal-tx"],
    confirmation: "required"
  });
  const extra = createRegistry({ ...snapshot, commands: [...snapshot.commands, item] }, catalog);
  assert.equal(lookup("example", { registry: extra })[0].risk, "ADMIN · TX · ERASES · lab-only · illegal-tx");
  assert.equal(lookup("archive")[0].risk, "WRITES · SHARES · lab-only");
  assert.equal(lookup("stop-all")[0].risk, "STOP");
  assert.equal(lookup("find")[0].risk, "READ");
});

test("offline keyboard, focus, access changes and layout", async t => {
  const { chromium } = require("playwright-core");
  const { withOfflinePage, checkLayout, screenshot } = require("./headless.cjs");
  const browser = await chromium.launch({ channel: "chrome", headless: true,
    args: ["--disable-background-networking", "--host-resolver-rules=MAP * ~NOTFOUND"] });
  t.after(() => browser.close());
  const specimen = {
    html: '<!doctype html><body data-workspace><h1>Inventory · Sample records</h1>' +
      '<div id="mount"></div><input aria-label="Editor"><button id="origin">Records</button></body>',
    fixtures: {}, mount() {}
  };
  const viewport = { width: 1024, height: 768 };
  const modes = [
    { viewport, colorScheme: "dark" }, { viewport, colorScheme: "light" },
    { viewport, forcedColors: "active", reducedMotion: "reduce" },
    { viewport: { width: 512, height: 384 }, deviceScaleFactor: 2, reducedMotion: "reduce" },
    { viewport: { width: 360, height: 640 }, hasTouch: true }
  ];
  let proof;
  for (const options of modes) {
    await withOfflinePage(browser, options, specimen, async page => {
      for (const file of ["tokens.css", "palette.css"]) {
        await page.addStyleTag({ path: require.resolve(kit + file) });
      }
      for (const file of ["tokens.js", "tickets.js", "routes.js", "registry.js", "palette.js"]) {
        await page.addScriptTag({ path: require.resolve(kit + file) });
      }
      await page.evaluate(({ current, snapshot, catalog, routes, options }) => {
        document.body.dataset.theme = options.colorScheme || "dark";
        if (options.hasTouch) document.body.dataset.density = "touch";
        window.calls = [];
        window.requests = current.requests;
        window.widget = WorkspaceRoutes.mountComponent(CCWorkspacePalette,
          document.querySelector("#mount"), {
            ...current, registry: CCCommandRegistry.createRegistry(snapshot, catalog),
            router: WorkspaceRoutes.createRouter(routes),
            inputHint: id => id === "rename" && !requests.rename ? "Choose a recording first." : null,
            emit: (name, event) => calls.push({ name, event })
          });
      }, { current, snapshot, catalog, routes, options });
      const press = key => page.keyboard.press(key);
      const dialog = page.getByRole("dialog", { name: "Command palette" });
      const search = page.getByRole("combobox");
      const selected = page.getByRole("option", { selected: true });
      const button = name => page.getByRole("button", { name, exact: true });
      const focused = async locator => assert.ok(await locator.evaluate(el => el === document.activeElement));
      const events = () => page.evaluate(() => calls);
      const checkOverflow = async () => {
        const clipped = await dialog.evaluate(root => [root, ...root.querySelectorAll("*")]
          .filter(el => el.scrollWidth > el.clientWidth ||
            (el.scrollHeight > el.clientHeight && el.role !== "listbox"))
          .map(el => el.className || el.tagName));
        assert.deepEqual(clipped, []);
      };

      await page.getByLabel("Editor").focus();
      await press("Control+k");
      assert.equal(await dialog.count(), 0);
      await button("Records").focus();
      await press("Control+k");
      await focused(search);
      await press("ArrowUp");
      assert.match(await selected.textContent(), /STOP ALL/);
      await press("ArrowDown");
      assert.match(await selected.textContent(), /Open inventory/);
      await press("ArrowDown");
      await press("ArrowDown");
      assert.match(await selected.textContent(), /WRITES/);
      await checkOverflow();
      if (options.viewport === viewport) await checkLayout(page);
      if (!proof) proof = await screenshot(page);
      await press("Shift+Tab");
      await focused(button("STOP ALL"));
      await press("Shift+Tab");
      await focused(button("Review · WRITES"));
      await press("Tab");
      await focused(button("STOP ALL"));
      await press("Tab");
      await focused(search);
      await press("Escape");
      await focused(button("Records"));
      assert.deepEqual(await events(), []);

      const trigger = button("Command palette · Ctrl+K");
      await trigger.click();
      await search.fill("archive");
      assert.match(await selected.textContent(), /WRITES · SHARES · lab-only/);
      assert.match(await page.getByRole("status").innerText(), /Choose a saved recording/);
      assert.ok(await button("Review · WRITES · SHARES · lab-only").isDisabled());
      await checkOverflow();
      await press("Enter");
      await search.fill("no match");
      await press("Enter");
      assert.match(await page.getByRole("status").innerText(), /No matches/);
      assert.deepEqual(await events(), []);
      await search.fill("/devices");
      await press("Enter");
      await focused(trigger);
      assert.deepEqual(await events(), [{ name: "invoke", event: {
        id: "show.inventory", registryRevision: "a", documentId: "sample", revision: 4, request: {}
      } }]);

      await press("Control+k");
      await page.getByRole("option", { name: /Rename recording/ }).click();
      await button("Review · WRITES").click();
      assert.deepEqual((await events())[1], { name: "invoke", event: {
        id: "rename", registryRevision: "a", documentId: "sample", revision: 4, request: { row: 3 }
      } });
      await press("Control+k");
      await search.fill("search");
      await press("Enter");
      assert.equal((await events())[2].event.id, "find");
      await trigger.click();
      await button("Cancel").click();
      await focused(trigger);
      await trigger.click();
      await press("Control+Shift+F12");
      assert.equal((await events())[3].event.id, "stop-all");
      await trigger.click();
      await button("STOP ALL").click();
      assert.equal((await events())[4].event.id, "stop-all");

      await trigger.click();
      await search.fill("rename");
      await page.evaluate(() => { delete requests.rename; });
      await press("Enter");
      assert.equal((await events()).length, 5);
      assert.equal(await page.getByRole("status").innerText(), "Choose a recording first.");
      await page.evaluate(() => { requests.rename = {row: 3}; });
      await press("Escape");

      await trigger.click();
      await search.fill("transmit");
      await button("Review · TX · lab-only").waitFor();
      await press("Escape");

      await trigger.click();
      await search.fill("rename");
      await page.evaluate(() => widget.update({
        documentId: "sample", revision: 5, requests: { rename: { row: "3" } }
      }));
      assert.equal(await dialog.count(), 0);
      await trigger.click();
      await search.fill("rename");
      await press("Enter");
      assert.match(await page.getByRole("status").innerText(), /unavailable/);
      await page.evaluate(({ snapshot, catalog }) => {
        snapshot.commands[0].shortcut = "Ctrl+G";
        const registry = CCCommandRegistry.createRegistry({ ...snapshot, revision: "b" }, catalog);
        widget.update({ documentId: "sample", revision: 6, registry });
      }, { snapshot, catalog });
      await press("Control+k");
      assert.equal(await dialog.count(), 0);
      await press("Control+g");
      await search.fill("find");
      await press("Enter");
      assert.equal((await events())[5].event.registryRevision, "b");
      await page.evaluate(() => widget.update({ documentId: "sample", revision: 7, role: "viewer" }));
      await page.evaluate(() => widget.update({ documentId: "sample", revision: 6, role: "operator" }));
      await press("Control+g");
      assert.equal(await page.getByRole("option").count(), 0);
      await press("Enter");
      assert.equal((await events()).length, 6);
      await page.evaluate(({ snapshot, catalog }) => {
        const commands = snapshot.commands.slice(1);
        const registry = CCCommandRegistry.createRegistry({ ...snapshot, commands }, catalog);
        widget.update({ documentId: "sample", revision: 8, registry, role: "operator" });
      }, { snapshot, catalog });
      await press("Control+k");
      assert.equal(await page.getByRole("button", { name: /Command palette/ }).count(), 0);
      assert.equal(await dialog.count(), 0);
      await page.evaluate(({ snapshot, catalog }) => widget.update({
        documentId: "sample", revision: 9, requests: { rename: { row: 3 } },
        registry: CCCommandRegistry.createRegistry(snapshot, catalog),
        capabilities: { selected: true, asking: false }
      }), { snapshot, catalog });
      await press("Control+k");
      await search.fill("transmit");
      await button("Send · TX · lab-only").waitFor();
      await search.fill("rename");
      await button("Review · WRITES").waitFor();
      await press("Escape");
      await page.evaluate(() => widget.destroy());
      await press("Control+k");
      assert.equal(await page.locator("dialog").count(), 0);
    });
  }
  if (process.env.PALETTE_PROOF) {
    require("node:fs").writeFileSync(process.env.PALETTE_PROOF, proof, { flag: "wx" });
  }
});
