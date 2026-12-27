"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");
const {createRouter} = require("../../src/ui/web/workspace/kit/routes.js");
const manifest = require("../../src/ui/web/workspace/kit/routes.json");
const {workspace} = require("./served.cjs");

test("an explicit destination or unbuilt state takes precedence over the manifest fallback", () => {
  const router = createRouter(manifest, {
    available: ["graph"],
    legacyPages: {graph: "map", survey: null},
  });
  assert.equal(router.resolve("/work/analyze/graph").fallback, "/reform?workspace=legacy#map");
  assert.equal(router.resolve("/work/operate/survey").fallback, undefined);
});

test("every older view a page names resolves to an address that can be opened", () => {
  let checked = 0;
  for (const stage of manifest.stages) {
    for (const page of stage.pages) {
      if (page.legacy == null) continue;
      const router = createRouter(manifest, {legacyPages: {[page.slug]: page.legacy}});
      const {fallback} = router.resolve("/work/" + stage.id + "/" + page.slug);
      assert.equal(typeof fallback, "string", page.slug);
      assert.doesNotMatch(fallback, /[<>]/, page.slug);
      checked++;
    }
  }
  assert.ok(checked > 40);
});

test("the older view opens the requested tab or explains what is missing", async t => {
  const page = await workspace(t, "shell");
  assert.ok(page);
  for (const path of ["/", "/reform?workspace=legacy", "/static/**", "/api/settings", "/api/first-run"]) {
    await page.route(path, route => route.continue());
  }
  const depth = page.locator("#depth button.on");
  async function setMode(mode) {
    if (await depth.getAttribute("data-depth") === mode) return;
    const saved = page.waitForResponse(response =>
      response.url().endsWith("/api/settings") && response.request().method() === "POST");
    await page.locator("#depth [data-depth=" + mode + "]").click();
    assert.ok((await saved).ok());
  }

  await t.test("the first visit opens the addressed tab after acceptance", async () => {
    await page.goto("/#subtab-hunt-targets");
    await page.locator("#first-run").waitFor();
    assert.equal(await page.locator("#subpanel-hunt-targets").isVisible(), false);
    await page.locator("#first-run-accept").click();
    await page.locator("#first-run").waitFor({state: "hidden"});
    assert.ok(await page.locator("#subpanel-hunt-targets").isVisible(), "Targets is hidden after Accept");
  });
  const original = await depth.getAttribute("data-depth");
  try {
    await setMode("pro");
    for (const [key, view, closed] of [
      ["hunt-targets", "hunt", "#subpanel-hunt-ble"],
      ["xcomm-pool", "device", "#view-hunt"],
      ["scanners-plan", "scanners", "#subpanel-scanners-boards"],
      ["xcomm-rules", "device", "#subpanel-xcomm-pool"]
    ]) {
      await t.test(key + " opens in Pro", async () => {
        await page.goto("/#subtab-" + key);
        await page.waitForURL("**/reform?workspace=legacy#*");
        assert.ok(await page.locator("#subpanel-" + key).isVisible(), key + " panel is hidden");
        assert.ok(await page.locator("#view-" + view).isVisible());
        assert.equal(await page.locator(closed).isVisible(), false);
      });
    }

    const follow = hash => page.evaluate(fragment => new Promise(resolve => {
      window.addEventListener("hashchange", () => resolve(), {once: true});
      location.hash = fragment;
    }), hash);
    for (const [hash, panel] of [["#subtab-hunt-graph", "#subpanel-hunt-graph"], ["#scanners", "#view-scanners"]]) {
      await t.test("an open window follows " + hash, async () => {
        await follow(hash);
        assert.ok(await page.locator(panel).isVisible(), panel + " is hidden after hashchange");
      });
    }

    await t.test("only the latest tab opens after the last dialog closes", async () => {
      await page.keyboard.press("Control+k");
      await page.locator("#command-palette[open]").waitFor();
      await follow("#subtab-hunt-graph");
      await page.locator("#redock-status").evaluate(dialog => dialog.showModal());
      await follow("#subtab-device-fw");
      await page.getByRole("button", {name: "Stay here"}).click();
      assert.ok(await page.locator("#view-scanners").isVisible());
      await page.locator("#command-close").click();
      assert.equal(new URL(page.url()).hash, "#device");
      assert.ok(await page.locator("#subpanel-device-fw").isVisible());
    });

    await t.test("a view change cancels a tab waiting for a dialog", async () => {
      await page.locator("#redock-status").evaluate(dialog => dialog.show());
      await follow("#subtab-hunt-graph");
      await page.locator("#railtab-scanners").click();
      await page.getByRole("button", {name: "Stay here"}).click();
      assert.equal(new URL(page.url()).hash, "#scanners");
      assert.ok(await page.locator("#view-scanners").isVisible());
    });

    for (const [path, label, view, anchor] of [
      ["/work/scan/targets?pane=actions", "Targets", "hunt", "subtab-hunt-targets"],
      ["/work/analyze/recovery?pane=records", "Recovery", "crack", "crack"]
    ]) {
      await t.test(path + " stays open with a link to " + view, async () => {
        await page.goto(path);
        await page.locator(".ws-unconnected-notice, .view.on").first().waitFor();
        const url = new URL(page.url());
        assert.equal(url.pathname + url.search + url.hash, path);
        const host = page.locator(".ws-page");
        const name = label + " / " + url.searchParams.get("pane");
        assert.ok(await host.getByRole("heading", {name, exact: true}).isVisible());
        assert.equal(await host.locator("p").innerText(), "Not built in this version.");
        assert.equal(await host.locator("button, input, select, textarea, tr").count(), 0);
        assert.doesNotMatch(await host.innerText(), /Demo A|Sample clock|Clock comparison/);
        const link = host.getByRole("link", {name: "Open " + label + " in the existing pages"});
        assert.equal(await link.getAttribute("href"), "/reform?workspace=legacy#" + anchor);
        await link.click();
        await page.locator("#view-" + view).waitFor();
        if (view === "hunt") assert.ok(await page.locator("#subpanel-hunt-targets").isVisible());
      });
    }

    await t.test("Simple mode explains a Pro tab until the next view change", async () => {
      await page.goto("/reform?workspace=legacy");
      await setMode("simple");
      await page.goto("/#subtab-xcomm-rules");
      await page.waitForURL("**/reform?workspace=legacy#*");
      assert.equal(await depth.getAttribute("data-depth"), "simple");
      assert.ok(await page.locator("#view-device").isVisible());
      assert.equal(await page.locator("#subpanel-xcomm-rules").isVisible(), false);
      const status = page.locator("#subtab-status[role=status]");
      assert.ok(await status.isVisible());
      assert.equal(await status.innerText(), "Rules is a Pro tab. Switch to Pro to open it.");
      await page.locator("#railtab-hunt").click();
      assert.equal(await status.isVisible(), false);
    });
    await t.test("a hidden nested tab opens its parent over saved Firmware", async () => {
      await setMode("simple");
      await page.locator("#railtab-device").click();
      await page.locator("#subtab-device-fw").click();
      assert.ok(await page.locator("#subpanel-device-fw").isVisible());
      await page.goto("/#subtab-xcomm-rules");
      await page.waitForURL("**/reform?workspace=legacy#*");
      assert.ok(await page.locator("#subpanel-device-dash").isVisible(), "Dashboard is hidden");
      assert.ok(await page.locator("#subpanel-xcomm-pool").isVisible());
      assert.ok(await page.locator("#subtab-status").isVisible());
    });

    await t.test("choosing a different tab cancels the request before switching to Pro", async () => {
      await page.goto("/#subtab-xcomm-rules");
      await page.locator("#subtab-status").waitFor();
      await page.locator("#subtab-device-fw").click();
      assert.equal(new URL(page.url()).hash, "#device");
      assert.equal(await page.locator("#subtab-status").isVisible(), false);
      await setMode("pro");
      assert.ok(await page.locator("#subpanel-device-fw").isVisible());
      await setMode("simple");
    });

    await t.test("choosing Pro opens the addressed tab and clears its hint", async () => {
      await page.goto("/#subtab-xcomm-rules");
      await page.locator("#subtab-status").waitFor();
      await setMode("pro");
      assert.ok(await page.locator("#subpanel-xcomm-rules").isVisible(), "Rules is hidden after Pro");
      assert.equal(await page.locator("#subtab-status").isVisible(), false);
    });

    await t.test("a plain History link in Simple mode offers History, then opens it in Pro", async () => {
      await setMode("simple");
      await page.goto("/work/reports/history");
      await page.waitForURL("**/reform?workspace=legacy#*");
      assert.equal(await page.locator("#subtab-status").textContent(), "History is a Pro tab. Switch to Pro to open it.");
      await setMode("pro");
      assert.ok(await page.locator("#subpanel-xcomm-hist").isVisible());
    });
  } finally {
    await page.goto("/reform?workspace=legacy");
    await setMode(original);
  }
});

test("workspace navigation replaces fixture-only pages", async t => {
  const page = await workspace(t, "shell");
  assert.ok(page);
  const existing = "/reform?workspace=legacy";
  for (const path of [existing, "/static/**", "/api/first-run"]) {
    await page.route(path, route => route.continue());
  }
  await page.goto(existing);
  if (await page.locator("#first-run").isVisible()) {
    await page.locator("#first-run-accept").click();
    await page.locator("#first-run").waitFor({state: "hidden"});
  }
  const views = [
    ["Graph", "analyze/graph", "hunt", "hunt-graph"],
    ["Followers", "analyze/followers", "hunt", "hunt-tail"],
    ["Survey", "operate/survey", "scanners", "scanners-plan"],
    ["Recovery", "analyze/recovery", "crack"],
    ["Targets", "scan/targets", "hunt", "hunt-targets"],
    ["Rules", "operate/rules", "device", "xcomm-rules"],
    ["History", "reports/history", "device", "xcomm-hist"],
    ["Incidents", "reports/incidents", "hunt", "hunt-incidents"],
    ["Sensing", "scan/sensing", "ruview"],
  ];
  const unbuilt = [
    ["Missions", "operate/missions"],
  ];
  for (const [name, path, anchor, tab] of views) {
    await t.test(name + " opens the older view", async () => {
      await page.goto("/work/" + path);
      await page.waitForURL("**" + existing + "#" + anchor, {timeout: 15000});
      assert.equal(await page.locator(".navitem[data-view=" + anchor + "]").count(), 1);
      assert.ok(await page.locator("#view-" + anchor).isVisible());
      if (tab) {
        assert.equal(await page.locator("#subtab-" + tab).count(), 1);
        assert.ok(await page.locator("#subpanel-" + tab).isVisible(), tab + " panel is hidden");
      }
    });
  }
  await t.test("Macros keeps its workspace route while it owns Start Macro", async () => {
    await page.goto("/work/operate/macros");
    await page.locator("#navigation [aria-current=page]").waitFor({state: "attached"});
    assert.equal(new URL(page.url()).pathname, "/work/operate/macros");
  });
  for (const [name, path] of unbuilt) {
    await t.test(name + " shows only a title, notice and link", async () => {
      await page.goto("/work/" + path);
      const view = page.locator(".ws-page");
      await view.waitFor();
      assert.equal(await view.getByRole("heading", {name}).count(), 1);
      assert.equal(await view.locator("p").innerText(), "Not built in this version.");
      assert.equal(await view.getByRole("link", {name: "Open the existing pages"}).getAttribute("href"), existing);
      assert.equal(await view.locator("button, input, select, textarea, tr").count(), 0);
      assert.doesNotMatch(await view.innerText(), /Demo A|Sample clock|Clock comparison/);
    });
  }
  await t.test("the navigation links use the same destinations", async () => {
    await page.goto("/work/operate/calculator");
    const links = page.locator("#navigation a");
    for (const [name, , view, tab] of views) {
      const anchor = tab ? "subtab-" + tab : view;
      assert.equal(await links.filter({hasText: name}).getAttribute("href"), existing + "#" + anchor);
    }
    for (const [name, path] of unbuilt) {
      assert.equal(await links.filter({hasText: name}).getAttribute("href"), "/work/" + path);
    }
    assert.equal(await links.filter({hasText: "Macros"}).getAttribute("href"), "/work/operate/macros");
  });
});
